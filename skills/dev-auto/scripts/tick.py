"""Headless Orca coordinator for dev-auto, run by launchd.

  tick.py scheduled --run <run> [--anchor <initial-pane>] --repo-path <checkout> [--repo-path <checkout>]
  tick.py bind-run --run <run>                      bind from the orchestrator terminal
  tick.py review [--issue N]                         advance reports from the owning Run mailbox
  tick.py close --repo-path <checkout> [--issue N]   release workers and clean up closed tickets
  tick.py watch                                      hand off, relaunch, nudge or report live workers
  tick.py fill --repo-path <checkout> [--issue N] [--dry-run]
  tick.py start --repo id:<repo-id> --state <file>   process 1: scratch worker started, its ask answered
  tick.py resume --state <file>                      process 2: rebinds the stored Run, finishes, cleans up

See references/orca-supervisor.md.

The tick acts from the Run's live coordinator pane. A plain shell pane holds the Run when no
coordinator is live. The Run's mailbox is run:<id>, so mail outlives either pane.
"""

from pathlib import Path
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from contextvars import ContextVar
import datetime
from functools import cached_property
import hashlib
import inspect
import shlex
import sqlite3
import tempfile
import tomllib
import json
import os
import re
import subprocess
import sys
import time
import uuid

import github_poller
import seat as fleet_seat

ORCA = os.environ.get("ORCA_CLI_COMMAND") or "orca"
# An agent's own limit message opens its line (from the retired dev_auto.py tick): Claude's
# "You've hit your 5-hour limit" and "⚠ Usage limit reached ·", Codex's "You’ve hit your usage
# limit" and "Goal hit usage limits", Cursor's "Weekly usage limit reached.".
LIMIT = re.compile(
    r"(?:\w+: )?[\s⎿■⚠️]*(?:\*(?=\w))?(?:(?:you['’]ve |you have )?hit your (?:\S+ )?limit"
    r"|(?:weekly )?usage limit reached(?: again)?(?= ?[·.*]|$)|goal hit usage limits\b)",
    re.IGNORECASE,
)
# A line that opens Claude's or Codex's next output; a limit line above one is history.
OUTPUT = ("⏺", "•")
# Claude Code's own status lines under its limit line, never output (from the retired dev_auto.py tick).
LIMIT_STATUS = re.compile(r"[⏺●] (?:Goal paused · )?usage limit reached · ", re.IGNORECASE)
SILENT_MINUTES = 30


class OrcaError(RuntimeError):
    pass


class UncertainReview(OrcaError):
    pass


class RouteError(OrcaError):
    """The ticket's own Coder or Reviewer line is unusable; no other ticket is affected."""


def orca(*args, ok=True):
    # Headless: launchd gives no ORCA_* pane variables, so strip ours to prove the same path.
    env = {k: v for k, v in os.environ.items() if not k.startswith("ORCA_") or k == "ORCA_CLI_COMMAND"}
    try:
        out = subprocess.run([ORCA, *args, "--json"], capture_output=True, text=True, env=env, timeout=900)
        data = json.loads(out.stdout)
        if not isinstance(data, dict):
            raise ValueError(data)
    except subprocess.TimeoutExpired:
        data = {"ok": False, "error": "timed out"}
    except ValueError:
        data = {"ok": False, "error": f"invalid JSON, exit {out.returncode}: {out.stderr.strip()[:200]}"}
    else:
        if out.returncode and data.get("ok") is True:
            data = {**data, "ok": False, "error": f"exit {out.returncode}"}
    if ok and data.get("ok") is not True:
        raise OrcaError(f"orca {' '.join(args[:2])}: {data.get('error')}")
    return data


def limited(tail):
    """The screen's newest limit line, unless output follows it."""
    hit = None
    for line in tail:
        if LIMIT.match(line):
            hit = line.strip()
        elif hit and line.lstrip().startswith(OUTPUT) and not LIMIT_STATUS.match(line.lstrip()):
            hit = None
    return hit


def silent(show, now, minutes=SILENT_MINUTES):
    """A working worker whose terminal printed nothing for `minutes`."""
    stage = show["projection"]["stage"]
    last = (show.get("terminal") or {}).get("lastOutputAt")
    return stage.get("dispatch") != "completed" and last is not None and now * 1000 - last > minutes * 60000


def watch(dispatch, now):
    """What the worker's screen says: limit, human-only prompt, silence, or nothing."""
    show = orca("orchestration", "worker-show", "--dispatch", dispatch, "--full")["result"]
    term = show.get("terminal") or {}
    if term.get("agentWait"):
        return "waiting", term["agentWait"]
    tail = orca("terminal", "read", "--terminal", show["dispatch"]["assigneeHandle"], "--screen")
    hit = limited(tail["result"]["terminal"]["tail"])
    if hit:
        return "limit", hit
    if silent(show, now):
        return "silent", term["lastOutputAt"]
    return None, None




# A release that proves the worker's terminal is closed; anything else may leave it live.
RELEASED = ("released", "already_released")


def anchor(worktree):
    t = orca("terminal", "create", "--worktree", worktree, "--title", "dev-auto supervisor")
    return t["result"]["terminal"]["handle"]


def mail(run, dispatch, kind, minutes=5):
    deadline = time.monotonic() + minutes * 60
    while time.monotonic() < deadline:
        inbox = orca("orchestration", "inbox", "--terminal", "run:" + run, "--limit", "10000", "--full")["result"]
        messages = inbox["messages"]
        if len(messages) >= 10000 or inbox.get("truncated"):
            raise OrcaError("incomplete Run mailbox")
        for m in messages:
            if m["type"] == kind and mail_payload(m).get("dispatchId") == dispatch:
                return m
        time.sleep(1)
    raise OrcaError(f"no {kind} for {run} in {minutes} minutes")


def completion(m, run, dispatch):
    """A worker_done that succeeded for this Run's expected Dispatch; anything else raises."""
    p = mail_payload(m)
    if p.get("dispatchId") != dispatch or p.get("outcome") != "succeeded":
        raise OrcaError(f"rejected worker_done {m.get('id')}: {p.get('dispatchId')} {p.get('outcome')}, expected {dispatch} succeeded")
    owner = orca("orchestration", "worker-show", "--dispatch", dispatch)["result"].get("runId")
    if owner != run:
        raise OrcaError(f"rejected worker_done {m.get('id')}: Dispatch {dispatch} belongs to {owner}, not {run}")
    return m


def close_anchor(st):
    """Close the anchor; its handle is kept until Orca confirms the pane was killed."""
    r = orca("terminal", "close", "--terminal", st["anchor"], ok=False)
    if r.get("ok") is True and ((r.get("result") or {}).get("close") or {}).get("ptyKilled") is True:
        st.pop("anchor")
        return None
    return f"anchor close not confirmed: {r.get('error') or r.get('result')}"


def git(st, *args):
    out = subprocess.run(["git", "--git-dir", st["git"], *args], capture_output=True, text=True)
    if out.returncode:
        raise OrcaError(f"git {' '.join(args[:2])} exit {out.returncode}: {out.stderr.strip()[:200]}")
    return out.stdout.splitlines()


def leftovers(st):
    """The scratch checkout or branch git still lists after removal; raises when git can't say."""
    trees = [line[9:] for line in git(st, "worktree", "list", "--porcelain") if line.startswith("worktree ")]
    if not trees:
        raise OrcaError("unreadable git worktree list output")
    path = os.path.realpath(st["path"])
    left = [f"worktree {st['path']}" for t in trees if os.path.realpath(t) == path]
    if os.path.exists(st["path"]):
        left.append(f"directory {st['path']}")
    # show-ref --exists: 0 present, 2 missing, anything else (a broken ref, no repo) is unknown.
    ref = f"refs/heads/{st['branch']}"
    out = subprocess.run(["git", "--git-dir", st["git"], "show-ref", "--exists", ref], capture_output=True, text=True)
    if out.returncode == 0:
        left.append(f"branch {st['branch']}")
    elif out.returncode != 2:
        raise OrcaError(f"git show-ref {ref} exit {out.returncode}: {out.stderr.strip()[:200]}")
    return left


def log(step, value):
    print(f"{step:<12} {json.dumps(value, ensure_ascii=False)}", flush=True)


def save(path, st):
    with open(path, "w") as f:
        json.dump(st, f)


def cleanup(st):
    """Release the worker, then drop the anchor and scratch checkout; [] when all three are proven.
    The checkout and branch go only after a confirmed release, or when no start was attempted."""
    errs = []
    if st.get("followup"):
        errs.append("a follow-up was sent but its receipt is unresolved; its worker may be live")
    if st.get("dispatch"):
        r = orca("orchestration", "worker-release", "--dispatch", st["dispatch"], ok=False)
        state = (r.get("result") or {}).get("state")
        log("release", r.get("result") or r.get("error"))
        if r.get("ok") is not True or state not in RELEASED:
            errs.append(f"release of {st['dispatch']} not confirmed: {state or r.get('error')}")
    elif st.get("started"):
        errs.append("worker-start was attempted but returned no dispatch; its worker may be live")
    if st.get("anchor"):
        errs += filter(None, [close_anchor(st)])
    if errs:
        return [*errs, f"kept scratch worktree {st['worktree']}"]
    r = orca("worktree", "rm", "--worktree", st["worktree"], "--force", "--delete-branch", ok=False)
    log("cleanup", r.get("result") or r.get("error"))
    if r.get("ok") is not True or (r.get("result") or {}).get("removed") is not True:
        return [f"worktree rm not confirmed: {r.get('error') or r.get('result')}"]
    try:
        left = leftovers(st)
    except OrcaError as e:
        return [f"absence not verified: {e}"]
    log("absent", {"worktree": not any(x.startswith(("worktree", "directory")) for x in left),
                   "branch": f"branch {st['branch']}" not in left})
    return [f"still present after rm: {x}" for x in left]


def finish(st, failure=None):
    """Clean up; a proof failure is re-raised as is, and a cleanup failure exits 1."""
    try:
        errs = cleanup(st) if st.get("worktree") else []
    except Exception as e:  # a crash in cleanup must not hide `failure`
        errs = [f"cleanup crashed: {e!r}", f"kept scratch worktree {st['worktree']}"]
    for e in errs:
        print(f"cleanup: {e}", file=sys.stderr)
    if failure:
        raise failure
    if errs:
        sys.exit(1)


SPEC = (
    "Scratch lifecycle probe; no real work. Edit nothing tracked, push nothing, use no network.\n"
    '1. Run `orca orchestration ask` with the question "PROOF-ASK: what is the codeword?" and end your turn.\n'
    "2. When the answer arrives, write it with `printf %s <codeword> > proof-answer.txt` here "
    "(an inert scratch file; it is authorized).\n"
    "3. Send worker_done --outcome succeeded quoting the codeword, then idle."
)


def start(repo, path):
    """Process 1: worker started and its ask answered; exits before the worker reports."""
    st = {"pid": os.getpid()}
    try:
        name = f"scratch-supervisor-proof-{int(time.time())}"
        wt = orca("worktree", "create", "--repo", repo, "--name", name, "--branch", f"scratch/{name}",
                  "--base-branch", "origin/main", "--setup", "skip", "--no-parent",
                  "--comment", "throwaway dev-auto proof; removed by tick.py")["result"]["worktree"]
        st.update(worktree=f"path:{wt['path']}", path=wt["path"], branch=f"scratch/{name}")
        st["git"] = subprocess.run(["git", "-C", wt["path"], "rev-parse", "--path-format=absolute",
                                    "--git-common-dir"], capture_output=True, text=True, check=True).stdout.strip()
        log("worktree", name)
        st["anchor"] = anchor(st["worktree"])
        st["run"] = orca("orchestration", "run-create", "--objective", f"scratch: {name}",
                         "--from", st["anchor"])["result"]["runId"]
        save(path, st)
        log("run", {"run": st["run"], "pid": st["pid"]})
        st["started"] = True
        save(path, st)
        r = orca("orchestration", "worker-start", "--environment", "local", "--from", st["anchor"],
                 "--run", st["run"], "--spec", SPEC, "--task-title", "scratch probe worker",
                 "--worktree", st["worktree"], "--agent", "claude", "--model", "claude-haiku-5-5",
                 "--effort", "low")["result"]
        st["dispatch"] = r["dispatchId"]
        save(path, st)
        log("start", {k: r[k] for k in ("dispatchId", "state", "agent", "model")})
        ask = mail(st["run"], st["dispatch"], "question")
        log("ask", ask["body"])
        orca("orchestration", "reply", "--from", st["anchor"], "--run", st["run"], "--id", ask["id"],
             "--body", "PELICAN-549")
        log("reply", "PELICAN-549")
        err = close_anchor(st)
        save(path, st)
        if err:
            raise OrcaError(err)
        log("exit", {"pid": st["pid"], "anchor": "closed", "state": "saved"})
    except BaseException as e:
        finish(st, e)


def in_coder_chain(dispatch, previous, run, *, read=None):
    seen = set()
    while dispatch and dispatch not in seen:
        if dispatch == previous:
            return True
        if not run:
            break
        seen.add(dispatch)
        attempt = (read or inspect_worker)(dispatch)["dispatch"]
        if attempt["id"] != dispatch or attempt["runId"] != run:
            break
        dispatch = attempt.get("retryOfDispatchId") or attempt.get("followUpOf")
    return False


def follow_root(dispatch, attempts, run):
    """The coder Task, and its attempt, that the follow-up's lineage reaches; it outranks any report."""
    start, seen = dispatch, set()
    while dispatch and dispatch not in seen:
        seen.add(dispatch)
        attempt = runtime("orchestration", "worker-show", "--dispatch", dispatch, "--full")["dispatch"]
        if attempt["id"] != dispatch or attempt["runId"] != run:
            break
        if attempt.get("taskId") in attempts:
            return attempt["taskId"], dispatch
        dispatch = attempt.get("retryOfDispatchId") or attempt.get("followUpOf")
    raise OrcaError(f"follow-up {start} does not reach a coder Task")


def resend_brief(actor, receipt, dispatch, subject, body):
    """A follow-up that relaunches a closed Codex session resumes its old goal and drops the pasted brief
    (#1167, #1200 on 2026-11-29): the worker saw only "a follow-up worker is active". Mail it the brief too."""
    if receipt.get("delivery") not in ("reopened", "started_fresh"):
        return
    try:
        runtime("orchestration", "send", *actor, "--to", "dispatch:" + dispatch, "--subject", subject, "--body",
                "You are the worker of this follow-up Dispatch. Act on this brief now, unless you already have it:\n\n"
                + body)
    except (OrcaError, OSError, ValueError, subprocess.TimeoutExpired) as e:
        log("follow-up brief not mailed", {"dispatch": dispatch, "reason": str(e)[:200]})


def followup_dispatch(receipt, previous, run=None):
    dispatch = receipt.get("dispatchId")
    if (receipt.get("delivery") not in ("follow_up", "reopened", "started_fresh") or not dispatch
            or dispatch == previous or dispatch == receipt.get("followUpOf")
            or not in_coder_chain(receipt.get("followUpOf"), previous, run)):
        raise OrcaError("incomplete coder follow-up receipt")
    return dispatch


def resume(path):
    """Process 2: from the stored Run id alone, a new anchor reads the worker_done process 1 missed."""
    with open(path) as f:
        st = json.load(f)
    try:
        os.kill(st["pid"], 0)
        sys.exit(f"process {st['pid']} is still alive; resume only after it exits")
    except ProcessLookupError:
        pass
    try:
        st["anchor"] = anchor(st["worktree"])
        orca("orchestration", "run-use", "--id", st["run"], "--from", st["anchor"])
        log("resume", {"pid": os.getpid(), "previous": st["pid"], "previous_alive": False, "run": st["run"]})
        done = completion(mail(st["run"], st["dispatch"], "worker_done"), st["run"], st["dispatch"])
        log("done", {"dispatch": st["dispatch"], "outcome": mail_payload(done)["outcome"], "body": done["body"][:120]})
        log("watch", watch(st["dispatch"], time.time()))

        st["followup"] = True
        fu = orca("orchestration", "send", "--from", st["anchor"], "--run", st["run"],
                  "--to", f"dispatch:{st['dispatch']}", "--subject", "PROOF-FOLLOWUP",
                  "--body", "Run the inert, authorized `touch proof-perm.txt` here, then send worker_done "
                            "--outcome succeeded saying whether a permission prompt appeared.")["result"]
        st["dispatch"] = followup_dispatch(fu, st["dispatch"], st["run"])
        del st["followup"]
        log("follow-up", {k: fu[k] for k in ("delivery", "dispatchId", "state")})
        done = completion(mail(st["run"], st["dispatch"], "worker_done"), st["run"], st["dispatch"])
        log("done", {"dispatch": st["dispatch"], "outcome": mail_payload(done)["outcome"],
                     "body": done["body"][:160]})
        # Simulated guards only: no prompt is pending, since workers follow Orca's new-tab setting.
        for verb in ("deny", "approve"):
            err = orca("orchestration", verb, "--from", st["anchor"], "--dispatch", st["dispatch"],
                       "--prompt", "appr_none", "--reason", "scratch proof", ok=False).get("error") or {}
            log(f"{verb} guard", err.get("code"))
        log("inbox", [m["type"] for m in orca("orchestration", "inbox", "--terminal", f"run:{st['run']}",
                                                "--limit", "20")["result"]["messages"]])
    except BaseException as e:
        finish(st, e)
    finish(st)


PROJECT = 5
OWNER = "julianthant"
HERE = Path(__file__).resolve().parent

# Nested connections must be complete before their absence can establish readiness.
ISSUE_FIELDS = """number title body state stateReason updatedAt issueType {name} milestone {title}
  parent {number} subIssuesSummary {total completed}
  assignees {totalCount} subIssues {totalCount} closedByPullRequestsReferences {totalCount}
  labels(first:100){totalCount nodes{name}}
  blockedBy(first:100){totalCount nodes{number state}}
  blocking(first:100){totalCount nodes{state}}
  projectItems(first:20){totalCount nodes{id project{number owner{... on User{login} ... on Organization{login}}}
    status:fieldValueByName(name:"Status"){... on ProjectV2ItemFieldSingleSelectValue{name}}
    agent:fieldValueByName(name:"Agent"){... on ProjectV2ItemFieldTextValue{text}}
    stage:fieldValueByName(name:"Agent state"){... on ProjectV2ItemFieldSingleSelectValue{name}}
    area:fieldValueByName(name:"Area"){... on ProjectV2ItemFieldSingleSelectValue{name}}
    lease:fieldValueByName(name:"Lease"){... on ProjectV2ItemFieldNumberValue{number}}
  }}"""
# Open issues keep creation order so an update mid-read cannot skip one; closed issues come newest first.
ISSUES_QUERY = """query($endCursor:String,$states:IssueState!,$since:DateTime) {
  repository(owner:"julianthant",name:"hr-relay") {
    issues(first:50,states:[$states],after:$endCursor,filterBy:{since:$since}%s) {
      pageInfo { hasNextPage endCursor }
      nodes { """ + ISSUE_FIELDS + """ }
    }
  }
}
"""
SNAPSHOT = Path.home() / ".local/state/dev-auto/issues.json"
CLOSED_FULL_SECONDS = 600
CLOSED_KEPT = 400
# The Project's id and its field and option ids are stable; field-list alone costs about 100 GraphQL points.
PROJECT_CACHE = SNAPSHOT.with_name("project.json")


class StartNotApplied(OrcaError):
    pass


class RunSenderFenced(OrcaError):
    pass


SCHEDULED_RUN = ContextVar("scheduled_run", default=None)
RUN_SENDER_MUTATIONS = {"send", "task-create", "task-update", "worker-start"}


def command(*args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=900 if "worker-start" in args else 90)
    if args[:3] == ("gh", "project", "item-edit"):
        if result.returncode:
            stale_snapshot()
            PROJECT_CACHE.unlink(missing_ok=True)  # a failed edit may mean renamed ids: refetch them next time
        else:
            write_through(args)
    if result.returncode:
        if len(args) > 2 and args[1] == "orchestration" and args[2] in RUN_SENDER_MUTATIONS:
            try:
                reply = json.loads(result.stdout)
            except ValueError:
                reply = {}
            if (args[2] == "worker-start" and "--agent" in args and args[args.index("--agent") + 1] == "grok"
                    and isinstance(reply, dict) and reply.get("ok") is True and (reply.get("result") or {}).get("dispatchId")):
                return result.stdout  # A full Grok receipt can describe a live worker before its turn is observed.
            error = reply.get("error") if isinstance(reply, dict) and reply.get("ok") is False else None
            data = error.get("data") if isinstance(error, dict) else None
            if (SCHEDULED_RUN.get() and isinstance(error, dict) and error.get("code") == "consumer_fenced"
                    and (not isinstance(data, dict) or (data.get("effectsApplied") is not True and not data.get("dispatchId")))):
                raise RunSenderFenced(str(error.get("message")))
            if args[2] == "worker-start" and isinstance(data, dict):
                recovery = data.get("recovery") or {}
                if data.get("effectsApplied") is False or recovery.get("disposition") == "not_sent":
                    raise StartNotApplied(str(error.get("message")))
                if request_id := recovery.get("orchestrationRequestId"):
                    failure = OrcaError(f"inspect Orca request {request_id}")
                    failure.request_id = request_id
                    raise failure
        raise OrcaError(f"{args[0]} {args[1]} failed: {(result.stderr or result.stdout).strip()[:500]}")
    return result.stdout


def nodes(connection):
    if len(connection["nodes"]) != connection["totalCount"]:
        raise ValueError("incomplete GitHub connection")
    return connection["nodes"]


def section(body, name):
    found = re.search(r"(?im)^(?:- )?" + name + r":[ \t]*(.*)$", body)
    if found:
        return found[1].strip()
    found = re.search(r"(?ims)^## " + name + r"\s*\n(.*?)(?:\n## |\Z)", body)
    return found[1].strip() if found else ""


def owned_paths(body):
    value = section(body, "Owned paths")
    value = re.split(r"(?i)\b(?:do not touch|keep [^.]* out of|exclude)\b", value, maxsplit=1)[0]
    paths = []
    token = r"[\w.*?/-]+"
    for part in re.split(r"[,;\n]", value):
        whole = re.sub(r"\([^()]*\)", "", part).strip().rstrip(".").strip()
        for match in re.finditer(r"`([^`]+)`|(?<![\w/.-])(" + token + r")", part):
            path = (match[1] or match[2]).rstrip(".")
            if (match[1] or whole == path or "/" in path or "." in path) and re.fullmatch(token, path):
                if not path.startswith("/") and ".." not in path and path:
                    paths.append(path)
    # These ownership descriptions in hr-relay use directory names and named config files.
    if "dot-agents" in section(body, "Branch"):
        return list(dict.fromkeys(paths)) or ["*"]
    for phrase, path in ((r"backend storage", "src/backend/storage"),
                         (r"documentation", "docs"), (r"workflows", ".github/workflows"),
                         (r"CI plan", "scripts/test/ci-plan.ts"), (r"smoke config", "playwright.smoke.config.ts")):
        if re.search(r"(?<![\w/.-])" + phrase + r"(?![\w/.-])", value, re.I):
            paths.append(path)
    return list(dict.fromkeys(paths)) or ["*"]


def coder_route(body):
    route = re.split(r"\s*(?:·|[.]?\s*Reviewer:|[.]?\s*Tier:)", section(body, "Coder"), maxsplit=1,
                     flags=re.I)[0].lower().strip(" .")
    route = re.sub(r"[(),/]", " ", route).replace("effort ", "")
    route = re.sub(r"\b(sonnet|opus|haiku|fable) (\d+)\.(\d+)\b", r"claude-\1-\2-\3", route)
    route = " ".join(route.split())
    m = re.fullmatch(r"(claude|codex) ([a-z0-9.-]+) (low|medium|high|xhigh|max|ultra)(?: (?:with |\+ ?)?(opus) advisor)?", route)
    if m and m[2].startswith("claude-" if m[1] == "claude" else "gpt-") and (not m[4] or m[1] == "claude"):
        return m.groups()
    m = re.fullmatch(r"(grok|cursor) (grok-4\.7(?:-x?high)?) (x?high)", route)
    if m and m[2] == ("grok-4.7" if m[1] == "grok" else f"grok-4.7-{m[3]}"):
        return (*m.groups(), None)


def research_brief(body):
    return all(re.match(r"none\b", section(body, field), re.I) for field in ("Branch", "Reviewer"))


def research_root():
    return (SNAPSHOT.parent / "research").resolve()


def issue_nodes(state, since=None, limit=None, *, query=None):
    order = ",orderBy:{field:UPDATED_AT,direction:DESC}" if state == "CLOSED" else ""
    out, cursor = [], None
    while limit is None or len(out) < limit:
        fields = ISSUES_QUERY % order
        args = ["-f", "states=" + state]
        args += ["-f", "since=" + since] if since else []
        args += ["-f", "endCursor=" + cursor] if cursor else []
        data = (query(fields, *args) if query else
                json.loads(command("gh", "api", "graphql", "-f", "query=" + fields, *args))["data"])
        page = data["repository"]["issues"]
        out += page["nodes"]
        if not page["pageInfo"]["hasNextPage"]:
            break
        cursor = page["pageInfo"]["endCursor"]
    return out[:limit]


def github_state(source, **query):
    try:
        data = github_poller.read(source, **query)
    except github_poller.Unavailable as e:
        raise OrcaError(str(e)) from e
    if data is None:
        raise OrcaError(f"roadmap {source} lookup pending")
    return data


def snapshot():
    return github_state("issues")


def refresh_snapshot(query=None):
    """Refresh the issue snapshot in the roadmap server."""
    import fcntl
    SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
    with SNAPSHOT.with_suffix(".lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            old = json.loads(SNAPSHOT.read_text())
        except (OSError, ValueError):
            old = {}
        now = time.time()
        opened = issue_nodes("OPEN", query=query)
        # Closed issues change only when updated, so read the recent ones and a full list every ten minutes.
        full = not 0 <= now - old.get("closed_full", 0) < CLOSED_FULL_SECONDS
        since = None if full else time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(old["read"] - 120))
        closed = {} if full else {i["number"]: i for i in old.get("closed", [])}
        closed.update((i["number"], i) for i in issue_nodes("CLOSED", since, CLOSED_KEPT, query=query))
        numbers = {i["number"] for i in opened}
        closed = sorted((i for n, i in closed.items() if n not in numbers), key=lambda i: i["updatedAt"], reverse=True)
        new = {"fetched": time.time(), "read": now, "closed_full": now if full else old["closed_full"],
               "open": opened, "closed": closed[:CLOSED_KEPT]}
        tmp = SNAPSHOT.with_suffix(".tmp")
        tmp.write_text(json.dumps(new))
        tmp.replace(SNAPSHOT)
        return new


def edit_snapshot(change):
    """Replace the snapshot with change(snapshot) under its lock; no snapshot yet means nothing to change."""
    import fcntl
    if not SNAPSHOT.exists():
        return
    with SNAPSHOT.with_suffix(".lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            old = json.loads(SNAPSHOT.read_text())
        except (OSError, ValueError):
            return
        tmp = SNAPSHOT.with_suffix(".tmp")
        tmp.write_text(json.dumps(change(old)))
        tmp.replace(SNAPSHOT)


def stale_snapshot():
    """Make readers wait for the poller when a Project write cannot be reconciled."""
    edit_snapshot(lambda old: {**old, "fetched": 0})


CARD_KEYS = {"Status": "status", "Agent": "agent", "Agent state": "stage", "Area": "area", "Lease": "lease"}


def write_through(args):
    """Copy a successful card edit into the snapshot, so the roadmap shows it without reading GitHub."""
    a = dict(zip(args, args[1:]))
    try:
        field = next(f for f in json.loads(PROJECT_CACHE.read_text())["fields"].values() if f["id"] == a["--field-id"])
        key = CARD_KEYS[field["name"]]
        if "--clear" in args:
            value = None
        elif "--text" in a:
            value = {"text": a["--text"]}
        elif "--number" in a:
            value = {"number": float(a["--number"])}
        else:
            value = {"name": next(o["name"] for o in field["options"] if o["id"] == a["--single-select-option-id"])}
    except (OSError, ValueError, KeyError, StopIteration):
        return stale_snapshot()

    def change(old):
        cards = [c for i in old.get("open", []) + old.get("closed", []) for c in i["projectItems"]["nodes"]
                 if c["id"] == a["--id"]]
        for c in cards:
            c[key] = value
        return old if cards else {**old, "fetched": 0}
    edit_snapshot(change)


def tickets(fresh=False, *, rows=None):
    result = []
    if rows is None:
        rows = issue_nodes("OPEN") if fresh else snapshot()["open"]
    for i in rows:
        card = next((c for c in nodes(i["projectItems"]) if c["project"]["number"] == PROJECT
                     and c["project"]["owner"]["login"] == OWNER), None)
        body = i["body"]
        research = research_brief(body)
        branch_section = section(body, "Branch")
        m = re.search(r"\btask/([\w-]+)/([\w-]+)", branch_section)
        branch = m[0] if m and not research else None
        if not branch and not research:
            slug = re.fullmatch(r"([\w-]+)\s*/\s*([\w-]+(?:[ \t]+[\w-]+)*)(?:\s*:.*)?", i["title"].strip())
            if slug:
                lane = "-".join(slug[2].lower().split())
                branch = f"task/{slug[1].lower()}/{lane}"
        dot = not research and "dot-agents" in branch_section
        card = card or {}
        stage = (card.get("stage") or {}).get("name")
        if research:
            base = "origin/development"
        elif dot:
            base = "origin/main"
        elif "development" in branch_section and "feature/" not in branch_section:
            base = "origin/development"
        else:
            base = "origin/feature/" + branch.split("/")[1] if branch else None
        blockers = [b["number"] for b in nodes(i["blockedBy"]) if b["state"] == "OPEN"]
        result.append({
            "number": i["number"], "title": i["title"], "item": card.get("id"), "body": body,
            "agent": (card.get("agent") or {}).get("text"), "stage": stage,
            "status": (card.get("status") or {}).get("name"), "kind": (i["issueType"] or {}).get("name"),
            "assigned": bool(i["assignees"]["totalCount"] or (card.get("agent") or {}).get("text")),
            "busy": bool(i["closedByPullRequestsReferences"]["totalCount"] or stage not in (None, "Queued")),
            "later": (i["milestone"] or {}).get("title", "").lower() == "later"
                     or any(label["name"].lower() == "later" for label in nodes(i["labels"])),
            "blocked": bool(i["subIssues"]["totalCount"] or blockers), "blockers": blockers,
            "score": sum(b["state"] == "OPEN" for b in nodes(i["blocking"])),
            "route": coder_route(body), "paths": [] if research else owned_paths(body), "branch": branch,
            "base": base, "research": research, "area": (card.get("area") or {}).get("name"),
            **({"lease": (card["lease"] or {}).get("number")} if "lease" in card else {}),
            "repo": "dot-agents" if dot else "hr-relay",
        })
    return result


def overlap(left, right):
    # A glob's fixed directory owns the whole subtree for scheduling purposes.
    def root(path):
        prefix = re.split(r"[*?\[{]", path, maxsplit=1)[0]
        if prefix != path:
            prefix = prefix.rpartition("/")[0]
        return os.path.normpath(prefix).strip("/").casefold() if prefix not in ("", ".", "./") else ""

    return any(not a or not b or a == b or a.startswith(b + "/") or b.startswith(a + "/")
               or ("/" not in a and a in b.split("/")) or ("/" not in b and b in a.split("/"))
               for a in map(root, left) for b in map(root, right))


def fill_plan(tickets, seat, issue=None, owed=lambda: ()):
    """Readiness and a seat per ticket. The Area rule and total cap are admission, which `seat.claim` alone decides."""
    held = []
    branches = set()
    for t in sorted(tickets, key=lambda t: (-t["score"], t["number"])):
        if issue and t["number"] != issue:
            continue
        if t["kind"] not in ("Task", "Bug"):
            continue
        research = t.get("research")
        branch = t["repo"], t["branch"] if not research else t["number"]
        blockers = ", ".join(f"#{n}" for n in t.get("blockers", ()))
        skip = t.get("skip") or []
        reason = next((reason for condition, reason in (
            (t["later"] or t.get("stage") == "Needs you", "needs operator"),
            (t["blocked"], f"blocked by {blockers}" if blockers else "has subtasks"),
            (t.get("claimed"), "claimed"),
            (t["assigned"] or t["busy"] or t["status"] == "In Progress", "active work"),
            (not t["route"], "needs operator (missing coder route)"),
            (t["status"] != "Todo", "status is not Todo"),
            (not t["branch"] and not research, "missing task branch"),
            (t.get("occupied"), "existing worktree"),
            (branch in branches, "task branch already planned"),
            (skip, skip[0] if skip else None),
        ) if condition), None)
        if reason:
            yield t, None, reason
            continue
        if t["route"][0] in ("grok", "cursor"):
            effort = "xhigh" if research else "high"
            if t["route"][2] != effort:
                yield t, None, f"needs {effort} for this Grok route"
                continue
            if not research:
                try:
                    review_route(t["body"])
                except OrcaError as e:
                    yield t, None, str(e)
                    continue
        restores = owed() if t["route"][0] == "codex" else ()
        if restores:
            yield t, None, f"coordinator restore still owed by {sorted(restores)}"
            continue
        account, route, reasons = seat(t, held, local_only=True) if research else seat(t, held)
        if not account:
            if isinstance(reasons, str):
                yield t, None, reasons
            else:
                yield dict(t, seat_reasons=reasons), None, "no seat"
            continue
        if route != t["route"]:
            t = dict(t, route=route, named_route=t["route"])
        held.append(dict(host=account.get("host", "local"), account=account["id"], agent=route[0], model=route[1], effort=route[2]))
        branches.add(branch)
        yield t, account, None


def overlap_note(ticket, issues):
    matches = []
    for live in issues:
        if live["number"] == ticket["number"] or not live.get("live"):
            continue
        paths = [p for p in live["paths"] if overlap([p], ticket["paths"])]
        if paths:
            matches.append(f"- #{live['number']}: " + ", ".join(f"`{p}`" for p in paths))
    if matches:
        return ("This ticket overlaps live work on the owned paths below. Preserve the other tickets’ changes. "
                "If the PRs conflict, the PR that merges second resolves the conflict.\n\n" + "\n".join(matches))


def post_overlap_note(number, rec):
    note = rec.get("overlap_note")
    if not note:
        return
    # The marker also covers a GitHub reply lost after the comment was created.
    marker = "<!-- dev-auto-overlap-" + hashlib.sha256(rec["claim"].encode()).hexdigest() + " -->"
    repo = f"{OWNER}/hr-relay"
    comments = command("gh", "api", "--paginate", f"repos/{repo}/issues/{number}/comments",
                       "--jq", f'.[] | select(.body | contains("{marker}")) | .id')
    if not comments.strip():
        command("gh", "issue", "comment", str(number), "-R", repo, "--body", f"{note}\n\n{marker}")


def runtime(*args, pin_local=True):
    # Account commands operate locally. The seat CLI keeps the invoking Dispatch's Run home.
    target = ("--environment", "local") if pin_local and args[0] != "account" else ()

    def call(argv):
        response = json.loads(command(ORCA, *argv, *target, "--json"))
        if response.get("ok") is not True:
            raise OrcaError(str(response.get("error")))
        return response["result"]

    run = SCHEDULED_RUN.get()
    if (not run or not pin_local or len(args) < 2 or args[0] != "orchestration" or args[1] not in RUN_SENDER_MUTATIONS
            or "--from" not in args or "--run" not in args or args[args.index("--run") + 1] != run):
        return call(args)

    if "--retry-request" not in args:
        # One key for both attempts: a fenced first try and its retry apply at most once.
        args = (*args, "--retry-request", str(uuid.uuid4()))
    sender = args.index("--from") + 1
    owner = run_coordinator(run)
    if not owner:
        raise OrcaError("the scheduled Run has no coordinator")
    try:
        return call((*args[:sender], owner, *args[sender + 1:]))
    except RunSenderFenced:
        replacement = run_coordinator(run)
        if not replacement or replacement == owner:
            raise
        # Orca rejected the old sender before applying the write. Preserve the request and target.
        return call((*args[:sender], replacement, *args[sender + 1:]))


def project_meta():
    return github_state("project")


def with_project(use):
    return use(project_meta())


def project_fields():
    return with_project(_project_fields)


def _project_fields(meta):
    project, fields = meta["id"], meta["fields"]
    edits = []
    for key, option in (("Status", "In Progress"), ("Agent state", "Coding"), ("Agent", None)):
        f = fields[key]
        value = next(o["id"] for o in f["options"] if o["name"] == option) if option else None
        edits.append([f["id"], value])
    stage = fields["Agent state"]
    needs_you = next(o["id"] for o in stage["options"] if o["name"] == "Needs you")
    return project, edits, (stage["id"], needs_you)


record_hold = fleet_seat.record_hold


def publish_start(number, rec):
    tier = rec["route"]
    role = "research" if rec.get("research") else "coder"
    agent = f"{role} {tier[1]} {tier[2]}" + ("+advisor" if tier[3] else "") + " @" + rec["label"]
    if rec.get("fallback"):
        agent = card_agent(agent, False, rec["label"], tier)
    project, fields, _ = project_fields()
    for field, value in fields:
        command("gh", "project", "item-edit", "--project-id", project, "--id", rec["item"],
                "--field-id", field, *(("--single-select-option-id", value) if value else ("--text", agent)))
    if repo := rec.get("repo"):
        if note := rec.get("fallback"):
            fleet_seat.comment_once(command, repo, number, note, rec["dispatch"])
        fleet_seat.clear_wait(repo, number, role)


def inventory(repo_path, issues, repo, emit=log, host="local", counts=None):
    import account_usage
    run = runtime if host == "local" else lambda *args: account_usage.host_orca(host, *args)
    trees = run("worktree", "list", "--repo", "path:" + str(repo_path), "--limit", "10000")
    terms = run("terminal", "list", "--limit", "10000")
    if trees["truncated"] or terms["truncated"]:
        raise OrcaError("incomplete Orca inventory")
    agents = {term["worktreeId"] for term in terms["terminals"] if term.get("agentIdentity")}
    research = research_root() if host == "local" else None
    if counts is not None:
        counts[host] = len({term["worktreeId"] for term in terms["terminals"]
                            if term.get("agentIdentity") and (
                                (term.get("branch") or "").removeprefix("refs/heads/").startswith("task/")
                                or (research and Path(term.get("worktreePath") or "").parent == research))})
    repo_issues = [t for t in issues if t["repo"] == repo]
    for tree in trees["worktrees"]:
        branch = (tree["branch"] or "").removeprefix("refs/heads/")
        if not branch.startswith("task/"):
            path = Path(tree.get("path") or "")
            if not branch and research and path.parent == research and tree["id"] in agents:
                for t in repo_issues:
                    if t.get("research") and path.name.startswith(f"issue-{t['number']}-"):
                        t["busy"] = t["live"] = True
            continue
        # Only hr-relay worktrees link directly to the scheduling repository's issue numbers.
        linked = tree.get("linkedIssue") if repo == "hr-relay" else None
        matches = [t for t in repo_issues if t["branch"] == branch or t["number"] == linked]
        for t in matches:
            t["occupied"] = True
            t["tree"] = tree
            if tree["id"] in agents:
                t["busy"] = t["live"] = True
        if not matches and tree["id"] in agents:
            emit("skip", {"branch": branch, "reason": "live worktree has no matching open issue with owned paths"})
    return {t["handle"] for t in terms["terminals"]}


def base_sha(host, path, ticket):
    """Fetch the ticket's base on the execution host; refuse when its task branch already exists on origin."""
    ref = "refs/heads/" + ticket["base"].removeprefix("origin/")
    wanted = ["refs/heads/" + ticket["branch"]] if ticket["branch"] else []
    git = command if host == "local" else lambda *args: fleet_seat.account_usage.remote_output(host, path, args)
    git("git", "-C", str(path), "fetch", "--no-tags", "origin", ref + ":refs/remotes/" + ticket["base"])
    latest_refs = git("git", "-C", str(path), "ls-remote", "--heads", "origin", ref, *wanted)
    sha = git("git", "-C", str(path), "rev-parse", "--verify", ticket["base"]).strip()
    if latest_refs.split() != [sha, ref]:
        raise OrcaError(f"#{ticket['number']} base changed or task branch already exists on origin")
    return sha


def fill_tick(args, db, *, issues=None, heads=None, emit=log):
    repo_path = args.repo_path.resolve()
    remote = command("git", "-C", str(repo_path), "remote", "get-url", "origin").strip()
    m = re.fullmatch(r"(?:https://github\.com/|git@github\.com:)julianthant/(hr-relay|dot-agents)(?:\.git)?", remote)
    if not m:
        raise OrcaError("target checkout must belong to julianthant/hr-relay or julianthant/dot-agents")
    repo = m[1]
    claim_git = lambda *a: command("git", "-C", str(repo_path), *a)
    # Snapshot tickets are hr-relay issues, whatever repository their code is in: their claims live there.
    claim_remote = fleet_seat.claim_remote(claim_git, "hr-relay")
    claims = fleet_seat.read_claims(claim_git, claim_remote)

    def mark_claimed(items):
        for t in items:
            if t["number"] in claims:
                t["claimed"] = True
        return items

    everything = [dict(t) for t in (tickets() if issues is None else issues)]
    issues = mark_claimed([t for t in everything if t["repo"] == repo])
    cfg = fleet_seat.account_usage.load_config()
    cap = cfg.get("total_target_tickets", fleet_seat.TOTAL_TICKETS)
    wsl = "Juzzark-WSL"
    targets = {"local": cfg.get("local_target_tickets", float("inf"))}
    paths = {"local": repo_path}
    remote_target = cfg.get("hosts", {}).get(wsl, {}).get("target_tickets", 0)
    if remote_target > 0:
        targets[wsl] = remote_target

    def scan(items):
        counts = {}
        live = {"local": inventory(repo_path, items, repo, emit, "local", counts)}
        if wsl in targets:
            try:
                if wsl not in paths:
                    paths[wsl] = Path(fleet_seat.account_usage.host_checkout(wsl, repo))
                live[wsl] = inventory(paths[wsl], items, repo, emit, wsl, counts)
            except (OSError, ValueError, OrcaError, subprocess.TimeoutExpired) as exc:
                emit("skip", {"host": wsl, "reason": str(exc)})
                del targets[wsl]
                paths.pop(wsl, None)
        return live, counts, time.time()

    snapshot = scan(issues)
    holds_path = (args.holds or fleet_seat.HOLDS).resolve()

    def expired_provisional(held):
        return (held.get("admitted") is False and type(held.get("time")) is int
                and snapshot[2] - held["time"] >= fleet_seat.PROVISIONAL_CLAIM_TTL)

    def release_stale(ticket, held, remote, scanned):
        if ticket.get("live"):
            return False
        hosts = {"local", held.get("host") or "local", *cfg.get("hosts", {})}
        for host in sorted(hosts - set(scanned)):
            path = paths.get(host) or Path(fleet_seat.account_usage.host_checkout(host, repo))
            inventory(path, [ticket], repo, emit, host)
            if ticket.get("live"):
                return False
        with fleet_seat.host_lock("claim-admission"):
            fleet_seat.release_claim(claim_git, ticket["number"], held["sha"], remote)
        emit("released provisional claim", {"issue": ticket["number"], "repo": held["repo"]})
        return True

    # A claim this Run's fill made whose card has no Agent yet is a start still to confirm: resume it.
    pending = {}
    for t in issues:
        n = t["number"]
        if n not in claims or args.dry_run or (args.issue and n != args.issue):
            continue
        try:
            held = fleet_seat.read_claim(claim_git, n, claim_remote)
            if not held or held.get("issue") != n or held.get("repo") != "hr-relay":
                continue
            if expired_provisional(held):
                if release_stale(t, held, claim_remote, snapshot[0]):
                    del claims[n]
                    t.pop("claimed", None)
                continue
            if t.get("agent") or held.get("admitted") is not True or held.get("starter") != "tick":
                continue
            host = held.get("host", "local")
            pending[n] = held
            actor, run = supervisor(args)
            if held.get("run") != run:
                raise OrcaError(f"reconcile from its owning Run {held.get('run')}")
            path = paths.get(host)
            if not path:  # the start's host no longer takes new tickets; its worktree is still found there
                path = Path(fleet_seat.account_usage.host_checkout(host, repo))
                inventory(path, [t], repo, emit, host, {})
            t = dict(t, overlap_note=overlap_note(t, issues))
            if t.get("research") and (found := sorted(research_root().glob(f"issue-{n}-*"), key=os.path.getmtime)):
                t["tree"] = {"path": str(found[-1])}
            if not t.get("tree"):
                t["sha"] = base_sha(host, path, t)
            launch(db, path, t, host, args, holds_path, held, reserved=reservations(holds_path, pending, snapshot, n))
        except (OrcaError, OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as e:
            emit("pending", {"issue": n, "reason": str(e)})

    if repo == "dot-agents" and not args.dry_run and not args.issue:
        # Hand claims on dot-agents use its native issue numbers and are absent from the HR Relay snapshot.
        native = fleet_seat.claim_remote(claim_git, repo)
        for n in fleet_seat.read_claims(claim_git, native):
            try:
                held = fleet_seat.read_claim(claim_git, n, native)
                if not held or held.get("repo") != repo or held.get("issue") != n or not expired_provisional(held):
                    continue
                body = command("gh", "issue", "view", str(n), "-R", f"{OWNER}/{repo}", "--json", "body", "--jq", ".body")
                if branch := re.search(r"\btask/[\w-]+/[\w-]+", section(body, "Branch")):
                    release_stale(dict(number=n, branch=branch[0], repo=repo), held, native, ())
            except (OrcaError, OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as e:
                emit("pending", {"issue": n, "repo": repo, "reason": str(e)})

    refs = set(command("git", "-C", str(repo_path), "for-each-ref", "--format=%(refname:short)",
                       "refs/heads", "refs/remotes/origin").splitlines())
    repo_heads = (github_state("heads") if heads is None else heads)[repo]
    for t in issues:
        t["skip"] = []
        if t["branch"] in refs or "origin/" + (t["branch"] or "") in refs or t["branch"] in repo_heads:
            t["skip"].append("task branch exists")
        if not t["base"] or t["base"].removeprefix("origin/") not in repo_heads:
            t["skip"].append("base missing on origin")

    def seat(ticket, extra, state=snapshot, *, local_only=False):
        all_holds = json.loads(holds_path.read_text()) if holds_path.exists() else {}
        available = {}
        now = state[2]
        for host in targets:
            if local_only and host != "local":
                continue
            handles = state[0][host]
            planned = [h for h in extra if h["host"] == host]
            held = [h for handle, h in all_holds.items() if handle in handles and h["host"] == host]
            reserved = [rec for rec in reservations(holds_path, pending, state) if rec["host"] == host]
            if state[1].get(host, 0) + len(planned) + len(reserved) >= targets[host]:
                continue
            for rec in reserved:
                agent, model, effort = rec["route"][:3]
                held.append(dict(account=rec["account"], agent=agent, model=model, effort=effort))
            available[host] = held + planned
        if not available:
            return None, None, "ticket target reached"
        role = "research" if ticket.get("research") else "coder"
        reasons = []
        deferred = False
        candidates = fleet_seat.routes_for(role, ticket["route"], section(ticket.get("body", ""), "Tier"))
        for route in candidates:
            blocked = []
            if route[0] == "codex" and owed():
                deferred = True
                continue
            for host, held in available.items():
                acct, _, why = fleet_seat.choose(cfg, (route,), host, now, holds=held)
                if acct:
                    return acct, route, reasons
                blocked.extend(reason.partition(": ")[2] for reason in why)
            reasons.append(f"{fleet_seat.route_text(route)}: " + ", ".join(dict.fromkeys(blocked)))
        return None, None, "coordinator account restore pending" if deferred else reasons

    count = 0
    decisions = {}
    def owed():
        return owed_restores(db) if db else ()

    for ticket, acct, reason in fill_plan(issues, seat, args.issue, owed):
        route, n = ticket["route"], ticket["number"]
        decisions[n] = reason
        if reason:
            emit("skip", {"issue": n, "reason": reason})
            if reason == "no seat" and not args.dry_run and not ticket.get("research"):
                seat_wait(ticket, "coder", ticket["seat_reasons"], lambda: supervisor(args), snapshot[2])
            continue
        host = acct.get("host", "local")
        emit("would start" if args.dry_run else "start", dict(issue=n, repo=repo, branch=ticket["branch"],
            base=ticket["base"], host=host, agent=route[0], model=route[1], effort=route[2], advisor=route[3], account=acct["label"]))
        if not args.dry_run:
            # Refresh GitHub, ownership and the picker immediately before committing to side effects.
            current = mark_claimed([t for t in tickets(fresh=True) if t["repo"] == repo])
            latest = scan(current)
            if host not in targets:
                decisions[n] = "host unavailable"
                continue
            candidate = next(fill_plan(current, lambda r, extra, **opts: seat(r, extra, latest, **opts),
                                       n, owed), None)
            # A failed WSL usage refresh can hide its seat while the Mac can still take other tickets.
            if candidate and candidate[2] in ("no seat", "ticket target reached", "coordinator account restore pending"):
                if candidate[2] == "no seat" and not ticket.get("research"):
                    seat_wait(ticket, "coder", candidate[0]["seat_reasons"], lambda: supervisor(args), latest[2])
                decisions[n] = candidate[2]
                emit("skip", {"issue": n, "host": host, "reason": candidate[2]})
                continue
            if not candidate or not candidate[1] or candidate[1]["id"] != acct["id"] or candidate[1].get("host", "local") != host or any(
                candidate[0].get(k) != ticket.get(k) for k in ("branch", "base", "route", "paths", "item", "research")):
                raise OrcaError(f"#{n} readiness or seat changed")
            sha = base_sha(host, paths[host], ticket)
            _, run = supervisor(args)
            try:
                held = fleet_seat.claim(claim_git, "hr-relay", n, area=candidate[0].get("area"), cap=cap,
                                        starter="tick", run=run, host=host)
            except fleet_seat.ClaimTaken as e:
                # Another starter holds the ticket, or admission refused it: start nothing, write nothing, send nothing.
                decisions[n] = str(e) if isinstance(e, fleet_seat.ClaimRefused) else "claimed"
                emit("skip", {"issue": n, "reason": str(e)})
                for note in getattr(e, "__notes__", ()):
                    emit("claim release pending", {"issue": n, "reason": note})
                continue
            claims[n] = held["sha"]
            pending[n] = held
            try:
                launch(db, paths[host], dict(candidate[0], sha=sha, overlap_note=overlap_note(ticket, current)),
                       host, args, holds_path, held, reserved=reservations(holds_path, pending, latest, n))
            except Unclaimed:
                del claims[n], pending[n]
                raise
            except (OrcaError, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as e:
                emit("pending", {"issue": n, "reason": str(e)})
                continue
        count += 1
    if not count:
        emit("fill", "no eligible start")
    return decisions


def reservations(holds_path, pending, state, number=None):
    """Seats that pending claims of this fill hold: recorded start requests whose worker is not live."""
    requests = fleet_seat.account_usage.load_json(holds_path.with_name("seat-requests.json")) or {}
    found = []
    for n, held in pending.items():
        rec = requests.get(held["request"])
        if n == number or not rec or rec.get("terminal") in state[0].get(rec["host"], ()):
            continue
        found.append(rec)
    return found


def require_pane_less(run):
    pane = any(k.startswith(("ORCA_AGENT_", "ORCA_TERMINAL_", "ORCA_PANE_", "ORCA_WORKTREE_",
                             "ORCA_WORKSPACE_", "ORCA_TAB_", "ORCA_RUNTIME_SOURCE_")) for k in os.environ)
    if not run or pane:
        raise OrcaError("an explicit supervisor anchor and Run are for a pane-less invocation only")


def run_coordinator(run_id):
    run = runtime("orchestration", "run-show", "--id", run_id, "--full")["run"]
    if run["id"] != run_id:
        raise OrcaError("supervisor recovery returned a different Run")
    return run["coordinator_handle"]


def supervisor_terminals():
    listing = runtime("terminal", "list", "--limit", "10000")
    if listing["truncated"]:
        raise OrcaError("incomplete Orca terminal inventory for supervisor recovery")
    return {t["handle"] for t in listing["terminals"]}


def supervisor(args):
    if args.anchor or args.run:
        require_pane_less(args.run)
        if not args.anchor:
            raise OrcaError("an explicit supervisor anchor and Run are for a pane-less invocation only")
        owner = run_coordinator(args.run)
        if owner != args.anchor:
            if not getattr(args, "scheduled", False) or owner not in supervisor_terminals():
                raise OrcaError("supervisor anchor is not bound to the configured Run")
            args.anchor = owner
        return ["--from", args.anchor, "--run", args.run], args.run
    if not os.environ.get("ORCA_TERMINAL_HANDLE"):
        raise OrcaError("launch from the coordinating Run, or configure its launchd anchor and Run")
    current = runtime("orchestration", "run-current")
    if not current.get("runId"):
        raise OrcaError("launch requires a coordinating Run")
    return [], current["runId"]


def configure_codex_notice(path):
    config = path / ".codex/config.toml"
    if config.parent.is_symlink() or config.is_symlink():
        raise OrcaError("Codex config points outside its worktree")
    old = config.read_text() if config.exists() else ""
    expected = tomllib.loads(old)
    key = "hide_rate_limit_model_nudge"
    notice = expected.setdefault("notice", {})
    if notice.get(key) is True:
        return
    notice[key] = True
    # Accept an edit only if it changes exactly one parsed setting.
    dotted = "notice." + key + " = true"
    candidates = [
        re.sub(r"(?m)^(\s*(?:notice\.)?hide_rate_limit_model_nudge\s*=\s*)false\b", r"\g<1>true", old),
        re.sub(r"(?m)^(\s*\[notice\][^\n]*)$", r"\1\n" + key + " = true", old),
        re.sub(r"(\bhide_rate_limit_model_nudge\s*=\s*)false\b", r"\g<1>true", old),
        re.sub(r"(?m)^(\s*notice\s*=\s*\{)([^}]*)(\})",
               lambda m: m[1] + key + " = true" + (", " if m[2].strip() else "") + m[2] + m[3], old),
        dotted + "\n" + old,
    ]
    for content in candidates:
        try:
            if tomllib.loads(content) != expected:
                continue
        except tomllib.TOMLDecodeError:
            continue
        config.parent.mkdir(exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=config.parent, delete=False) as f:
            f.write(content)
            if config.exists():
                os.fchmod(f.fileno(), config.stat().st_mode & 0o777)
        os.replace(f.name, config)
        return content
    log("Codex notice", "preserved existing config layout; forward any model-switch prompt")


def worker_settings(path, route):
    if route[0] == "codex":
        settings = path / ".codex/config.toml"
    elif route[3]:
        settings = path / ".claude/settings.local.json"
    else:
        return None
    if settings.parent.is_symlink() or settings.is_symlink():
        raise OrcaError("worker setting points outside the worktree")
    before = settings.read_bytes() if settings.exists() else None
    if route[0] == "codex":
        exclude = Path(command("git", "-C", str(path), "rev-parse", "--path-format=absolute",
                               "--git-path", "info/exclude").strip())
        lines = exclude.read_text().splitlines() if exclude.exists() else []
        if ".codex/" not in lines:
            exclude.parent.mkdir(parents=True, exist_ok=True)
            exclude.write_text("".join(line + "\n" for line in [*lines, ".codex/"]))
        written = configure_codex_notice(path)
        if written is None:
            return None
    else:
        config = json.loads(before) if before is not None else {}
        config["advisorModel"] = route[3]
        written = json.dumps(config) + "\n"
        settings.parent.mkdir(exist_ok=True)
        settings.write_text(written)
    return settings, before, written.encode()


def remove_prelaunch_tree(repo, wt, existing_refs, settings_change):
    path = Path(wt["path"]).resolve()
    ref = "refs/heads/" + wt["branch"].removeprefix("refs/heads/")
    sha = wt.get("head")
    if not sha or ref in existing_refs or wt.get("isMainWorktree") or path == repo.resolve():
        raise OrcaError("unverified worktree ownership")
    trees = command("git", "-C", str(repo), "worktree", "list", "--porcelain", "-z").split("\0\0")
    expected = ["worktree " + str(path), "HEAD " + sha, "branch " + ref]
    if not any(tree.split("\0")[:3] == expected for tree in trees[1:]):
        raise OrcaError("checkout moved or has a different commit")
    if settings_change:
        settings, before, written = settings_change
        if settings.parent.is_symlink() or settings.is_symlink() or settings.read_bytes() != written:
            raise OrcaError("worker settings changed since preparation")
        if before is None:
            settings.unlink()
        else:
            settings.write_bytes(before)
    if command("git", "-C", str(path), "status", "--porcelain", "--untracked-files=all", "--ignored"):
        raise OrcaError("worktree contains local changes")
    removed = runtime("worktree", "rm", "--worktree", "id:" + wt["id"])
    if not removed.get("removed") or path.exists():
        raise OrcaError("worktree removal not confirmed")
    left = command("git", "-C", str(repo), "for-each-ref", "--format=%(objectname) %(worktreepath)", ref)
    if left:
        if left.rstrip("\n") != sha + " ":
            raise OrcaError("branch moved or is checked out elsewhere")
        command("git", "-C", str(repo), "update-ref", "-d", ref, sha)


def remote_tree_settings(host, repo, wt, route, *, rollback=False, change=None, existed=False):
    """Run this version of the settings and guarded cleanup helpers in the remote checkout."""
    import account_usage
    script = """import hashlib, json, os, re, subprocess, sys, tempfile, tomllib
from pathlib import Path
def command(*args):
    return subprocess.check_output(args, text=True)
def runtime(*args):
    reply = json.loads(command("orca", *args, "--environment", "local", "--json"))
    if not reply["ok"]: raise OSError("worktree removal failed")
    return reply["result"]
OrcaError = RuntimeError
def log(step, value):
    print(step, value, file=sys.stderr)
"""
    if rollback:
        script += inspect.getsource(remove_prelaunch_tree) + """
repo, wt, ref_existed, change = json.loads(sys.argv[1])
path = Path(wt["path"])
settings = None
if change:
    relative, old_digest, written_digest = change
    target = path / relative
    if target.parent.is_symlink() or target.is_symlink(): raise ValueError("settings path changed")
    written = target.read_bytes()
    if hashlib.sha256(written).hexdigest() != written_digest: raise ValueError("settings changed")
    before = None
    if old_digest is not None:
        before = subprocess.check_output(["git", "-C", str(path), "show", "HEAD:" + relative])
        if hashlib.sha256(before).hexdigest() != old_digest: raise ValueError("preserve original settings")
    settings = target, before, written
refs = ["refs/heads/" + wt["branch"].removeprefix("refs/heads/")] if ref_existed else []
remove_prelaunch_tree(Path(repo), wt, refs, settings)
print("null")
"""
        data = [str(repo), {k: wt.get(k) for k in ("id", "path", "branch", "head", "isMainWorktree")}, existed, change]
    else:
        script += inspect.getsource(configure_codex_notice) + inspect.getsource(worker_settings) + """
path, route = json.loads(sys.argv[1])
change = worker_settings(Path(path), route)
if change:
    target, before, written = change
    change = [str(target.relative_to(path)), hashlib.sha256(before).hexdigest() if before is not None else None,
              hashlib.sha256(written).hexdigest()]
print(json.dumps(change))
"""
        data = [wt["path"], route]
    return json.loads(account_usage.remote_output(host, repo, ["python3", "-c", script, json.dumps(data)]))


start_identity = fleet_seat.start_identity


def owed_restores(db):
    """Coordinator Codex accounts that review or watch records still owe. While one is owed the active
    Codex account may be a worker seat, so another Codex selection would record that seat as the coordinator's."""
    owed = {}
    for table, key, value in (("reviews", "run || ':' || issue", "state"), ("watch", "run || ':' || terminal", "state")):
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
            continue
        for k, raw in db.execute(f"SELECT {key},{value} FROM {table}"):
            try:
                rec = json.loads(raw or "null")
            except ValueError:
                continue
            if isinstance(rec, dict) and rec.get("coordinator"):
                owed[table + ":" + str(k)] = rec["coordinator"]
    return owed


def restore_coordinator(prior):
    if prior:
        fleet_seat.restore("local", "codex", prior, runtime)


class Unclaimed(OrcaError):
    """A start failed before any worker-start was sent: the prepared worktree and Task are undone, the claim released."""


def launch(db, repo_path, t, host, args, holds_path, claim, reserved=()):
    """Start the claimed ticket's worker, or confirm the start a lost reply left behind: every Orca write carries a
    request id derived from the claim, so repeating the call replays it instead of starting a second worker."""
    number, route = t["number"], t["route"]
    issue_repo = claim["repo"]
    research = t.get("research", False)
    role = "research" if research else "coder"
    named = t.get("named_route", route)
    if research:
        spec = (f"Research {OWNER}/{issue_repo}#{number} ({t['title']}). Read its current issue and follow its research brief. "
                "Work read-only from this detached origin/development checkout. Change no repository files, create no branch, "
                "and make no commits, pushes, or PRs. Deliver the findings as the issue specifies, then send worker_done "
                "with the report or its location to the coordinating Run. Report a failed outcome if you cannot finish.")
    else:
        spec = (f"/goal Implement {OWNER}/{issue_repo}#{number} ({t['title']}).\n"
                "Load the worker skill and follow it for this ticket. "
                f"Work only on {t['branch']} in this worktree, within the issue's owned paths and coder route. "
                "Keep the worktree-local Codex notice setting out of commits.")
        spec += f"\n{fleet_seat.claim_line(issue_repo, number, claim['sha'])}\n"
    actor, run = supervisor(args)
    import account_usage
    remote = host != "local"
    if route[0] in fleet_seat.SLOT_AGENTS and not fleet_seat.mac_host(host):
        raise OrcaError(f"{route[0]} requires the local Mac")
    if research and remote:
        raise OrcaError("detached research requires a local checkout")
    claim_git = lambda *a: command("git", "-C", str(args.repo_path.resolve()), *a)
    claim_remote = fleet_seat.claim_remote(claim_git, issue_repo)
    try:
        claim = fleet_seat.owned_claim(claim_git, number, claim["sha"], claim_remote, repo=issue_repo)
    except fleet_seat.ClaimTaken as e:
        raise OrcaError(str(e)) from e
    admission = (claim_git, issue_repo, claim_remote, claim["sha"])
    git = command if not remote else lambda *args: account_usage.remote_output(host, repo_path, args)
    tree_command = runtime if not remote else lambda *args: account_usage.host_orca(host, *args)
    branch = t["branch"]
    wt = t.get("tree")
    created = not wt
    existing_refs = set()
    if wt:
        path = Path(wt["path"])
    elif research:
        folder = research_root()
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = Path(tempfile.mkdtemp(prefix=f"issue-{number}-", dir=folder))
    else:
        existing_refs = set(git("git", "-C", str(repo_path), "for-each-ref", "--format=%(refname)", "refs/heads").splitlines())
        if remote and "refs/heads/" + branch in existing_refs:
            raise OrcaError(f"{host}: task branch already exists")
        wt = tree_command("worktree", "create", "--repo", "path:" + str(repo_path), "--name", branch[5:].replace("/", "."),
                     "--branch", branch, "--base-branch", t["base"], "--no-parent", "--setup", "skip")["worktree"]
        path = Path(wt["path"])
    settings_change = task = None
    # A recorded request means an earlier attempt sent worker-start, whose worker may be running: until that start
    # is reconciled, a failure keeps the claim, the Task and the worktree.
    resumed = claim["request"] in (fleet_seat.account_usage.load_json(holds_path.with_name("seat-requests.json")) or {})

    def rollback(e):
        if resumed:
            raise OrcaError(f"#{number} claimed: resumed start for Task {task} pending, worktree {path} kept: {e}") from e
        left = ""
        if task:
            try:
                runtime("orchestration", "task-update", *actor, "--id", task, "--status", "failed", "--result", "cancelled")
            except (OSError, OrcaError, ValueError, subprocess.TimeoutExpired) as cancel_error:
                left = f"; inspect uncancelled Task {task} ({cancel_error})"
        tree = f"rolled back worktree {path}"
        try:
            if not created:
                tree = f"kept worktree {path}"
            elif research:
                if (path / ".git").is_file():
                    git("git", "-C", str(repo_path), "worktree", "remove", str(path))
                else:
                    path.rmdir()
            elif remote:
                remote_tree_settings(host, repo_path, wt, route, rollback=True, change=settings_change,
                                     existed="refs/heads/" + branch in existing_refs)
            else:
                remove_prelaunch_tree(repo_path, wt, existing_refs, settings_change)
        except (OSError, OrcaError, ValueError, subprocess.TimeoutExpired) as cleanup_error:
            log("prelaunch cleanup", {"issue": number, "worktree": str(path), "reason": str(cleanup_error)})
            tree = f"inspect prepared worktree {path}"
        release_claim(args, number, claim)
        raise Unclaimed(f"#{number}: {e}{left}; {tree}") from e

    try:
        if research and created:
            git("git", "-C", str(repo_path), "worktree", "add", "--detach", str(path), t["sha"])
        if research:
            wt = tree_command("worktree", "show", "--worktree", "path:" + str(path))["worktree"]
            if Path(wt["path"]).resolve() != path.resolve() or wt.get("isMainWorktree"):
                raise OrcaError("Orca selected a different research worktree")
        actual_branch = git("git", "-C", str(path), "branch", "--show-current").strip()
        if (wt["branch"] or "").removeprefix("refs/heads/") != (branch or "") or actual_branch != (branch or ""):
            raise OrcaError("created worktree does not match the requested branch state")
        if created and git("git", "-C", str(path), "rev-parse", "HEAD").strip() != t["sha"]:
            raise OrcaError("created worktree has a different base commit")
        created_task = runtime("orchestration", "task-create", *actor, "--task-title", f"#{number} {role}",
                               "--spec", spec, "--full", "--retry-request", derived_request(claim, "task"))["task"]
        task = created_task["id"]
        task_spec = created_task.get("spec")
        if not research and task_spec is None:
            tasks = runtime("orchestration", "task-list", "--run", run, "--full")["tasks"]
            task_spec = next((t.get("spec") for t in tasks if t["id"] == task), None)
        rec = dict(host=host, task=task, run=run, worktree=wt["id"], path=str(path), item=t["item"],
                   time=int(time.time()), holds=str(holds_path), research=research, stage=t.get("stage"),
                   claim=claim["sha"], request=claim["request"])
        if t.get("repo"):
            rec["repo"] = f"{OWNER}/{t['repo']}"
        if t.get("overlap_note"):
            rec["overlap_note"] = t["overlap_note"]
    except Exception as e:
        rollback(e)

    attempting = False

    def prepare(row, selected, reason):
        nonlocal attempting, settings_change
        if remote:
            settings_change = remote_tree_settings(host, repo_path, wt, selected)
        elif not research:
            settings_change = worker_settings(path, selected)
        attempting = True

    try:
        candidates = fleet_seat.routes_for(role, named, section(t.get("body", ""), "Tier"))
        if owed_restores(db):
            candidates = [r for r in candidates if r[0] != "codex"]
        started = fleet_seat.start(account_usage.load_config(), role, number, host, named, runtime=runtime, holds_path=holds_path,
                               reserved=reserved, before_start=prepare, candidates=candidates, request=claim["request"],
                               admission=admission, task_spec=task_spec,
                               worker_args=(*actor, "--task", task, "--worktree", "path:" + str(path),
                                            *(("--keep-open",) if not research else ())))
    except StartNotApplied as e:
        if resumed:
            rollback(e)
        # Orca confirmed no start effects: free the ticket and keep the prepared worktree for inspection.
        with fleet_seat.edit_holds(holds_path.with_name("seat-requests.json")) as requests:
            requests.pop(claim["request"], None)
        release_claim(args, number, claim)
        failure = Unclaimed(f"#{number}: Orca confirmed no start effects; inspect prepared worktree {path}: {e}")
        for note in getattr(e, "__notes__", ()):
            failure.add_note(note)
        raise failure from e
    except (OrcaError, OSError, ValueError, KeyError, fleet_seat.NoSeat, fleet_seat.ClaimTaken, subprocess.SubprocessError) as e:
        if not attempting:
            rollback(e)
        raise OrcaError(f"#{number} claimed: start receipt unavailable for Task {task}: {e}") from e
    if error := started.get("restore_error"):
        log("seat restore pending", {"issue": number, "host": host, "reason": error})
    rec.update(account=started["account"], label=started["label"], route=started["route"],
               fallback=fleet_seat.fallback_note(named, started["route"], started.get("fallback")),
               dispatch=started["dispatch"], terminal=started["terminal"],
               turn_observed=started["route"][0] == "grok" and started.get("turn_observed"))
    confirm_start(db, number, rec, actor)


def derived_request(claim, purpose):
    return str(uuid.uuid5(uuid.UUID(claim["request"]), purpose))


def release_claim(args, number, claim):
    git = lambda *a: command("git", "-C", str(args.repo_path.resolve()), *a)
    try:
        fleet_seat.release_claim(git, number, claim["sha"], fleet_seat.claim_remote(git, claim["repo"]))
    except (OSError, OrcaError, subprocess.SubprocessError) as e:
        log("claim release pending", {"issue": number, "reason": str(e)})


def codex_prompt(tail):
    for index in reversed(range(len(tail))):
        if re.match(r"^\s*(?:hooks need review\b|switch model\?|approaching rate limits\s*$)", tail[index], re.I):
            choices = []
            for line in tail[index + 1:]:
                if re.match(r"^\s*[›❯>]?\s*\d+[.)] ", line):
                    choices.append(line)
                elif line.strip():
                    break
            if tail[index].strip().lower() != "approaching rate limits" or choices:
                return "\n".join([tail[index], *choices])
    return None


def fleet_workers(run, *, include_remote=True, on=None):
    cursor = []
    seen = set()
    host_args = ("--on", on) if on else ("--include-remote",) if include_remote else ()
    while True:
        inventory = runtime("orchestration", "worker-list", "--run", run, *host_args,
                            "--full", "--limit", "100", *cursor)
        yield from inventory["workers"]
        page = inventory["page"]
        if not page["hasMore"]:
            return
        next_cursor = page["nextCursor"]
        if not next_cursor or next_cursor in seen:
            raise OrcaError("incomplete Orca worker inventory")
        seen.add(next_cursor)
        cursor = ["--cursor", next_cursor]


class WorkerInventory:
    def __init__(self, run):
        self.run = run

    @cached_property
    def _listing(self):
        try:
            return tuple(fleet_workers(self.run))
        except (OrcaError, OSError, KeyError, ValueError, subprocess.TimeoutExpired) as error:
            return error

    @property
    def rows(self):
        if isinstance(self._listing, Exception):
            raise self._listing
        return self._listing

    def invalidate(self):
        self.__dict__.pop("_listing", None)


def pass_workers(run, inventory):
    if inventory is None:
        return fleet_workers(run)
    if inventory.run != run:
        raise OrcaError("worker inventory belongs to a different Run")
    return inventory.rows


def worker_host(worker):
    return (worker.get("server") or {}).get("name") or worker.get("host") or "local"


def inspect_worker(dispatch):
    return runtime("orchestration", "worker-show", "--dispatch", dispatch, "--full")


def released_worker(worker):
    return worker.get("terminalState") == "released" and worker["dispatchStatus"] in ("completed", "failed")


def worker_worktree(worker):
    return (((worker.get("projection") or {}).get("workspace") or {}).get("id")
            or (worker.get("resource") or {}).get("worktreeId"))


class ReleasedDispatchHistory:
    def __init__(self, db, run):
        self.db = db
        self.run = run

    @cached_property
    def facts(self):
        self.db.execute("CREATE TABLE IF NOT EXISTS released_dispatches (run TEXT, dispatch TEXT, status TEXT, facts TEXT,"
                        " PRIMARY KEY(run,dispatch,status))")
        return {(dispatch, status): json.loads(facts) for dispatch, status, facts in self.db.execute(
            "SELECT dispatch,status,facts FROM released_dispatches WHERE run=?", (self.run,))}

    def cached(self, worker):
        if worker and released_worker(worker):
            facts = self.facts.get((worker["dispatchId"], worker["dispatchStatus"]))
            if facts and (facts["dispatch"]["id"], facts["dispatch"]["runId"], facts["dispatch"]["taskId"]) == (
                    worker["dispatchId"], self.run, worker["taskId"]):
                return facts
        return None

    def remember(self, worker, show):
        dispatch = show["dispatch"]
        receipt = show.get("worker") or {}
        if (not released_worker(worker) or dispatch.get("status") != worker["dispatchStatus"]
                or ((show.get("projection") or {}).get("resource") or {}).get("releaseState") != "released"):
            return
        key = (dispatch["id"], dispatch["status"])
        report = failure_of(show)
        reported = isinstance(report, dict) and report.get("provenance") == "worker_report"
        checkpoint = reported and report.get("outcome") == "failed" and report.get("reportPath")
        effective = ((receipt.get("startOptions") or {}).get("launch") or {}).get("effective") or {}
        facts = {
            "dispatch": {k: dispatch.get(k) for k in ("id", "runId", "taskId", "followUpOf", "retryOfDispatchId")},
            "worktree": worker_worktree(worker),
            "worker": {"startOptions": {"launch": {"effective":
                {k: effective.get(k) for k in ("agent", "model", "effort")}}}},
            "finished": not checkpoint and (dispatch["status"] != "failed" or reported or receipt.get("state") == "stopped"),
        }
        if self.facts.get(key) != facts:
            with self.db:
                self.db.execute("INSERT OR REPLACE INTO released_dispatches VALUES (?,?,?,?)",
                                (self.run, *key, json.dumps(facts)))
            self.facts[key] = facts

    def read(self, dispatch, worker):
        if facts := self.cached(worker):
            return facts
        show = inspect_worker(dispatch)
        if worker and released_worker(worker):
            attempt = show["dispatch"]
            if (attempt["id"], attempt["runId"], attempt["taskId"]) != (dispatch, self.run, worker["taskId"]):
                raise OrcaError("Dispatch identity changed")
            self.remember(worker, show)
        return show


def remote_start_dispatch(run, task, host, inventory=None):
    return next((w["dispatchId"] for w in pass_workers(run, inventory)
                 if w.get("runId", run) == run and w.get("taskId") == task and worker_host(w) == host), None)


def execution_worker_show(host, path, dispatch_id):
    import account_usage
    # A paired worker-show can return the coordinator's server record. Query Orca on the execution host.
    response = json.loads(account_usage.remote_output(
        host, Path(path), ("orca", "orchestration", "worker-show", "--dispatch", dispatch_id,
                           "--full", "--environment", "local", "--json")))
    if response.get("ok") is not True:
        raise OrcaError(f"{host}: worker-show failed: {response.get('error')}")
    return response["result"]


def record_fill_worker(db, number, rec, path):
    if rec.get("research"):
        record_hold(rec)
        return
    run = rec["run"]
    current = review_state(db, run, number)
    if current and current["coder"] != rec["dispatch"]:
        return
    record_hold(rec)
    if current:
        return
    _, model, effort, advisor = rec["route"]
    agent = f"coder {model} {effort}" + ("+advisor" if advisor else "") + " @" + rec["label"]
    if rec.get("fallback"):
        agent = card_agent(agent, False, rec["label"], rec["route"])
    state = dict(path=path, host=rec.get("host", "local"), holds=rec["holds"], model=model, agent=agent,
                 history=[], stage="Coding")
    if rec.get("repo"):
        state["repo"] = rec["repo"]
    assign_coder(state, rec["dispatch"], rec["terminal"])
    # The model is recorded once this coder reports or asks for review, not at its start (#89).
    save_review(db, run, number, state)


def grok_turn_observed(dispatch, host="local"):
    # Orca can mark a pasted prompt accepted. An exact transcript shows whether Grok responded.
    try:
        read = watch_host_call(host, "orchestration", "worker-read", "--dispatch", dispatch,
                               "--source", "transcript", "--limit", "20", "--full")
    except (OrcaError, OSError, ValueError, subprocess.TimeoutExpired):
        return None
    if not (read.get("dispatchId") == dispatch and read.get("provider") == "grok"
            and read.get("source") == "transcript" and read.get("sourceExact") is True):
        return None  # not this Dispatch's exact transcript: no evidence either way
    return any(m.get("role") in ("assistant", "reasoning", "tool") and m.get("blocks")
               for m in (read.get("transcript") or {}).get("messages", ()))


def startup_needs_you(number, rec, actor, prompt):
    notice = {"issue": number, "task": rec["task"], "dispatch": rec["dispatch"], "prompt": prompt}
    # Orca replays a send with the same request id, so a prompt is forwarded once however often fill sees it.
    runtime("orchestration", "send", *actor, "--to", "run:" + rec["run"], "--type", "status",
            "--subject", f"#{number} waiting for operator input", "--body", json.dumps(notice, ensure_ascii=False),
            "--retry-request", derived_request(rec, "notice:" + prompt))
    if rec.get("stage") != "Needs you":
        project, _, (field, option) = project_fields()
        command("gh", "project", "item-edit", "--project-id", project, "--id", rec["item"],
                "--field-id", field, "--single-select-option-id", option)
        rec["stage"] = "Needs you"
    post_overlap_note(number, rec)
    log("waiting for operator input", notice)


def confirm_start(db, number, rec, actor):
    task, run, dispatch_id = rec["task"], rec["run"], rec["dispatch"]
    host = rec.get("host", "local")
    worker_rpc = runtime
    if host != "local":
        import account_usage
        worker_rpc = lambda *args: account_usage.host_orca(host, *args)
    try:
        show = runtime("orchestration", "worker-show", "--dispatch", dispatch_id, "--full")
        bound = show["dispatch"]
        if (bound["id"], bound["taskId"], bound["runId"]) != (dispatch_id, task, run):
            raise OrcaError("coordinator Dispatch identity changed")
        path = rec["path"]
        if host != "local" and (show.get("worker") or {}).get("stage") == "server_record":
            show = execution_worker_show(host, path, dispatch_id)
    except (OrcaError, OSError, ValueError, subprocess.TimeoutExpired) as e:
        raise OrcaError(f"#{number} claimed: inspect Task {task} in Run {run}: {e}") from e
    dispatch = show["dispatch"]
    worker = show.get("worker") or {}
    if (dispatch["id"], dispatch["taskId"]) != (dispatch_id, task) or worker.get("worktreeId") != rec["worktree"]:
        raise OrcaError(f"#{number} claimed: unverified worker for Task {task}")
    terminal = dispatch.get("assigneeHandle")
    if bound.get("retryOfDispatchId") or dispatch.get("retryOfDispatchId"):
        raise OrcaError(f"#{number} claimed: Task {task} has a different attempt; inspect {dispatch_id}")
    if rec["terminal"] != terminal:
        raise OrcaError(f"#{number} claimed: assignee changed for Dispatch {dispatch_id}")
    resource = (show.get("projection") or {}).get("resource") or {}
    released_failure = worker["state"] == "failed" and resource.get("terminalState") == "released"
    if not released_failure:
        record_fill_worker(db, number, rec, path)
    grok = rec["route"][0] == "grok"
    if (grok and dispatch.get("status") != "completed" and not rec.get("turn_observed")
            and not grok_turn_observed(dispatch_id)):
        startup_needs_you(number, rec, actor, "Orca has no observed Grok turn. Inspect the worker before retrying.")
        return
    if released_failure or dispatch.get("status") == "completed":
        if (show.get("terminal") or {}).get("handle") == terminal and not released_failure:
            post_overlap_note(number, rec)
        log("already settled", {"issue": number, "task": task, "dispatch": dispatch_id, "state": worker["state"]})
        return
    if rec["route"][0] == "codex":
        observed_terminal = show.get("terminal") or {}
        observation = show.get("observation") or {}
        wait = observation.get("agentWait") or observed_terminal.get("agentWait")
        prompt = None
        if observed_terminal:
            if observed_terminal.get("handle") != terminal:
                raise OrcaError(f"#{number} claimed: worker terminal identity changed")
            tail = worker_rpc("terminal", "read", "--terminal", terminal, "--screen")["terminal"]["tail"]
            prompt = codex_prompt(tail)
        if not observed_terminal and "agentWait" not in observation:
            raise OrcaError(f"#{number} claimed: no Codex startup observation for {dispatch_id}")
        if prompt or wait:
            startup_needs_you(number, rec, actor, prompt or wait)
            return
    if worker["state"] != "ready" and not (grok and worker.get("stage") == "turn_start_unobserved"):
        raise OrcaError(f"#{number} claimed: inspect {dispatch_id}, worker state {worker['state']}")
    post_overlap_note(number, rec)
    publish_start(number, rec)
    log("started", {"issue": number, "dispatch": dispatch_id})


def fill(args, *, issues=None, heads=None, emit=log):
    import fcntl
    state = Path.home() / ".local/state/dev-auto"
    path = state / "starts.sqlite"
    if args.dry_run:
        if path.exists():
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                return fill_tick(args, db, issues=issues, heads=heads, emit=emit)
        return fill_tick(args, None, issues=issues, heads=heads, emit=emit)
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (state / "fill.lock").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if getattr(args, "release", None) is not None:
                raise OrcaError("another tick is active; retry release after it finishes")
            log("fill", "another tick is active")
            return
        if getattr(args, "release", None) is not None:
            git = lambda *a: command("git", "-C", str(args.repo_path.resolve()), *a)
            remote = fleet_seat.claim_remote(git, "hr-relay")
            held = fleet_seat.read_claim(git, args.release, remote)
            if held:
                fleet_seat.release_claim(git, args.release, held["sha"], remote)
            log("released" if held else "no claim", {"issue": args.release})
            return
        with sqlite3.connect(path) as db:
            fill_tick(args, db)


def review_route(body):
    match = re.search(r"(?im)\bReviewer:[ \t]*([^\n·]+)", body)
    value = re.split(r"(?i)\bTier:", match[1])[0].strip(" .") if match else ""
    coder = coder_route(body)
    route = coder_route("Coder: " + value)
    if explicit := re.fullmatch(r"(antigravity|cursor)\s*/\s*([a-z0-9.-]+)\s*/\s*(-|low|medium|high|xhigh|max)",
                                value.lower()):
        agent, model, effort = explicit.groups()
        if agent == "cursor" and model == "claude-sonnet-5-5":
            model += "-" + effort
        route = agent, model, "-" if agent == "antigravity" else effort, None
    if coder and coder[0] in ("grok", "cursor") and not research_brief(body):
        if not route or route[0] != "claude" or not route[1].startswith("claude-sonnet-"):
            raise RouteError("Grok coding needs a Sonnet reviewer")
    if re.match(r"(?i)^none\b", value) and re.search(r"(?i)\bTier:\s*UI,?\s+simple\b", body):
        return None
    if not route or route[0] not in ("claude", "codex", "antigravity", "cursor"):
        raise RouteError("issue needs a reviewer route or an explicit simple UI exemption")
    return route


def mail_payload(message):
    payload = message.get("payload")
    if isinstance(payload, str):
        payload = json.loads(payload)
    return payload if isinstance(payload, dict) else {}


class ReviewMailbox:
    ISSUE_PREFIX = re.compile(r"^#(\d+)(?=[:\s]|$)")

    def __init__(self, db, run, messages, tasks=(), inventory=None):
        self.history = ReleasedDispatchHistory(db, run)
        self.inventory = inventory
        self.successes, self.failures = {}, {}
        self.by_task, self.by_terminal, self.by_issue, self.issue_tasks = {}, {}, {}, {}
        self.task_created = {}
        self.lineage_reads = {}
        self.last_success = -1
        for task in tasks:
            if created := task.get("created_at"):
                self.task_created[task["id"]] = created.replace(" ", "T")[:19]
            title = task.get("task_title") or task.get("title") or ""
            issue = self.ISSUE_PREFIX.match(title) or re.search(r"hr-relay ?#(\d+)\b", task.get("spec") or "")
            if issue:
                self.issue_tasks.setdefault(int(issue[1]), set()).add(task["id"])
        for message in sorted(messages, key=lambda m: m["sequence"]):
            if message["type"] != "worker_done":
                continue
            payload = mail_payload(message)
            dispatch, outcome = payload.get("dispatchId"), payload.get("outcome")
            if not dispatch:
                continue
            if outcome == "failed":
                self.failures.setdefault(dispatch, []).append(message)
            if outcome != "succeeded":
                continue
            self.successes.setdefault(dispatch, []).append(message)
            self.last_success = message["sequence"]
            if task := payload.get("taskId"):
                self.by_task.setdefault(task, set()).add(dispatch)
            if terminal := message.get("from_handle"):
                self.by_terminal.setdefault(terminal, set()).add(dispatch)
            if issue := self.ISSUE_PREFIX.match(message.get("subject") or ""):
                self.by_issue.setdefault(int(issue[1]), set()).add(dispatch)

    def read_lineage(self, dispatch, worker):
        row = worker or {}
        key = (dispatch, row.get("dispatchStatus"), row.get("terminalState"))
        if key not in self.lineage_reads:
            self.lineage_reads[key] = self.history.read(dispatch, worker)
        return self.lineage_reads[key]

    def related(self, state, number, latest):
        run = self.history.run
        workers = {w["dispatchId"]: w for w in (self.inventory.rows if self.inventory else ())
                   if w.get("runId", run) == run}
        coder = state["coder"]
        task_ids = set(self.issue_tasks.get(number, ()))
        coder_worker = workers.get(coder, {})
        if task := coder_worker.get("taskId"):
            task_ids.add(task)
        if latest and (task := mail_payload(latest).get("taskId")):
            task_ids.add(task)
        terminals = {state.get("coder_terminal"), latest.get("from_handle")}
        if terminal := coder_worker.get("agentTerminalHandle"):
            terminals.add(terminal)
        terminals.discard(None)
        related = set(self.by_issue.get(number, ()))
        for terminal in terminals:
            related.update(self.by_terminal.get(terminal, ()))
        for task in task_ids:
            related.update(self.by_task.get(task, ()))

        coder_worktree = worker_worktree(coder_worker) or (self.history.cached(coder_worker) or {}).get("worktree")
        unplaced = self.successes.keys() - workers.keys()
        children = {}
        for dispatch, worker in workers.items():
            resource = worker.get("resource") or {}
            facts = self.history.cached(worker) or {}
            workspace = worker_worktree(worker) or facts.get("worktree")
            if not workspace and dispatch in self.successes:
                unplaced.add(dispatch)
            if (worker.get("taskId") in task_ids or worker.get("agentTerminalHandle") in terminals
                    or (workspace and (workspace == coder_worktree
                                       or state.get("path") in (workspace, workspace.partition("::")[2])))):
                related.add(dispatch)
            attempt = facts.get("dispatch", {})
            parent = attempt.get("retryOfDispatchId") or attempt.get("followUpOf") or resource.get("originDispatchId")
            if parent and parent != dispatch:
                children.setdefault(parent, set()).add(dispatch)
        # Before the coder reports, its Task creation still rules out older unplaced mail.
        if not latest and (created := self.task_created.get(coder_worker.get("taskId"))):
            unplaced = {dispatch for dispatch in unplaced
                        if not (sent := self.successes[dispatch][-1].get("created_at"))
                        or sent.replace(" ", "T")[:19] >= created}
        # The inventory and saved lineage only nominate candidates. Orca's ancestry still decides ownership.
        known, pending = {coder}, [coder]
        while pending:
            for child in children.get(pending.pop(), ()):
                if child not in known:
                    known.add(child)
                    pending.append(child)
        return workers, (related | known | unplaced) - {coder}


CHECKPOINT_HANDOFF = "handed off with a checkpoint"
USAGE_REPORT = re.compile(r"\b(?:(?:usage|rate|5[- ]?hour|5h|weekly|session)\s+limit|quota (?:exhausted|exceeded))\b",
                          re.IGNORECASE)


def failed_reviews(db, run, state, mailbox):
    """The reviewer's failed reports, except while watch restarts it from a handoff."""
    terminal = (state.get("reviewer") or {}).get("terminal")
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='watch'").fetchone():
        row = db.execute("SELECT state FROM watch WHERE run=? AND terminal=?", (run, terminal)).fetchone()
        watch = json.loads(row[0]) if row else {}
        pending = watch.get("pending")
        if watch.get("handoff") or (pending and not pending.get("crash")):
            return []
    return mailbox.failures.get(state["expected"], [])


def latest_coder_report(state, number, mailbox, handled, *, after=-1):
    reports = mailbox.successes.get(state["coder"], ())
    latest = reports[-1] if reports else {}
    cutoff = max(after, latest.get("sequence", -1))
    if mailbox.last_success > cutoff:
        workers, related = mailbox.related(state, number, latest)
        candidates = []
        for dispatch in related:
            for message in reversed(mailbox.successes.get(dispatch, ())):
                if message["sequence"] <= cutoff:
                    break
                if message["id"] not in handled:
                    candidates.append((dispatch, message))
                    break

        def read(dispatch):
            return mailbox.read_lineage(dispatch, workers.get(dispatch))

        for dispatch, message in sorted(candidates, key=lambda row: row[1]["sequence"], reverse=True):
            if in_coder_chain(dispatch, state["coder"], mailbox.history.run, read=read):
                launch = ((read(dispatch).get("worker") or {}).get("startOptions") or {}).get("launch") or {}
                # Shown on the card; recorded for reviewer choice only when this coder reports green.
                if model := (launch.get("effective") or {}).get("model"):
                    state["model"] = model
                terminal = message.get("from_handle") or latest.get("from_handle") or state.get("coder_terminal")
                assign_coder(state, dispatch, terminal)
                return [message]
    return [latest] if latest and latest["sequence"] > after else []


def green_report(ticket, body):
    name = ticket["repo"]
    repo = f"{OWNER}/{name}"
    branch = ticket["branch"]
    head = github_state("heads")[name].get(branch)
    if head not in re.findall(r"(?i)\b[0-9a-f]{40}\b", body):
        return None
    workflow, event = github_poller.task_workflow(name)
    cached = github_state("runs", repo=name, sha=head, workflow=workflow, event=event)
    if not cached or (cached[0]["head_branch"], cached[0]["status"], cached[0]["conclusion"]) != (
            branch, "completed", "success"):
        return None
    # The report would start a reviewer or advance to merge. Recheck the exact head once.
    current = command("gh", "api", f"repos/{repo}/git/matching-refs/heads/{branch}", "--jq",
                      f'.[] | select(.ref == "refs/heads/{branch}") | .object.sha').strip()
    if current != head:
        return None
    runs = json.loads(command("gh", "run", "list", "--repo", repo, "--branch", branch, "--commit", head,
                              "--workflow", workflow, "--event", event, "--limit", "1",
                              "--json", "headSha,headBranch,status,conclusion"))
    if runs and runs[0] == {"headSha": head, "headBranch": branch, "status": "completed", "conclusion": "success"}:
        return head


SONNET_ADVISOR = ("claude", "claude-sonnet-5-5", "medium", "opus")


def ui_advisor_route(body, coder, reviewer, models):
    return (coder == reviewer == SONNET_ADVISOR
            and re.search(r"(?i)\bTier:\s*UI,?\s+multi-step\b", body)
            and fleet_seat.sonnet_only(models))


def review_seat(ticket, route, coder_models, codex_owed):
    body = ticket.get("body", "")
    ui_advisor = ui_advisor_route(body, ticket.get("route"), route, coder_models)
    if (route == ticket.get("route") == SONNET_ADVISOR and SONNET_ADVISOR[1] in coder_models
            and not re.search(r"(?i)\bTier:\s*UI,?\s+multi-step\b", body)):
        raise OrcaError("reviewer must use a different model from the coder")
    candidates = fleet_seat.routes_for("reviewer", route, section(body, "Tier"))
    return [r for r in candidates if r[0] != "codex" or not codex_owed], ui_advisor


def seat_wait(ticket, role, reasons, supervisor_for_wait, now):
    def notify(note, request):
        actor, run = supervisor_for_wait()
        runtime("orchestration", "send", *actor, "--to", "run:" + run, "--type", "status",
                "--subject", f"#{ticket['number']}: waiting for a {role} seat", "--body", note, "--retry-request", request)

    fleet_seat.wait_for_seat(command, f"{OWNER}/{ticket['repo']}", ticket["number"], role, reasons, now, notify)


def review_card(ticket, stage, agent):
    def ids(meta):
        fields = meta["fields"]
        options = {o["name"]: o["id"] for o in fields["Agent state"]["options"]}
        return meta["id"], fields["Agent"]["id"], fields["Agent state"]["id"], options[stage]
    project, agent_field, stage_field, option = with_project(ids)
    for field, flag, value in ((agent_field, "--text", agent), (stage_field, "--single-select-option-id", option)):
        command("gh", "project", "item-edit", "--project-id", project, "--id", ticket["item"],
                "--field-id", field, flag, value)


def review_state(db, run, number):
    db.execute("CREATE TABLE IF NOT EXISTS reviews (run TEXT, issue INTEGER, state TEXT, PRIMARY KEY(run,issue))")
    row = db.execute("SELECT state FROM reviews WHERE run=? AND issue=?", (run, number)).fetchone()
    return json.loads(row[0]) if row else None


def save_review(db, run, number, state):
    with db:
        db.execute("INSERT OR REPLACE INTO reviews VALUES (?,?,?)", (run, number, json.dumps(state)))


def recorded_coder_models(db, repo, issue):
    """The only source of coder models a reviewer must avoid: rows written when a coder reports green (#89)."""
    if not repo or not db.execute("SELECT 1 FROM sqlite_master WHERE name='review_coder_models'").fetchone():
        return []
    return list(dict.fromkeys(model for (model,) in db.execute(
        "SELECT model FROM review_coder_models WHERE repo=? AND issue=? ORDER BY rowid", (repo, issue)) if model))


def remember_coder_models(db, repo, issue, state, *observed):
    models = recorded_coder_models(db, repo, issue)
    models = list(dict.fromkeys([*models, *(model for model in observed if model)]))
    if repo and models:
        db.execute("CREATE TABLE IF NOT EXISTS review_coder_models (repo TEXT, issue INTEGER, model TEXT,"
                   " PRIMARY KEY(repo,issue,model))")
        for model in models:
            db.execute("INSERT OR IGNORE INTO review_coder_models VALUES (?,?,?)", (repo, issue, model))
    if state is not None:
        if repo:
            state["repo"] = repo
        if observed and observed[-1]:
            state["model"] = observed[-1]


def coder_models_for_review(db, ticket):
    return recorded_coder_models(db, f"{OWNER}/{ticket['repo']}" if ticket.get("repo") else None, ticket["number"])


def reviewer_spec(ticket, sha, same_model):
    return (f"/goal Review {sha} and return its verdict.\nRole: follow ~/.agents/roles/reviewer.md.\n"
            f"Issue {OWNER}/hr-relay#{ticket['number']}. Branch {ticket['branch']}, base {ticket['base']}.\n"
            f"Review the issue's checks at {sha}."
            + (" The multi-step UI route explicitly assigns both roles to Sonnet with the Opus advisor."
               if same_model else ""))


REVIEW_REQUEST = re.compile(r"Review request: ([0-9a-f]{40})")
REVIEW_VERDICT = re.compile(r"REVIEW VERDICT: (PUSH|FIX) ([0-9a-f]{40})")


def pilot_reviewer_spec(repo, ticket, sha, coder):
    return (f"/goal Review {sha} and return its verdict.\n"
            f"Load the reviewer skill. Review {repo}#{ticket['number']} at SHA {sha} against base {ticket['base']}.\n"
            f"The requesting coder Dispatch is {coder}. Report your verdict to the Run as worker_done.")


def relay_review_request(db, actor, rows, tasks, messages, title, sha):
    for request, coder, relay_attempted in rows:
        task_ids = tasks.get(title + str(request), ())
        if relay_attempted or not task_ids:
            continue
        for message in messages:
            if message["type"] != "worker_done":
                continue
            payload = mail_payload(message)
            if payload.get("taskId") not in task_ids or payload.get("outcome") != "succeeded":
                continue
            body = message["body"]
            verdict = REVIEW_VERDICT.fullmatch(body.partition("\n")[0])
            if not verdict or verdict[2] != sha:
                continue
            # A lost send receipt may already have woken the coder or opened a follow-up.
            with db:
                db.execute("UPDATE review_requests SET relay_attempted=1 WHERE request=?", (request,))
            runtime("orchestration", "send", *actor, "--to", "dispatch:" + coder, "--subject", verdict[0], "--body", body)
            break


def worker_review_request(db, run, actor, ticket, tasks, messages, inventory, coder_override):
    number = ticket["number"]
    # The Project snapshot supplies HR Relay issues even when the checkout is dot-agents.
    repo = f"{OWNER}/hr-relay"
    pages = json.loads(command("gh", "api", "--paginate", "--slurp",
                               f"repos/{repo}/issues/{number}/comments?per_page=100"))
    request, latest_verdict = None, 0
    for comment in (entry for page in pages for entry in page):
        if comment["author_association"] not in ("OWNER", "MEMBER", "COLLABORATOR"):
            continue
        header = comment["body"].partition("\n")[0].rstrip("\r")
        if match := REVIEW_REQUEST.fullmatch(comment["body"].strip()):
            if request is None or comment["id"] > request[0]:
                request = comment["id"], match[1]
        elif REVIEW_VERDICT.fullmatch(header):
            latest_verdict = max(latest_verdict, comment["id"])
    if not request:
        return

    request_id, sha = request
    title = f"#{number} reviewer {sha} "
    task_ids = {}
    for task in tasks:
        name = task.get("task_title") or task.get("title") or ""
        task_ids.setdefault(name, set()).add(task["id"])
    db.execute("CREATE TABLE IF NOT EXISTS review_requests (run TEXT, issue INTEGER, sha TEXT, "
               "request INTEGER PRIMARY KEY, coder TEXT, relay_attempted INTEGER DEFAULT 0)")
    rows = db.execute("SELECT request,coder,relay_attempted FROM review_requests WHERE run=? AND issue=? AND sha=?",
                      (run, number, sha)).fetchall()
    relay_review_request(db, actor, rows, task_ids, messages, title, sha)
    if request_id <= latest_verdict:
        return
    if any(title + str(saved) not in task_ids for saved, _, _ in rows):
        raise UncertainReview(f"#{number}: reviewer start unconfirmed for {sha}")
    if any(saved == request_id for saved, _, _ in rows):
        return

    reviewer_tasks = {task_id for name, ids in task_ids.items() if name.startswith(title) for task_id in ids}
    # Also recognize the helper title from the previous worker skill during cutover.
    for task in tasks:
        if ((task.get("task_title") or "").startswith(f"review {repo}#{number} ")
                and sha in (task.get("spec") or "")):
            reviewer_tasks.add(task["id"])
    if reviewer_tasks and any(w["taskId"] in reviewer_tasks and w["dispatchStatus"] == "dispatched"
                              for w in pass_workers(run, inventory)):
        return
    if not green_report(ticket, sha):
        fleet_seat.comment_once(command, repo, number, f"Task CI is not green for {sha}.",
                                f"review-request-{request_id}")
        return

    route = review_route(ticket["body"])
    if not route:
        return
    coders = task_ids.get(f"#{number} coder", ())
    worker = next((w for w in pass_workers(run, inventory)
                   if w.get("runId") == run and w["dispatchStatus"] == "dispatched"
                   and ((w.get("projection") or {}).get("liveness") or {}).get("verdict") != "exited"
                   and (w["dispatchId"] == coder_override if coder_override else w["taskId"] in coders)), None)
    if not worker:
        return
    coder, host = worker["dispatchId"], worker_host(worker)
    show = inspect_worker(coder)
    if (show["dispatch"]["id"], show["dispatch"]["runId"], show["dispatch"]["taskId"]) != (
            coder, run, worker["taskId"]):
        raise OrcaError("coder Dispatch identity changed")
    worker_receipt = show["worker"]
    tree_id = worker_receipt["worktreeId"]
    tree_args = ("worktree", "show", "--worktree", "id:" + tree_id)
    if host == "local":
        tree = runtime(*tree_args)["worktree"]
        remote = command("git", "-C", tree["path"], "remote", "get-url", "origin").strip()
    else:
        tree = fleet_seat.account_usage.host_orca(host, *tree_args)["worktree"]
        remote = fleet_seat.account_usage.remote_output(
            host, Path(tree["path"]), ("git", "remote", "get-url", "origin")).strip()
    checkout = f"{OWNER}/{ticket['repo']}"
    if (tree["id"] != tree_id or tree["branch"].removeprefix("refs/heads/") != ticket["branch"]
            or not re.fullmatch(r"(?:https://github\.com/|git@github\.com:)" + re.escape(checkout) + r"(?:\.git)?", remote)):
        raise OrcaError("coder worktree does not match the issue repository and branch")
    model = worker_receipt["startOptions"]["launch"]["effective"]["model"]
    if not model:
        raise OrcaError("coder model is unavailable")
    # A coder's model counts once it asks for review on a green SHA, not at its start (#89).
    with db:
        remember_coder_models(db, checkout, number, None, model)
    models = recorded_coder_models(db, checkout, number)

    def reserve_request(row, selected, reason):
        path = Path(tree["path"])
        if host == "local":
            worker_settings(path, selected)
        elif selected[0] == "codex" or selected[3]:
            remote_tree_settings(host, path, tree, selected)
        # A missing response can still leave a reviewer Task in the Run.
        with db:
            db.execute("INSERT INTO review_requests (run,issue,sha,request,coder) VALUES (?,?,?,?,?)",
                       (run, number, sha, request_id, coder))
        inventory.invalidate()

    try:
        receipt = fleet_seat.start(fleet_seat.account_usage.load_config(), "reviewer", number, host, route,
                                   runtime=runtime, before_start=reserve_request, coder_models=models,
                                   tier=section(ticket["body"], "Tier"),
                                   worker_args=(*actor, "--worktree", "id:" + tree_id,
                                                "--task-title", title + str(request_id),
                                                "--spec", pilot_reviewer_spec(repo, ticket, sha, coder)))
    except StartNotApplied:
        with db:
            db.execute("DELETE FROM review_requests WHERE request=?", (request_id,))
        raise
    except fleet_seat.NoSeat as e:
        seat_wait(ticket, "reviewer", e.reasons, lambda: (actor, run), time.time())
        return
    if error := receipt.get("restore_error"):
        log("seat restore pending", {"issue": number, "host": host, "reason": error})
    fleet_seat.clear_wait(checkout, number, "reviewer")


def assign_coder(state, dispatch, terminal):
    state.update(coder=dispatch, expected=dispatch, coder_terminal=terminal)


def assign_reviewer(state, dispatch, terminal, hold):
    if hold.get("account"):
        record_hold(dict(hold, terminal=terminal))
    state.pop("hold", None)
    state["expected"] = dispatch
    route = hold["route"]
    state["reviewer"] = {"dispatch": dispatch, "terminal": terminal, "holds": hold["holds"], "route": route}
    if hold.get("fallback"):
        state["reviewer"]["fallback"] = hold["fallback"]
    advisor = "+advisor" if route[3] else ""
    model = fleet_seat.route_text(route) if hold.get("fallback") else f"{route[1]} {route[2]}{advisor}"
    state["card_agent"] = f"{state['agent']} · reviewer {model} @{hold['label']}"


def review_dispatch(run, task, state, inventory=None):
    host = state.get("host", "local")
    if host != "local":
        return remote_start_dispatch(run, task, host, inventory)
    return (runtime("orchestration", "dispatch-show", "--task", task, "--full").get("dispatch") or {}).get("id")


def adopt_reviewer(db, run, ticket, state, mailbox, inventory=None):
    number = ticket["number"]
    error = UncertainReview(f"inspect uncertain Orca action for message {state['pending']} before continuing")
    report = next((m for m in mailbox.successes.get(state["coder"], ()) if m["id"] == state["pending"]), None)
    if not report or not state.get("sha") or state["stage"] not in ("Coding", "Fixing") or not report.get("created_at"):
        raise error
    # Older reservations stored only the message ID. Match the original task spec and creation time.
    title = state.get("review_title", f"#{number} reviewer")
    tasks = runtime("orchestration", "task-list", "--run", run, "--full")["tasks"]
    # The reservation's hold names the route that was started, which may be the Opus fallback.
    route = tuple(state["hold"]["route"]) if state.get("hold") else review_route(ticket["body"])
    if not route:
        raise error
    pairing = (state.get("hold") or {}).get("advisor_pairing", route[1] == state.get("model"))
    spec = reviewer_spec(ticket, state["sha"], pairing)
    matches = [t for t in tasks if t["run_id"] == run and t["task_title"] == title
               and t["spec"] == spec
               and t["created_at"].replace(" ", "T")[:19] >= report["created_at"][:19]]
    if not matches:
        # A newer report can supersede the reservation once the Run shows no matching reviewer Task.
        handled = {i for (i,) in db.execute("SELECT id FROM review_mail WHERE run=?", (run,))}
        coder = state["coder"]
        if latest_coder_report(state, number, mailbox, handled, after=report["sequence"]) and state["coder"] != coder:
            for key in ("pending", "review_title", "hold", "followup"):
                state.pop(key, None)
            save_review(db, run, number, state)
            return
    if len(matches) != 1:
        raise error
    task = matches[0]["id"]
    dispatch = review_dispatch(run, task, state, inventory)
    if not dispatch:
        raise error
    show = runtime("orchestration", "worker-show", "--dispatch", dispatch, "--full")
    attempt = show["dispatch"]
    host = state.get("host", "local")
    execution = show
    if host != "local":
        import account_usage
        tree = account_usage.host_orca(host, "worktree", "show", "--worktree", "path:" + state["path"])["worktree"]
        if (show.get("worker") or {}).get("stage") == "server_record":
            execution = execution_worker_show(host, tree["path"], dispatch)
    else:
        tree = runtime("worktree", "show", "--worktree", "id:" + show["worker"]["worktreeId"])["worktree"]
    worker = execution["worker"]
    effective = worker["startOptions"]["launch"]["effective"]
    executed = execution["dispatch"]
    terminal = executed.get("assigneeHandle")
    if (not terminal or attempt["id"] != dispatch or attempt["runId"] != run or attempt["taskId"] != task
            or attempt.get("retryOfDispatchId") or attempt.get("followUpOf")
            or (executed["id"], executed["taskId"]) != (dispatch, task)
            or executed.get("retryOfDispatchId") or executed.get("followUpOf")
            or attempt.get("assigneeHandle") not in (None, terminal)
            or tree["id"] != worker["worktreeId"] or tree["path"] != state["path"]
            or fleet_seat.effective_route(effective) != route[:3]):
        raise error
    hold = state.get("hold")
    if not hold:
        with fleet_seat.edit_holds(fleet_seat.HOLDS) as holds:
            entry = holds.get(terminal)
        if (entry and entry.get("host", "local") == host
                and all(entry.get(k) == v for k, v in zip(("agent", "model", "effort"), route))):
            label = entry["label"]
        elif (not entry and ticket["stage"] == "Reviewing" and
              " · reviewer " in (ticket["agent"] or "") and "@" in ticket["agent"].split(" · reviewer ")[-1]):
            # An already-released reviewer can have its manually recorded hold pruned.
            label = ticket["agent"].rsplit("@", 1)[1]
        else:
            raise error
        hold = {"route": route, "label": label, "holds": str(fleet_seat.HOLDS)}
    assign_reviewer(state, dispatch, terminal, hold)
    state.pop("pending")
    state.pop("review_title", None)
    state.update(stage="Reviewing", publish=True)
    save_review(db, run, number, state)


GREEN_INSTRUCTIONS = "Report the pushed branch head as a full SHA after its task CI is green."


def coder_spec(ticket, stage, instructions):
    goal = "Land the approved change through its PR." if stage == "Merging" else "Return a green task SHA."
    return (f"/goal {goal}\nRole: follow ~/.agents/roles/coder.md.\n"
            f"Issue {OWNER}/hr-relay#{ticket['number']}. Branch {ticket['branch']}, base {ticket['base']}.\n{instructions}")


def followup_attempt(run, state, dispatch):
    attempt = runtime("orchestration", "worker-show", "--dispatch", dispatch, "--full")["dispatch"]
    if (attempt["id"], attempt["runId"]) != (dispatch, run):
        raise OrcaError(f"unverified follow-up Dispatch {dispatch} in Run {run}")
    host = state.get("host", "local")
    if host != "local" and not attempt.get("assigneeHandle"):
        execution = execution_worker_show(host, state["path"], dispatch)["dispatch"]
        if (execution["id"], execution["taskId"]) != (dispatch, attempt["taskId"]):
            raise OrcaError(f"unverified follow-up Dispatch {dispatch} on {host}")
        attempt = dict(attempt, assigneeHandle=execution.get("assigneeHandle"))
    return attempt


def finish_followup(run, state, stage, attempt, previous):
    import seat as pick
    dispatch = attempt["id"]
    terminal = attempt.get("assigneeHandle")
    if not terminal:
        raise OrcaError(f"no terminal assigned to follow-up Dispatch {dispatch}")
    if attempt.get("followUpOf") not in (None, previous):
        raise OrcaError(f"follow-up Dispatch {dispatch} changed predecessor")
    if previous == state["coder"]:
        source = state.get("coder_terminal")
        saved_hold = (state.get("followup") or {}).get("hold")
    else:
        source = followup_attempt(run, state, previous).get("assigneeHandle")
        saved_hold = None
    if source or saved_hold:
        with pick.edit_holds(Path(state.get("holds") or pick.HOLDS)) as holds:
            hold = holds.get(source) or saved_hold
            if hold and hold.get("account") and hold.get("host", "local") == state.get("host", "local"):
                holds.setdefault(terminal, hold)
    assign_coder(state, dispatch, terminal)
    state["card_agent"] = state["agent"]
    if stage == "Fixing" and state.get("reviewer"):
        state["release"] = state.pop("reviewer")
    state.pop("followup", None)


def recover_followup(run, ticket, state, mailbox, message_id):
    report = next((m for m in mailbox.successes.get(state["expected"], ()) if m["id"] == message_id), None)
    if not report or not report.get("created_at"):
        return False
    followup = state.get("followup")
    if not followup:
        # The old reservation for a stale PUSH did not save its outbound spec.
        if (state["stage"] != "Reviewing" or not state.get("sha")
                or f"REVIEW VERDICT: PUSH {state['sha']}" not in (report["subject"], *report["body"].splitlines()[:1])):
            return False
        followup = {"stage": "Fixing", "spec": coder_spec(ticket, "Fixing", GREEN_INSTRUCTIONS)}
    stage = followup["stage"]
    tasks = runtime("orchestration", "task-list", "--run", run, "--full")["tasks"]
    matches = [t for t in tasks if t["run_id"] == run and t["task_title"] == f"#{ticket['number']}: {stage}"
               and t["spec"] == followup["spec"]
               and t["created_at"].replace(" ", "T")[:19] >= report["created_at"][:19]]
    if len(matches) != 1:
        return False
    task = matches[0]["id"]
    dispatch = review_dispatch(run, task, state)
    if not dispatch:
        return False
    attempt = followup_attempt(run, state, dispatch)
    previous = attempt.get("retryOfDispatchId") or attempt.get("followUpOf")
    if attempt["taskId"] != task or not in_coder_chain(previous, state["coder"], run):
        return False
    finish_followup(run, state, stage, attempt, previous)
    state.update(stage=stage, publish=True)
    return True


def publish_review(db, run, ticket, state):
    if state.get("release"):
        reviewer = state["release"]
        result = runtime("orchestration", "worker-release", "--dispatch", reviewer["dispatch"])
        if result.get("state") not in RELEASED:
            raise OrcaError("previous reviewer release unconfirmed")
        with fleet_seat.edit_holds(Path(reviewer["holds"])) as holds:
            holds.pop(reviewer["terminal"], None)
        state.pop("release")
        save_review(db, run, ticket["number"], state)
    if state.get("hold"):
        record_hold(state["hold"])
    review_card(ticket, state["stage"], state.get("card_agent", state["agent"]))
    if state["stage"] == "Reviewing":
        repo = f"{OWNER}/{ticket['repo']}"
        reviewer = state.get("reviewer") or {}
        if note := reviewer.get("fallback"):
            fleet_seat.comment_once(command, repo, ticket["number"], note, reviewer["dispatch"])
        fleet_seat.clear_wait(repo, ticket["number"], "reviewer")
    state.pop("hold", None)
    state.pop("publish")
    save_review(db, run, ticket["number"], state)
    log("review", {"issue": ticket["number"], "stage": state["stage"], "dispatch": state["expected"]})


def resume_pending(db, run, number, dispatches):
    """A watch restart of this ticket whose resume note or card restore has no receipt yet."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='watch'").fetchone():
        return False
    for (raw,) in db.execute("SELECT state FROM watch WHERE run=?", (run,)):
        row = json.loads(raw)
        if (row.get("note") or {}).get("to") in dispatches or (row.get("card") or {}).get("number") == number:
            return True
    return False


def review_coordinator(db, run, number, state):
    """Give the coordinator its Codex account back once the reviewer start is settled, before any card write."""
    if state.get("coordinator") and not state.get("pending"):
        restore_coordinator(state["coordinator"])
        state.pop("coordinator")
        save_review(db, run, number, state)


def review_step(db, run, actor, ticket, initial, messages, *, inventory=None):
    import account_usage
    number = ticket["number"]
    state = review_state(db, run, number) or initial.copy()
    state["repo"] = f"{OWNER}/{ticket['repo']}"
    host = state.get("host", "local")
    mailbox = messages if isinstance(messages, ReviewMailbox) else ReviewMailbox(db, run, messages, inventory=inventory)
    db.execute("CREATE TABLE IF NOT EXISTS review_mail (run TEXT, id TEXT, PRIMARY KEY(run,id))")
    reservation = state.get("pending") or state.get("released")
    if reservation:
        if recover_followup(run, ticket, state, mailbox, reservation):
            state.pop("pending", None)
            state.pop("released", None)
            save_review(db, run, number, state)
        elif state.get("pending"):
            adopt_reviewer(db, run, ticket, state, mailbox, inventory)
        else:
            state.pop("released")
            state.pop("followup", None)
            state.pop("review_title", None)
            state.pop("hold", None)
            save_review(db, run, number, state)
    review_coordinator(db, run, number, state)
    if state.get("publish"):
        publish_review(db, run, ticket, state)
    if state["stage"] in ("Merging", "Needs you"):
        return
    if resume_pending(db, run, number, {state["coder"], state["expected"]}):
        return
    reports = (sorted(mailbox.successes.get(state["expected"], []) + failed_reviews(db, run, state, mailbox),
                      key=lambda m: m["sequence"]) if state["stage"] == "Reviewing"
               else latest_coder_report(state, number, mailbox,
                                        {i for (i,) in db.execute("SELECT id FROM review_mail WHERE run=?", (run,))}))
    for message in reports:
        if not db.execute("SELECT 1 FROM review_mail WHERE run=? AND id=?", (run, message["id"])).fetchone():
            break
    else:
        return

    if state["stage"] != "Reviewing":
        state["agent"] = held_label(state["agent"], message.get("from_handle") or state.get("coder_terminal"))
    body = message["body"]
    stage = "Fixing"
    instructions = GREEN_INSTRUCTIONS
    route = None
    if state["stage"] == "Reviewing":
        header = body.splitlines()[0] if body else ""
        verdict = re.fullmatch(r"REVIEW VERDICT: (PUSH|FIX) ([a-f0-9]{40})", header)
        if not verdict and (not header.startswith("REVIEW VERDICT:") or header.startswith(message["subject"])):
            verdict = re.fullmatch(r"REVIEW VERDICT: (PUSH|FIX) ([a-f0-9]{40})", message["subject"])
        failed = mail_payload(message).get("outcome") == "failed"
        if failed or not verdict or verdict[2] != state["sha"]:
            why = "reviewer failed" if failed else "invalid verdict"
            state.update(stage="Needs you", publish=True, card_agent=f"coordinator · {why} {message['id']}")
            with db:
                db.execute("INSERT INTO review_mail VALUES (?,?)", (run, message["id"]))
                save_review(db, run, number, state)
            publish_review(db, run, ticket, state)
            return
        if verdict[1] == "FIX":
            state["history"] = [*state["history"], body]
            instructions = body
            if len(state["history"]) == 3:
                stage = "Needs you"
                instructions = "\n\n".join(f"Round {i}\n{v}" for i, v in enumerate(state["history"], 1))
        elif green_report(ticket, state["sha"]):
            stage = "Merging"
        else:
            instructions = (f"The reviewer's PUSH of {state['sha']} was voided: the branch head moved "
                            f"or its task CI is not green.\n{GREEN_INSTRUCTIONS}")
    else:
        sha = green_report(ticket, message["subject"] + "\n" + body)
        if sha:
            state["sha"] = sha
            route = review_route(ticket["body"])
            if route:
                owed = host == "local" and set(owed_restores(db)) - {f"reviews:{run}:{number}"}
                if owed and route[0] == "codex":
                    log("review", {"issue": number, "waiting": f"coordinator restore still owed by {sorted(owed)}"})
                    return
                with db:
                    remember_coder_models(db, f"{OWNER}/{ticket['repo']}", number, state, state.get("model"))
                coder_models = coder_models_for_review(db, ticket)
                candidates, allow_named = review_seat(ticket, route, coder_models, owed)
                stage = "Reviewing"
            else:
                stage = "Merging"

    dot = ticket["repo"] == "dot-agents"
    if stage == "Merging":
        closes = f"Closes {OWNER}/hr-relay#{number}" if dot else f"Closes #{number}"
        trunk = "main" if dot else "development"
        instructions = (f"Starting at approved {state['sha']}, merge origin/{trunk}, "
                        f"push {ticket['branch']}, open or update the PR into {trunk}, "
                        f"end the body with {closes}, mark the PR ready, and enable auto-merge through required checks.")
    if route:
        state["review_title"] = f"#{number} reviewer {message['id']}"
    else:
        spec = coder_spec(ticket, stage, instructions)
        if stage != "Needs you":
            hold = (fleet_seat.account_usage.load_json(state.get("holds") or fleet_seat.HOLDS) or {}).get(state.get("coder_terminal"))
            state["followup"] = {"stage": stage, "spec": spec, "hold": hold}
    def reserve_report():
        # A lost response may already have launched a worker.
        state["pending"] = message["id"]
        with db:
            db.execute("INSERT INTO review_mail VALUES (?,?)", (run, message["id"]))
            save_review(db, run, number, state)

    if not route:
        reserve_report()
    state["card_agent"] = state["agent"]
    if route:
        def prepare(row, selected, reason):
            path = Path(state["path"])
            if host == "local":
                worker_settings(path, selected)
            elif selected[0] == "codex" or selected[3]:
                remote_tree_settings(host, path, {"path": state["path"]}, selected)
            state["hold"] = {"account": row["id"], "label": row["label"], "route": selected,
                             "fallback": fleet_seat.fallback_note(route, selected, reason),
                             "advisor_pairing": allow_named and selected == route,
                             "time": int(time.time()), "holds": str(fleet_seat.HOLDS), "host": host}
            reserve_report()
            if inventory is not None:
                inventory.invalidate()

        def review_args(selected):
            return (*actor, "--worktree", "path:" + state["path"], "--task-title", state["review_title"],
                    "--spec", reviewer_spec(ticket, state["sha"], allow_named and selected == route))

        try:
            result = fleet_seat.start(account_usage.load_config(), "reviewer", number, host, route,
                                      runtime=runtime, before_start=prepare, worker_args=review_args,
                                      candidates=candidates, coder_models=coder_models, allow_named=allow_named)
        except fleet_seat.NoSeat as e:
            seat_wait(ticket, "reviewer", e.reasons, lambda: (actor, run), time.time())
            return
        except StartNotApplied as e:
            # No reviewer exists: drop the reservation so the report is read again.
            for key in ("pending", "review_title", "hold"):
                state.pop(key, None)
            with db:
                db.execute("DELETE FROM review_mail WHERE run=? AND id=?", (run, message["id"]))
                db.execute("INSERT OR REPLACE INTO reviews VALUES (?,?,?)", (run, number, json.dumps(state)))
            raise OrcaError(f"#{number}: Orca confirmed no reviewer start effects: {e}") from e
        assign_reviewer(state, result["dispatch"], result["terminal"], state["hold"])
        if error := result.get("restore_error"):
            log("seat restore pending", {"issue": number, "host": host, "reason": error})
        state.pop("review_title")
    elif stage == "Needs you":
        # From the Run's own pane Orca accepts only status mail to run:<id> (sender_not_assignee otherwise).
        runtime("orchestration", "send", *actor, "--to", "run:" + run, "--type", "status",
                "--subject", f"#{number}: third FIX", "--body", instructions)
        state["card_agent"] = "coordinator"
    else:
        # The Run home relays Dispatch-addressed mail to the coder's execution server.
        if inventory is not None:
            inventory.invalidate()
        result = runtime("orchestration", "send", *actor, "--to", "dispatch:" + state["coder"],
                         "--subject", f"#{number}: {stage}", "--body", spec)
        dispatch = followup_dispatch(result, state["coder"], run)
        finish_followup(run, state, stage, followup_attempt(run, state, dispatch), result["followUpOf"])
        resend_brief(actor, result, dispatch, f"#{number}: {stage}", spec)
    if stage == "Needs you" and state.get("reviewer"):
        state["release"] = state.pop("reviewer")
    state.pop("pending")
    state.update(stage=stage, publish=True)
    save_review(db, run, number, state)
    review_coordinator(db, run, number, state)
    publish_review(db, run, ticket, state)


def review_tick(args, db):
    review_pass(args, db, worker_driven=True)


def review_pass(args, db, *, worker_driven):
    actor, run = supervisor(args)
    inventory = getattr(args, "workers", None) or WorkerInventory(run)
    inbox = runtime("orchestration", "inbox", "--terminal", "run:" + run, "--limit", "10000", "--full")
    messages = inbox["messages"]
    if len(messages) >= 10000 or inbox.get("truncated"):
        raise OrcaError("incomplete Run mailbox")
    selected = [t for t in tickets() if (not args.issue or args.issue == t["number"])
                and not t.get("research") and not research_brief(t.get("body", ""))
                and (not worker_driven or args.issue or t.get("stage") == "Reviewing")]
    if worker_driven and not selected:
        return
    tasks = runtime("orchestration", "task-list", "--run", run, *(("--full",) if worker_driven else ()))["tasks"]
    mailbox = None
    failures = []
    for ticket in selected:
        number = ticket["number"]
        try:
            if worker_driven:
                worker_review_request(db, run, actor, ticket, tasks, messages, inventory, args.coder)
                continue
            if mailbox is None:
                mailbox = ReviewMailbox(db, run, messages, tasks, inventory)
            if args.coder:
                owner = runtime("orchestration", "worker-show", "--dispatch", args.coder, "--full")["dispatch"]["runId"]
                if owner != run:
                    raise OrcaError(f"coder Dispatch {args.coder} belongs to Run {owner}, not the bound Run {run}")
            state = review_state(db, run, number)
            if not state:
                ids = [t["id"] for t in tasks if (t.get("task_title") or t.get("title")) == f"#{number} coder"]
                if not ids and not args.coder:
                    if args.issue:
                        raise OrcaError("supply --coder with the initial coder Dispatch")
                    continue
                if not ticket["item"] or (not args.issue and ticket["stage"] not in ("Coding", "CI running")):
                    continue
                followed = task_id = None
                if args.coder:
                    dispatch = args.coder
                else:
                    # A Task whose start never produced a Dispatch has no attempt to review.
                    attempts = {i: d["id"] for i in ids
                                if (d := runtime("orchestration", "dispatch-show", "--task", i, "--full")["dispatch"])}
                    if not attempts:
                        continue
                    # Restarts can leave several coder Tasks: the newest succeeded report names the current one.
                    task_id = max(attempts, key=lambda i: max((m["sequence"] for m in mailbox.successes.get(attempts[i], ())),
                                                              default=-1))
                    dispatch = attempts[task_id]
                    if db.execute("SELECT 1 FROM sqlite_master WHERE name='followups'").fetchone():
                        row = db.execute("SELECT dispatch FROM followups WHERE run=? AND issue=?", (run, number)).fetchone()
                        # Watch sent a resume note to the settled coder: its follow-up Dispatch is the current coder.
                        if row:
                            task_id, first = follow_root(row[0], attempts, run)
                            # Its Task may have retried since: read the current attempt, validated below.
                            task = runtime("orchestration", "worker-show", "--dispatch", row[0], "--full")["dispatch"]["taskId"]
                            current = (runtime("orchestration", "dispatch-show", "--task", task, "--full")["dispatch"]
                                       or {}).get("id")
                            followed, dispatch = row[0], current
                if not mailbox.successes.get(dispatch):
                    if args.coder:
                        log("review", {"issue": number, "waiting": f"no succeeded report from {dispatch}"})
                    continue
                show = runtime("orchestration", "worker-show", "--dispatch", dispatch, "--full")
                worker = show["worker"]
                if (show["dispatch"]["id"] != dispatch or show["dispatch"]["runId"] != run or
                        (not args.coder and show["dispatch"]["taskId"] != task_id
                         and not (followed and in_coder_chain(dispatch, first, run)))):
                    raise OrcaError("coder Dispatch identity changed")
                tree = runtime("worktree", "show", "--worktree", "id:" + worker["worktreeId"])["worktree"]
                remote = command("git", "-C", tree["path"], "remote", "get-url", "origin").strip()
                if (tree["id"] != worker["worktreeId"] or tree["branch"].removeprefix("refs/heads/") != ticket["branch"]
                        or not re.fullmatch(r"(?:https://github\.com/|git@github\.com:)" + OWNER + "/"
                                            + ticket["repo"] + r"(?:\.git)?", remote)):
                    raise OrcaError("coder worktree does not match the issue repository and branch")
                model = worker["startOptions"]["launch"]["effective"]["model"]
                agent = held_label((ticket["agent"] or "").split(" · ")[0] or f"coder {model}",
                                   show["dispatch"].get("assigneeHandle"))
                state = {"coder": dispatch, "expected": dispatch, "coder_terminal": show["dispatch"].get("assigneeHandle"),
                         "path": tree["path"], "host": "local", "model": model,
                         "agent": agent, "history": [], "stage": "Coding"}
                state["repo"] = f"{OWNER}/{ticket['repo']}"
            elif "host" not in state and state["stage"] not in ("Merging", "Needs you"):
                worker = next((w for w in pass_workers(run, inventory)
                               if w.get("runId", run) == run and w["dispatchId"] == state["coder"]), None)
                if worker is None:
                    raise OrcaError(f"cannot locate coder Dispatch {state['coder']} in the Run's worker inventory")
                state["host"] = worker_host(worker)
                save_review(db, run, number, state)
            review_step(db, run, actor, ticket, state, mailbox, inventory=inventory)
        except UncertainReview as e:
            log("Needs you", {"issue": number, "reason": str(e)})
        except RouteError as e:
            # The ticket's own text is wrong: tell the Run once and keep the phase green for the others.
            db.execute("CREATE TABLE IF NOT EXISTS review_notice (run TEXT, issue INTEGER, reason TEXT,"
                       " PRIMARY KEY(run,issue,reason))")
            if not db.execute("SELECT 1 FROM review_notice WHERE run=? AND issue=? AND reason=?",
                              (run, number, str(e))).fetchone():
                try:
                    runtime("orchestration", "send", *actor, "--to", "run:" + run, "--type", "status",
                            "--subject", f"#{number}: reviewer route", "--body", str(e))
                    with db:
                        db.execute("INSERT INTO review_notice VALUES (?,?,?)", (run, number, str(e)))
                    log("Needs you", {"issue": number, "reason": str(e)})
                except (OrcaError, OSError, ValueError, subprocess.TimeoutExpired) as sent:
                    failures.append(f"#{number}: {e}; notice not sent: {sent}")
        except (OrcaError, OSError, KeyError, ValueError, subprocess.TimeoutExpired) as e:
            failures.append(f"#{number}: {e}")
    if failures:
        raise OrcaError("\n".join(failures))


def review(args):
    import fcntl
    state = Path.home() / ".local/state/dev-auto"
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (state / "fill.lock").open("a+") as lock:
        if args.release is not None:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise OrcaError("another tick is active; retry release after it finishes") from None
            _, run = supervisor(args)
            with sqlite3.connect(state / "starts.sqlite") as db:
                row = review_state(db, run, args.release)
                if row and row.get("pending"):
                    # Keep the handled message ID. The next tick may adopt a proven send, never replay it.
                    row["released"] = row.pop("pending")
                    save_review(db, run, args.release, row)
                    log("released", {"issue": args.release})
                else:
                    log("no pending reservation", {"issue": args.release})
            return
        fcntl.flock(lock, fcntl.LOCK_EX)
        with sqlite3.connect(state / "starts.sqlite") as db:
            review_tick(args, db)


REQUEST_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

CLOSE_QUERY = """
query($repo:String!,$number:Int!) {
  repository(owner:"julianthant",name:$repo) {
    issue(number:$number) {
        state
        projectItems(first:20) { totalCount nodes {
          id project { number owner { ... on User { login } ... on Organization { login } } }
          agent:fieldValueByName(name:"Agent") { ... on ProjectV2ItemFieldTextValue { text } }
          stage:fieldValueByName(name:"Agent state") { ... on ProjectV2ItemFieldSingleSelectValue { name } }
        }}
        closedByPullRequestsReferences(first:50) { totalCount nodes {
          merged headRefName headRefOid isCrossRepository repository { nameWithOwner }
        }}
    }
  }
}
"""


def close_cards(repo, issue):
    sources = {"hr-relay": snapshot()["closed"]}
    if repo == "dot-agents":
        def native_query(query, *args):
            return json.loads(command("gh", "api", "graphql", "-f", "query=" + query.replace(
                'name:"hr-relay"', 'name:"dot-agents"', 1), *args))["data"]
        sources[repo] = issue_nodes("CLOSED", limit=CLOSED_KEPT, query=native_query)
    for source, rows in sources.items():
        for ticket in tickets(rows=[row for row in rows if not issue or row["number"] == issue]):
            if (not ticket["research"] and (source == "dot-agents" or ticket["repo"] == repo)
                    and ticket["item"]):
                yield ticket, source, True


def verify_closed(repo, number, item):
    response = json.loads(command("gh", "api", "graphql", "-f", "query=" + CLOSE_QUERY,
                                  "-f", f"repo={repo}", "-F", f"number={number}"))
    issue = response["data"]["repository"]["issue"]
    if not issue or issue["state"] != "CLOSED" or not any(
            card["id"] == item for card in nodes(issue["projectItems"])):
        raise OrcaError("ticket closure or Project card changed")
    return nodes(issue["closedByPullRequestsReferences"])


def close_workers(run, inventory):
    workers = pass_workers(run, inventory) if inventory is not None else fleet_workers(run, include_remote=False)
    for worker in workers:
        if worker.get("server") or worker.get("host") not in (None, "local"):
            continue
        if worker["runId"] != run:
            raise OrcaError("worker-list returned a different Run")
        host = (worker.get("projection") or {}).get("host") or {}
        if not host.get("kind"):
            raise OrcaError("worker-list row has no projected host")
        if host["kind"] == "local":
            yield worker


def exited_close_worker(worker):
    resource = worker.get("resource") or {}
    owner = resource.get("ownerDispatchId")
    liveness = (worker.get("projection") or {}).get("liveness") or {}
    return (released_worker(worker) or liveness.get("verdict") == "exited"
            or (owner and owner != worker["dispatchId"])
            or (not worker.get("agentTerminalHandle") and worker["dispatchStatus"] in ("completed", "failed")))


def close_claim_sha(run, workers, issue_repo, number, pilot):
    tasks = runtime("orchestration", "task-list", "--run", run, "--full")["tasks"]
    ids = {worker["taskId"] for worker in workers}
    prefix = f"Claim: {OWNER}/{issue_repo} {fleet_seat.claim_ref(number)} "
    claims = {line.removeprefix(prefix) for task in tasks if task["id"] in ids
              for line in (task.get("spec") or "").splitlines() if line.startswith(prefix)}
    if len(claims) > 1 or (pilot and not claims):
        raise OrcaError("no unique claim in the ticket's worker briefs")
    sha = next(iter(claims), None)
    if sha is not None and not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise OrcaError("invalid claim SHA in the worker brief")
    return sha


def release_close_claim(repo, issue_repo, number, sha):
    if sha is None:
        return
    def git(*args):
        return command("git", "-C", str(repo), *args)
    remote = fleet_seat.claim_remote(git, issue_repo)
    ref = fleet_seat.claim_ref(number)

    def current():
        return git("ls-remote", remote, ref).split()

    listed = current()
    if listed and listed != [sha, ref]:
        raise OrcaError("ticket claim differs from the worker brief")
    if listed:
        try:
            fleet_seat.release_claim(git, number, sha, remote)
        except (OrcaError, subprocess.TimeoutExpired):
            if current():
                raise


def note_swept_close(repo, number):
    slug, number = f"{OWNER}/{repo}", str(number)
    marker = "Close finished by sweep"
    pages = json.loads(command("gh", "api", "--paginate", "--slurp", f"repos/{slug}/issues/{number}/comments"))
    if not any(comment["body"] == marker for page in pages for comment in page):
        command("gh", "issue", "comment", number, "-R", slug, "--body", marker)


def release_close_workers(workers, workspace, run, paths, *, proofs=None):
    import seat as pick
    releases, errors = [], []
    for worker in workers:
        dispatch = worker["dispatchId"]
        terminal = worker["agentTerminalHandle"]
        try:
            if terminal and released_worker(worker):
                # No release to send. The terminal inventory below still fences hold and worktree cleanup.
                releases.append((worker, terminal, {"state": "already_released"}))
                continue
            proof = (proofs or {}).get(dispatch)
            show = proof or inspect_worker(dispatch)
            attempt, receipt = show["dispatch"], show.get("worker") or {}
            if (attempt["id"] != dispatch or attempt["runId"] != run or attempt["taskId"] != worker["taskId"]
                    or attempt["status"] != worker["dispatchStatus"]):
                raise OrcaError("Dispatch identity changed")
            projected = ((show.get("projection") or {}).get("workspace") or {}).get("id")
            if (receipt.get("worktreeId") or projected) != workspace:
                raise OrcaError("Dispatch worktree changed")
            # Predecessors can lose their resource row when a follow-up reuses the pane.
            assignee = attempt.get("assigneeHandle")
            if terminal and terminal != assignee:
                raise OrcaError("Dispatch terminal changed")
            terminal = assignee
            if any(e.get("kind") == "terminal" and e.get("role") == "agent" for e in receipt.get("effects", ())):
                if start_identity(receipt) != (dispatch, terminal):
                    raise OrcaError("Dispatch terminal changed")
            if proof and attempt["status"] == "dispatched":
                stop = runtime("orchestration", "worker-stop", "--dispatch", dispatch, "--full")
                if stop.get("dispatchId") != dispatch:
                    raise OrcaError("Dispatch stop unconfirmed")
                releases.append((worker, terminal, {"state": "stopped"}))
                continue
            try:
                result = runtime("orchestration", "worker-release", "--dispatch", dispatch, "--full")
            except OrcaError as e:
                # The CLI exits 1 for release_unknown: a recorded handle that no longer resolves.
                if "release_unknown" not in str(e):
                    raise
                result = {"state": "release_unknown"}
            releases.append((worker, terminal, result))
        except (OrcaError, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as e:
            errors.append(f"{dispatch}: {e}")
    inventory = runtime("terminal", "list", "--limit", "10000")
    if inventory["truncated"]:
        raise OrcaError("incomplete terminal inventory after release")
    live = {t["handle"] for t in inventory["terminals"]}
    dropped = set()
    for worker, terminal, result in releases:
        state = result.get("state")
        settled = worker["dispatchStatus"] in ("completed", "failed")
        # A settled worker whose handle is gone is released once its worktree has no agent terminal (checked below).
        if terminal not in live and (state in (*RELEASED, "stopped") or (state == "release_unknown" and settled) or
                (state == "retained" and worker["dispatchStatus"] == "completed"
                 and (terminal or result.get("reason") == "ownership_transferred"))):
            if terminal:
                dropped.add(terminal)
        else:
            errors.append(f"{worker['dispatchId']}: release unconfirmed ({state}, {result.get('reason')})")
    for path in paths:
        if dropped and path.exists():
            with pick.edit_holds(path) as holds:
                for terminal in dropped:
                    holds.pop(terminal, None)
    if any(t.get("worktreeId") == workspace and t.get("agentIdentity") for t in inventory["terminals"]):
        errors.append("worktree still has a live agent terminal")
    if errors:
        raise OrcaError("; ".join(errors))


def remove_closed_tree(repo, workspace, tree, branch, sha):
    ref = "refs/heads/" + branch
    git_repo = ("git", "-C", str(repo))
    path = workspace.partition("::")[2]
    if not Path(path).is_absolute():
        raise OrcaError("invalid Orca worktree path")
    checkouts = [row.split("\0") for row in
                 command(*git_repo, "worktree", "list", "--porcelain", "-z").split("\0\0") if row]
    matching = [row for row in checkouts if "branch " + ref in row or row[0] == "worktree " + path]
    if tree:
        if (tree["isMainWorktree"] or path != tree["path"] or path == str(repo) or
                len(matching) != 1 or matching[0][:3] != ["worktree " + path, "HEAD " + sha, "branch " + ref]
                or matching[0] == checkouts[0]):
            raise OrcaError("worktree does not match the merged PR head")
        if command("git", "-C", path, "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none"):
            raise OrcaError("worktree contains local changes or untracked files")
    elif matching or Path(path).exists():
        raise OrcaError("worktree still exists outside the verified Orca inventory")

    local_tips = command(*git_repo, "for-each-ref", "--format=%(objectname) %(refname)", ref).splitlines()
    local = [line for line in local_tips if line.endswith(" " + ref)]
    if local and local != [sha + " " + ref]:
        raise OrcaError("local task branch differs from the merged PR head")
    remote = command(*git_repo, "ls-remote", "--heads", "origin", ref).split()
    if remote and remote != [sha, ref]:
        raise OrcaError("remote task branch differs from the merged PR head")
    if tree:
        receipt = runtime("worktree", "rm", "--worktree", "id:" + workspace)
        if receipt.get("removed") is not True or Path(path).exists() or (
                f"worktree {path}\0" in command(*git_repo, "worktree", "list", "--porcelain", "-z")):
            raise OrcaError("worktree removal not confirmed")
    if remote:
        try:
            command(*git_repo, "push", f"--force-with-lease={ref}:{sha}", "origin", ":" + ref)
        except OrcaError:
            if command(*git_repo, "ls-remote", "--heads", "origin", ref).strip():
                raise
    if local:
        if "branch " + ref + "\0" in command(*git_repo, "worktree", "list", "--porcelain", "-z"):
            raise OrcaError("task branch was checked out during cleanup")
        command(*git_repo, "update-ref", "-d", ref, sha)


def close_tick(args, db):
    import seat as pick
    repo = args.repo_path.resolve()
    remote = command("git", "-C", str(repo), "remote", "get-url", "origin").strip()
    match = re.fullmatch(r"(?:https://github\.com/|git@github\.com:)julianthant/(hr-relay|dot-agents)(?:\.git)?", remote)
    if not match:
        raise OrcaError("target checkout must belong to julianthant/hr-relay or julianthant/dot-agents")
    repo_name = match[1]
    candidates = list(close_cards(repo_name, args.issue))
    if not candidates:
        log("close", "no closed tickets with Agent fields")
        return
    actor, run = supervisor(args)
    roster = {}
    inventory = None if any(pilot for _, _, pilot in candidates) else getattr(args, "workers", None)
    for worker in close_workers(run, inventory):
        workspace = (worker.get("projection") or {}).get("workspace")
        if workspace:
            roster.setdefault(workspace["id"], []).append(worker)
    trees = runtime("worktree", "list", "--repo", "path:" + str(repo), "--limit", "10000")
    if trees["truncated"]:
        raise OrcaError("incomplete Orca worktree inventory")
    project, (_, (stage, _), (agent, _)), (_, needs_you) = project_fields()
    # Retry the same workspace if a partial close already removed the checkout.
    db.execute("CREATE TABLE IF NOT EXISTS closing (run TEXT, issue INTEGER, workspace TEXT, PRIMARY KEY(run,issue))")
    db.execute("CREATE TABLE IF NOT EXISTS close_claim (run TEXT, issue INTEGER, sha TEXT, PRIMARY KEY(run,issue))")
    db.execute("CREATE TABLE IF NOT EXISTS close_notice (run TEXT, issue INTEGER, reason TEXT, sent INTEGER,"
               " carded INTEGER, PRIMARY KEY(run,issue))")
    # Its own table, since a tick from before request ids still reads and writes close_notice.
    db.execute("CREATE TABLE IF NOT EXISTS close_request (run TEXT, issue INTEGER, reason TEXT, request TEXT,"
               " PRIMARY KEY(run,issue))")
    unconfirmed = []
    for ticket, issue_repo, pilot in candidates:
        number, branch, item = ticket["number"], ticket["branch"], ticket["item"]
        key = (run if issue_repo == "hr-relay" else f"{run}:{issue_repo}", number)
        review = (review_state(db, run, number) or {}) if issue_repo == "hr-relay" else {}
        saved = db.execute("SELECT workspace FROM closing WHERE run=? AND issue=?", key).fetchone()
        claim = db.execute("SELECT sha FROM close_claim WHERE run=? AND issue=?", key).fetchone()
        matching = [tree for tree in trees["worktrees"] if
                    tree["branch"] and tree["branch"].removeprefix("refs/heads/") == branch and not tree["isMainWorktree"]]
        tree = matching[0] if len(matching) == 1 else None
        recorded_path = review.get("path")
        historical = [identity for identity in roster if recorded_path and identity.partition("::")[2] == recorded_path]
        workspace = historical[0] if len(historical) == 1 else None
        if saved:
            workspace = saved[0]
        if tree:
            workspace = tree["id"]
        workers = roster.get(workspace)
        if pilot and ((not tree and not (saved and claim)) or
                      (tree and (not workers or not all(map(exited_close_worker, workers))))):
            continue
        if not workers and not args.issue and not saved and not review:
            continue
        edit = ("gh", "project", "item-edit", "--project-id", project, "--id", item, "--field-id")
        try:
            if ((not workers and not (saved and claim and not tree)) or not branch or len(matching) > 1
                    or (saved and workspace != saved[0])
                    or (recorded_path and workspace.partition("::")[2] != recorded_path)):
                raise OrcaError("no unique ticket worktree and worker inventory in this Run")
            merged_prs = verify_closed(issue_repo, number, item)
            paths = {pick.HOLDS, args.holds or pick.HOLDS}
            paths.update(Path(review[key]["holds"]) for key in ("hold", "reviewer", "release")
                         if review.get(key) and review[key].get("holds"))
            if workers and not pilot:
                release_close_workers(workers, workspace, run, paths)
            heads = {pr["headRefOid"] for pr in merged_prs
                     if pr["merged"] and not pr["isCrossRepository"] and pr["headRefName"] == branch
                     and pr["repository"]["nameWithOwner"] == f"{OWNER}/{repo_name}"}
            if len(heads) != 1:
                raise OrcaError("closed without a uniquely verified merged task PR")
            sha = heads.pop()
            if not re.fullmatch(r"[0-9a-f]{40}", sha or ""):
                raise OrcaError("invalid merged PR head")
            claim_sha = claim[0] if claim else close_claim_sha(run, workers, issue_repo, number, pilot)
            if pilot and workers:
                proofs = {w["dispatchId"]: inspect_worker(w["dispatchId"]) for w in workers
                          if (w["agentTerminalHandle"] or w["dispatchStatus"] == "dispatched")
                          and not released_worker(w)
                          and (w.get("resource") or {}).get("ownerDispatchId") in (None, w["dispatchId"])}
                if any(not worker_exited(show) for show in proofs.values()):
                    continue
                release_close_workers(workers, workspace, run, paths, proofs=proofs)
            with db:
                db.execute("INSERT OR IGNORE INTO closing VALUES (?,?,?)", (*key, workspace))
                db.execute("INSERT OR IGNORE INTO close_claim VALUES (?,?,?)", (*key, claim_sha))
            remove_closed_tree(repo, workspace, tree, branch, sha)
            release_close_claim(repo, issue_repo, number, claim_sha)
            if pilot:
                note_swept_close(issue_repo, number)
            command(*edit, agent, "--clear")
            command(*edit, stage, "--clear")
            with db:
                db.execute("DELETE FROM closing WHERE run=? AND issue=?", key)
                db.execute("DELETE FROM close_claim WHERE run=? AND issue=?", key)
                db.execute("DELETE FROM close_notice WHERE run=? AND issue=?", key)
                db.execute("DELETE FROM close_request WHERE run=? AND issue=?", key)
            log("closed", {"issue": number, "branch": branch, "head": sha})
        except (OrcaError, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as e:
            # One message per blocked state, its request id saved before sending; its card write is retried on its own.
            # Orca may rewrite a body in transit, so the subject alone names the blocked state.
            # Orca stamps each failed call with fresh request ids; with them every tick would be a new state.
            reason = REQUEST_ID.sub("<id>", str(e))
            digest = hashlib.sha256(reason.encode()).hexdigest()[:12]
            subject = f"#{number}: Needs you after close ({digest})"
            notice = db.execute("SELECT reason,sent,carded FROM close_notice WHERE run=? AND issue=?",
                                key).fetchone()
            if not notice or notice[0] != reason:
                notice, request = (reason, 0, 0), str(uuid.uuid4())
                with db:
                    db.execute("INSERT OR REPLACE INTO close_notice VALUES (?,?,?,0,0)", (*key, reason))
                    db.execute("INSERT OR REPLACE INTO close_request VALUES (?,?,?,?)", (*key, reason, request))
                retry = ["python3", __file__, "close", "--repo-path", str(repo), "--issue", str(number)]
                if actor:
                    retry.extend(["--anchor", actor[1], "--run", run])
                log("Needs you", {"issue": number, "reason": reason, "retry": shlex.join(retry),
                                  "retry_from": "plain shell outside Orca" if actor else "coordinating Orca pane"})
            else:
                # A request saved for another reason belongs to another state's notice.
                request = db.execute("SELECT request FROM close_request WHERE run=? AND issue=? AND reason=?",
                                     (*key, reason)).fetchone()
                request = request and request[0]
            if not notice[1]:
                landed = False
                if not request:
                    reply = runtime("orchestration", "inbox", "--terminal", "run:" + run, "--limit", "10000", "--full")
                    messages = reply["messages"]
                    # Sent without a saved request, so under the legacy subject: plain, or in a rejected escalation's
                    # wrapper that keeps this reason after its first "Original body:" line.
                    legacy = f"#{number}: Needs you after close"
                    for m in messages:
                        head, sep, tail = (m.get("body") or "").partition("\n\nOriginal body:\n")
                        landed = landed or m.get("type") == "status" and (
                            (m.get("subject") == legacy and m.get("body") == reason)
                            or (m.get("subject") == "Rejected escalation: " + legacy and sep
                                and head.startswith("Orca rejected this escalation: ") and tail == reason))
                    if not landed and not (len(messages) >= 10000 or reply.get("truncated")):
                        request = str(uuid.uuid4())
                        with db:
                            db.execute("INSERT OR REPLACE INTO close_request VALUES (?,?,?,?)",
                                       (*key, reason, request))
                    elif not landed:
                        # It may be past the listing's end: send nothing, keep it pending and fail this tick.
                        unconfirmed.append(number)
                if request:
                    runtime("orchestration", "send", *actor, "--to", "run:" + run, "--type", "status",
                            "--subject", subject, "--body", reason, "--retry-request", request)
                if request or landed:
                    with db:
                        db.execute("UPDATE close_notice SET sent=1 WHERE run=? AND issue=?", key)
            if not notice[2]:
                command(*edit, stage, "--single-select-option-id", needs_you)
                with db:
                    db.execute("UPDATE close_notice SET carded=1 WHERE run=? AND issue=?", key)
    if unconfirmed:
        raise OrcaError("incomplete Run mailbox: close notice unconfirmed for " + ", ".join(f"#{n}" for n in unconfirmed))


def close(args):
    import fcntl
    state = Path.home() / ".local/state/dev-auto"
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (state / "fill.lock").open("a+") as lock, sqlite3.connect(state / "starts.sqlite") as db:
        fcntl.flock(lock, fcntl.LOCK_EX)
        close_tick(args, db)


# Codex near its limit, seen 2026-11-22: "⚠ Heads up, you have less than 5% of your 5h limit left."
# and its status line "⚠ 5h limit: only 4% left · resets at 5:57 PM".
# Only the last 5-hour warning (5% or less) hands off; weekly runs to the limit (operator 2026-11-28).
NEAR_LIMIT = re.compile(r"^\s*⚠\s*(?:heads up, you have less than [0-5]% of your 5h limit left"
                        r"|5h limit: only [0-5]% left\b)", re.I)
# Codex's status line under its input box: "GPT-6.1-Sol xhigh · ~/repo".
QUIET_MINUTES = 20
HANDOFF = ("Your account is at its usage handoff point ({why}). Finish the current step, run /handoff, then send "
           "worker_done --outcome failed with the handoff path. A fresh worker on another account continues from it.")
NUDGE = ("Your screen has not changed for {minutes} minutes. If you are blocked, report it with orca orchestration "
         "ask or send; otherwise continue the task.")
LEASE_SECONDS = 30 * 60
LEASE_NUDGE = "Your Project Lease expired. If you are still working, refresh it. If blocked, report it to the Run."


def screen_limit(tail, launch):
    """Why this screen means the worker cannot hand off: a limit line or the model-switch menu."""
    hit = limited(tail)
    if hit:
        return hit
    if launch.get("agent") == "antigravity":
        return next((line.strip() for line in reversed(tail)
                     if re.fullmatch(r"\s*(?:Error:\s*)?(?:model )?quota (?:exhausted|exceeded)\.?\s*", line, re.I)), None)
    menu = codex_prompt(tail)
    if menu and not menu.lower().lstrip().startswith("hooks need review"):
        lines = menu.splitlines()
        below = tail[max(i for i, line in enumerate(tail) if line == lines[0]) + len(lines):]
        # A menu counts only while it is showing: newer output or the input prompt below it makes it history.
        if not any(line.lstrip().startswith(OUTPUT) or re.match(r"^\s*[›❯>](?!\s*\d+[.)] )", line) for line in below):
            return lines[0].strip()
    # The Codex status line's model is not a limit: it differs from the launch model on healthy workers.
    return None


def held_label(agent, terminal):
    """The card text with the coder's seat taken from the terminal's hold, when one is recorded."""
    import seat as pick
    label = ((pick.account_usage.load_json(pick.HOLDS) or {}).get(terminal) or {}).get("label")
    return card_agent(agent, False, label) if label else agent


def card_agent(text, reviewer, label, route=None):
    parts = (text or "").split(" · ")
    if route:
        if reviewer and len(parts) == 1:
            parts.append("")
        role = "reviewer" if reviewer else "coder"
        parts[int(reviewer)] = f"{role} {fleet_seat.route_text(route)}"
    i = 1 if reviewer and len(parts) > 1 else 0
    parts[i] = re.sub(r"\s*@\S+$", "", parts[i]) + " @" + label
    return " · ".join(parts)


ACTIVE = ("Coding", "CI running", "Reviewing", "Fixing", "Handed off")


def watch_host_call(host, *args):
    return runtime(*args) if host == "local" else fleet_seat.account_usage.host_orca(host, *args)


def watch_show(w, repo="hr-relay"):
    dispatch = w["dispatchId"]
    show = inspect_worker(dispatch)
    home = show["dispatch"]
    if (home["id"], home["runId"], home["taskId"]) != (dispatch, w["runId"], w["taskId"]):
        raise OrcaError("Dispatch identity changed")
    host = worker_host(w)
    if host == "local":
        if (show.get("worker") or {}).get("stage") == "server_record":
            raise OrcaError("worker-show returned a server record without execution evidence")
        return show
    execution = watch_host_call(host, "orchestration", "worker-show", "--dispatch", dispatch, "--full")
    if (execution.get("worker") or {}).get("stage") == "server_record" or not execution.get("projection"):
        checkout = fleet_seat.account_usage.host_checkout(host, repo)
        execution = execution_worker_show(host, checkout, dispatch)
    attempt = execution["dispatch"]
    if ((attempt["id"], attempt["taskId"], attempt["status"]) != (dispatch, w["taskId"], home["status"])
            or (execution.get("worker") or {}).get("stage") == "server_record" or not execution.get("projection")):
        raise OrcaError("paired Dispatch differs from its Run record")
    # The execution host's report wins; a Run record it does not confirm may be a stale checkpoint.
    if home.get("lastFailure") not in (None, attempt.get("lastFailure")):
        raise OrcaError("paired Dispatch lastFailure differs from its Run record")
    watch_terminal(w, execution, home.get("assigneeHandle"))
    return {**execution, "dispatch": {**attempt, "runId": home["runId"]}}


def watch_terminal(w, show, home_handle=None):
    handles = {handle for handle in (home_handle, w.get("agentTerminalHandle"),
               show["dispatch"].get("assigneeHandle"),
               (show.get("terminalResource") or {}).get("terminalHandle"),
               (show.get("worker") or {}).get("agentTerminalHandle")) if handle}
    if len(handles) > 1:
        raise OrcaError("Dispatch terminal identity changed")
    return next(iter(handles), None)


def watch_tick(args, db):
    """One pass over the Run's live workers; always logs exactly one watch line."""
    actions, errors = [], []
    try:
        with ThreadPoolExecutor(max_workers=4) as reads:
            watch_pass(args, db, actions, errors, reads)
    except (OrcaError, OSError, ValueError, KeyError, TypeError, sqlite3.Error, subprocess.SubprocessError) as e:
        errors.append({"tick": str(e)})
    finally:
        log("watch", actions + errors or "no action")
    if errors:
        raise OrcaError(f"{len(errors)} watch error(s); see the watch line")


def watch_pass(args, db, actions, errors, reads):
    actor, run = supervisor(args)
    now = time.time()
    hosts = {path.stem.removeprefix("seat-") for path in fleet_seat.STATE.glob("seat-*.lock")}
    for host in ("local", *sorted(hosts - {"local"})):
        try:
            fleet_seat.recover_selection(host, runtime)
        except (OrcaError, OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
            errors.append({"host": host, "seat restore pending": str(e)})
    cfg = fleet_seat.account_usage.load_config()
    holds_path = Path(args.holds or fleet_seat.HOLDS)
    holds = json.loads(holds_path.read_text()) if holds_path.exists() else {}
    tasks = {t["id"]: t for t in runtime("orchestration", "task-list", "--run", run, "--full")["tasks"]}
    cards = {t["number"]: t for t in tickets()}
    agent_cards = None

    def card_for(number, repo=None):
        nonlocal agent_cards
        card = cards.get(number)
        if repo != "dot-agents":
            return card
        if card and card["repo"] == repo:
            return card
        if agent_cards is None:
            agent_cards = {t["number"]: {**t, "repo": repo} for t in tickets(rows=github_state("agent-issues"))}
        return agent_cards.get(number)

    def task_repo(task):
        spec = task.get("spec") or ""
        found = (re.search(r"(?m)^Claim: julianthant/(hr-relay|dot-agents) refs/claims/\d+ ", spec)
                 or re.search(r"julianthant/(hr-relay|dot-agents)\s*#\d+", spec))
        return found[1] if found else None

    grok_starting = set()
    # Fill publishes a card's Agent once a Grok worker's first turn is seen; until then its coder Task is starting.
    grok_starting.update(t["id"] for t in tasks.values() if (m := re.fullmatch(r"#(\d+) coder", t.get("task_title") or ""))
                         and (c := cards.get(int(m[1]))) and not c["agent"] and (c["route"] or [None])[0] == "grok")
    db.execute("CREATE TABLE IF NOT EXISTS watch (run TEXT, terminal TEXT, state TEXT, PRIMARY KEY(run,terminal))")
    saved = dict(db.execute("SELECT terminal,state FROM watch WHERE run=?", (run,)))
    db.execute("CREATE TABLE IF NOT EXISTS watch_replaced (run TEXT, dispatch TEXT, PRIMARY KEY(run,dispatch))")
    replaced = {row[0] for row in db.execute("SELECT dispatch FROM watch_replaced WHERE run=?", (run,))}
    db.execute("CREATE TABLE IF NOT EXISTS watch_restarts (run TEXT, host TEXT, worktree TEXT, role TEXT, head TEXT,"
               " dispatch TEXT, PRIMARY KEY(run,host,worktree,role,head))")
    released_history = ReleasedDispatchHistory(db, run)

    def history_of(dispatch):
        return released_history.read(dispatch, roster_by_dispatch.get(dispatch))

    def save(terminal, state, *, replaced_dispatch=None):
        with db:
            if replaced_dispatch:
                db.execute("INSERT OR IGNORE INTO watch_replaced VALUES (?,?)", (run, replaced_dispatch))
            if state is None:
                db.execute("DELETE FROM watch WHERE run=? AND terminal=?", (run, terminal))
                saved.pop(terminal, None)
            else:
                db.execute("INSERT OR REPLACE INTO watch VALUES (?,?,?)", (run, terminal, json.dumps(state)))
                saved[terminal] = json.dumps(state)

    def escalate(number, subject, body):
        # From the Run's own pane Orca accepts only status mail to run:<id> (sender_not_assignee otherwise).
        runtime("orchestration", "send", *actor, "--to", "run:" + run, "--type", "status",
                "--subject", f"#{number}: {subject}" if number else subject, "--body", body)

    def stage(ticket, name, agent=None):
        if ticket and ticket.get("item") and (ticket["stage"] != name or agent):
            review_card(ticket, name, agent or ticket["agent"] or "")
            ticket["stage"] = name

    def expired(ticket, state, *, after_nudge=False):
        lease = ticket["lease"]
        if lease is None:
            lease = state.get("lease_seen", now)
        if after_nudge:
            lease = max(lease, state.get("lease_nudge", 0))
        return now - max(lease, state.get("started_at", 0)) > LEASE_SECONDS

    def unverifiable_terminal_present(w, show):
        if watch_liveness(show) != "unverifiable":
            return None
        handle = watch_terminal(w, show)
        if handle and handle.startswith("term_"):
            return handle in fleet_seat.live_handles(worker_host(w))

    def task_attempt(task_id, host):
        args = ("orchestration", "dispatch-show", "--task", task_id, "--full")
        home = runtime(*args).get("dispatch")
        execution = home if host == "local" else watch_host_call(host, *args).get("dispatch")
        if home and (not execution or (home["id"], home["status"]) != (execution["id"], execution["status"])):
            raise OrcaError("Task owner differs between the Run and execution host")
        return execution

    def live_successor(dispatch, host):
        """A live Dispatch in a fresh worker list whose retry or follow-up lineage reaches this one."""
        for row in fleet_workers(run, include_remote=False, on=host if host != "local" else None):
            if (row["runId"] == run and row["dispatchStatus"] == "dispatched" and row["dispatchId"] != dispatch
                    and in_coder_chain(row["dispatchId"], dispatch, run)):
                return row["dispatchId"]
        return None

    def require_task_owner(w, statuses):
        attempt = task_attempt(w["taskId"], worker_host(w))
        if not attempt or attempt["id"] != w["dispatchId"] or attempt["status"] not in statuses:
            raise OrcaError("worker is no longer the current attempt of its Task")

    def current_watch(w, original, ticket, action="watch action"):
        fresh = watch_show(w, ticket["repo"] if ticket else "hr-relay")
        attempt, prior = fresh["dispatch"], original["dispatch"]
        resources = (fresh.get("terminalResource"), (fresh.get("projection") or {}).get("resource"))
        if (any(attempt.get(key) != prior.get(key) for key in ("status", "lastFailure"))
                or watch_terminal(w, fresh) != watch_terminal(w, original)
                or (fresh.get("worker") or {}).get("worktreeId") != (original.get("worker") or {}).get("worktreeId")
                or any((resource or {}).get("ownerDispatchId") not in (None, w["dispatchId"]) for resource in resources)):
            raise OrcaError(f"Dispatch identity changed before {action}")
        require_task_owner(w, (attempt["status"],))
        return fresh

    def lease_attention(w, show, ticket, terminal, state, reason):
        if state.get("lease_attention") == reason:
            return
        fresh = current_watch(w, show, ticket)
        if reason == "worker liveness unverifiable":
            if unverifiable_terminal_present(w, fresh) is not True:
                return
        elif watch_liveness(fresh) != "live":
            return
        dispatch = w["dispatchId"]
        request = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{run}/{dispatch}/{reason}"))
        runtime("orchestration", "send", *actor, "--to", "run:" + run, "--type", "status",
                "--subject", f"#{ticket['number']}: {reason}",
                "--body", f"Dispatch {dispatch} needs attention after its Lease expired.",
                "--retry-request", request)
        stage(ticket, "Needs you")
        state["lease_attention"] = reason
        save(terminal, state)
        actions.append({"issue": ticket["number"], "dispatch": dispatch, "reported": reason})

    def issue_of(task_id):
        task = tasks.get(task_id) or {}
        spec = task.get("spec") or ""
        found = (re.search(r"#(\d+)", task.get("task_title") or "") or re.search(r"(?:hr-relay|dot-agents)\s*#(\d+)", spec)
                 or re.search(r"refs/claims/(\d+)", spec))
        return task, int(found[1]) if found else None

    def task_card(task, number):
        return card_for(number, task_repo(task))

    def task_review(ticket, number):
        if number is None or (ticket and cards.get(number) is not ticket):
            return {}
        return review_state(db, run, number) or {}

    def phase(ticket, state, title):
        for name in (state.get("previous_stage"), ticket and ticket["stage"]):
            if name and name not in ("Handed off", "Needs you"):
                return name
        return "Reviewing" if "review" in title else "Coding"

    def task_role(task_id):
        task = tasks.get(task_id) or {}
        title, spec = (task.get(key) or "" for key in ("task_title", "spec"))
        if role := re.search(r"(?m)^Role: .*roles/(coder|reviewer)\.md\b", spec):
            return role[1]
        if role := re.search(r"\b(coder|review(?:er)?)\b", title, re.I):
            return "coder" if role[1].lower() == "coder" else "reviewer"
        if spec.startswith("/goal Implement "):
            return "coder"
        return None

    def role_of(d):
        """Find the role named by this Task or its retry and follow-up ancestry."""
        for _ in range(10):
            if role := task_role(d.get("taskId")):
                return role
            up = d.get("retryOfDispatchId") or d.get("followUpOf")
            if not up:
                return None
            d = history_of(up)["dispatch"]
        return None

    def replacement_for(w, show, number, fresh_handoff, recorded_coder, role, leased):
        dispatch, task_id = w["dispatchId"], w["taskId"]
        worktree = show["worker"]["worktreeId"]
        created = tasks.get(task_id, {}).get("created_at")
        host = worker_host(w)
        repo = task_repo(tasks.get(task_id) or {})
        for other in roster:
            found, other_task_id = other["dispatchId"], other["taskId"]
            same_host = worker_host(other) == host
            if found == dispatch or found in replaced or other_task_id == task_id:
                continue
            if not same_host and other_task_id not in tasks:
                if role == "coder" and found == recorded_coder:
                    return found
                continue
            projection = other.get("projection") or {}
            resource = other.get("resource") or {}
            workspace_id = (projection.get("workspace") or {}).get("id") or resource.get("worktreeId")
            same_tree = worktree and same_host and workspace_id == worktree
            if same_host:
                newer = worker_order[found] < worker_order[dispatch]
            else:
                # Orca appends paired Dispatches without timestamps after each local page.
                other_created = tasks.get(other_task_id, {}).get("created_at")
                newer = bool(created and other_created and other_created > created)
            fresh_history = fresh_handoff and newer and same_tree
            live_on_tree = (same_tree and other["dispatchStatus"] == "dispatched"
                            and (projection.get("liveness") or {}).get("verdict") != "exited"
                            and resource.get("ownerDispatchId") in (None, found))
            other_task, other_number = issue_of(other_task_id)
            other_repo = task_repo(other_task)
            same_ticket = number is not None and other_number == number and (not other_repo or not repo or repo == other_repo)
            active_peer = (leased and same_ticket and other["dispatchStatus"] == "dispatched"
                           and (projection.get("liveness") or {}).get("verdict") != "exited")
            if fresh_history or (role and (live_on_tree or active_peer or (newer and same_ticket))):
                other_role = task_role(other_task_id)
                if not other_role:
                    d = history_of(found)["dispatch"]
                    if d["id"] != found or d["runId"] != run or d["taskId"] != other_task_id:
                        raise OrcaError("Dispatch identity changed")
                    other_role = role_of(d)
                if other_role == role or (fresh_history and other_role is None):
                    return found
        return None

    def followup_route(show, ticket, title):
        """A follow-up Dispatch records no model: its original's route, or the Coder line once that proves a coder."""
        coder = ticket and ticket.get("route") and tuple(ticket["route"][:3])
        card = ((ticket or {}).get("agent") or "").split(" · ")[0]
        d = show["dispatch"]
        for _ in range(10):
            if not d.get("followUpOf"):
                break
            prev = history_of(d["followUpOf"])
            effective = (((prev.get("worker") or {}).get("startOptions") or {}).get("launch") or {}).get("effective") or {}
            route = fleet_seat.effective_route(effective)
            if None not in route:
                if coder and role_of(prev["dispatch"]) == "coder" and not card.startswith("coder " + fleet_seat.route_text(route) + " "):
                    return coder
                return route
            d = prev["dispatch"]
        if "review" not in title and coder:
            return coder
        raise OrcaError(f"no agent, model and effort recorded for Dispatch {show['dispatch']['id']} or its originals")

    def restart(w, show, state, why, crash, *, fresh_handoff=False):
        dispatch, terminal, task_id = w["dispatchId"], w["agentTerminalHandle"], show["dispatch"]["taskId"]
        host = worker_host(w)
        task, number = issue_of(task_id)
        title = task.get("task_title") or ""
        ticket = task_card(task, number)
        leased = bool(ticket and "lease" in ticket)
        pending = state.get("pending") or {}
        # A lost worker-start response may have launched the replacement already; never replay it.
        if pending.get("starting"):
            pending.setdefault("dispatch", dispatch)
            pending.setdefault("number", number)
            resume_start(terminal, state)
            return
        if show["dispatch"]["status"] != "dispatched" and (successor := live_successor(dispatch, host)):
            # A follow-up or retry in the same Task chain is the worker now; this settled attempt is history.
            keep = state.get("coordinator") or state.get("note") or state.get("card")
            save(terminal, state if keep else None, replaced_dispatch=dispatch)
            replaced.add(dispatch)
            actions.append({"issue": number, "dispatch": dispatch, "superseded by": successor})
            return
        usage = not crash and why != CHECKPOINT_HANDOFF

        def restart_evidence():
            fresh = current_watch(w, show, ticket)
            missing = crash and unverifiable_terminal_present(w, fresh) is False
            if crash:
                if watch_liveness(fresh) != "exited" and not missing:
                    raise OrcaError("worker is no longer exited or missing")
            elif fresh["dispatch"]["status"] == "dispatched":
                launch = (((fresh["worker"].get("startOptions") or {}).get("launch") or {}).get("effective") or {})
                tail = watch_host_call(host, "terminal", "read", "--terminal", terminal, "--screen")["terminal"]["tail"]
                if not usage or f"usage limit ({screen_limit(tail, launch)})" != why:
                    raise OrcaError("worker no longer has a confirmed usage limit")
            return fresh

        if leased:
            restart_evidence()
        # Recorded the moment the limit is seen: a held or replaced worker's account is still out of quota.
        if usage and state.get("account") and state.get("usage_handoff") != dispatch:
            fleet_seat.record_usage_handoff(cfg, host, state["account"], now, why)
            state["usage_handoff"] = dispatch
            save(terminal, state)
        review = task_review(ticket, number)
        if review.get("stage") == "Needs you":
            return
        observed_role = role_of(show["dispatch"])
        if replacement := replacement_for(w, show, number, fresh_handoff, review.get("coder"), observed_role, leased):
            owed = {"coordinator": state["coordinator"]} if state.get("coordinator") else None
            save(terminal, owed, replaced_dispatch=dispatch)
            replaced.add(dispatch)
            actions.append({"issue": number, "dispatch": dispatch, "replaced by": replacement})
            return
        report = failure_of(show)
        checkpoint = None
        if (not leased and not crash and isinstance(report, dict) and report.get("provenance") == "worker_report"
                and report.get("outcome") == "failed" and report.get("reportPath")):
            worktree = show["worker"]["worktreeId"]
            tree = runtime("worktree", "show", "--worktree", "id:" + worktree)["worktree"]
            if tree["id"] != worktree:
                raise OrcaError("worker worktree changed")
            branch = "refs/heads/" + tree["branch"].removeprefix("refs/heads/")
            head = command("git", "-C", tree["path"], "rev-parse", "--verify", branch).strip()
            checkpoint = {"task": task_id, "head": head}
            if checkpoint == state.get("checkpoint"):
                if state.get("checkpoint_blocked") != dispatch:
                    current_watch(w, show, ticket)
                    escalate(number, "checkpoint restart limit",
                             f"Dispatch {dispatch} reported another checkpoint at {head[:12]}. "
                             f"Inspect its handoff: {report['reportPath']}.")
                    state.setdefault("previous_stage", phase(ticket, state, title))
                    stage(ticket, "Needs you")
                    for key in ("handoff", "handoff_reason", "pending"):
                        state.pop(key, None)
                    state["checkpoint_blocked"] = dispatch
                    save(terminal, state)
                    actions.append({"issue": number, "dispatch": dispatch, "reported": "checkpoint restart limit"})
                return
        if usage and not state.get("account") and (not leased or show["dispatch"]["status"] == "dispatched"):
            if state.get("escalated") != "account":
                if leased:
                    restart_evidence()
                else:
                    current_watch(w, show, ticket)
                escalate(number, "limit account unknown", f"Dispatch {dispatch} must restart ({why}), but no hold "
                         "records its account, so another account cannot be proven. It was left running.")
                stage(ticket, "Needs you")
                state["escalated"] = "account"
                save(terminal, state)
                actions.append({"issue": number, "dispatch": dispatch, "reported": "account"})
            return
        worktree = show["worker"]["worktreeId"]
        role = "reviewer" if (review.get("reviewer") or {}).get("dispatch") == dispatch else observed_role or "coder"
        tree = None
        restart_key = None
        if leased:
            tree = watch_host_call(host, "worktree", "show", "--worktree", "id:" + worktree)["worktree"]
            branch = tree["branch"].removeprefix("refs/heads/")
            if tree["id"] != worktree or (ticket.get("branch") and ticket["branch"] != branch):
                raise OrcaError("worker worktree or branch changed")
            git = ("git", "-C", tree["path"], "rev-parse", "--verify", "refs/heads/" + branch)
            head = (command(*git) if host == "local" else
                    fleet_seat.account_usage.remote_output(host, Path(tree["path"]), git)).strip()
            if not github_poller.SHA.fullmatch(head):
                raise OrcaError("worker branch HEAD unavailable")
            restart_key = (run, host, worktree, role, head)
            prior = db.execute("SELECT dispatch FROM watch_restarts WHERE run=? AND host=? AND worktree=? AND role=? AND head=?",
                               restart_key).fetchone()
            if prior:
                restart_evidence()
                repo = f"{OWNER}/{ticket['repo']}"
                fleet_seat.comment_once(command, repo, number,
                                        f"Needs you. The {role} stopped again at branch HEAD `{head}`.",
                                        f"lease-restart/{repo}/{number}/{role}/{head}")
                require_task_owner(w, (show["dispatch"]["status"],))
                stage(ticket, "Needs you")
                actions.append({"issue": number, "dispatch": dispatch, "reported": "restart limit"})
                return
        state["pending"] = {"why": why, "crash": crash}
        if not crash:
            state.setdefault("previous_stage", phase(ticket, state, title))
            stage(ticket, "Handed off")
        save(terminal, state)
        launch = (((show["worker"].get("startOptions") or {}).get("launch") or {}).get("effective") or {})
        route = fleet_seat.effective_route(launch)
        if None in route:
            if leased and role == "reviewer" and section(ticket["body"], "Reviewer"):
                route = review_route(ticket["body"])
            else:
                route = followup_route(show, ticket, title)
        current_route = route
        body = (ticket or {}).get("body", "")
        candidates = (route,)
        coder_models = []
        allow_named = False
        if ticket and not ticket.get("research"):
            if role == "reviewer":
                named = review_route(body) if re.search(r"(?i)\bReviewer:", body) else None
                if named and (usage or named[:3] == route[:3]):
                    route = named
                coder_models = coder_models_for_review(db, ticket)
                candidates, allow_named = review_seat(ticket, route, coder_models, False)
            elif usage or leased:
                if leased or body:
                    route = tuple(ticket.get("route") or route)
                candidates = fleet_seat.routes_for(role, route, section(body, "Tier"))
        elif role == "reviewer":
            coder_models = recorded_coder_models(db, review.get("repo"), number)
        source = state.get("account") if usage and current_route[0] != "grok" else None
        seats = dict(cfg, account=[r for r in cfg["account"] if r["id"] != source])
        owed = set(owed_restores(db)) - {f"watch:{run}:{terminal}"}
        if owed and route[0] == "codex":
            actions.append({"issue": number, "dispatch": dispatch, "waiting for coordinator restore": sorted(owed)})
            return
        if owed:
            candidates = [r for r in candidates if r[0] != "codex"]
        note = (f"You replace Dispatch {dispatch}, which stopped: {why}."
                + (f" Its handoff: {report['reportPath']}." if isinstance(report, dict) and report.get("reportPath") else "")
                + (f" Its last report:\n{report['body'][:1500]}\n" if isinstance(report, dict) and report.get("body") else " ")
                + (f"Read the newest handoff and .work/progress-{number}.md in this worktree. "
                   "Use the progress file and branch HEAD to continue where the predecessor stopped." if leased else
                   "Read its handoff first if there is one; otherwise continue from the last commit on this branch.")
                + (f"\n\nIts own resume note, never delivered:\n{state['note']['body']}" if state.get("note") else ""))
        if role == "coder":
            note += "\n\n" + fleet_seat.last_spec_line(task.get("spec"))
        # --retry-of names a failed Task's last attempt; after an Orca restart the Task can be ready again.
        retry = show["dispatch"]["status"] == "dispatched" or task.get("status") != "ready"
        fresh_task = leased and (state.get("fresh_task") or not retry
                                 or show["dispatch"]["status"] not in ("dispatched", "failed"))
        restart_title = f"#{number} {role} restart of {dispatch}"
        original_spec = (task.get("spec") or "").rstrip()
        brief, _, claim_line = original_spec.rpartition("\n")
        restart_spec = ((brief + "\n\n" + note) if role == "coder" and claim_line.startswith("Claim: ")
                        else original_spec + "\n\n" + note)

        def prepare(account, selected, reason):
            fresh = restart_evidence() if leased else current_watch(w, show, ticket, "restart")
            attempt = fresh["dispatch"]
            original = show["dispatch"]
            owner = ((fresh.get("projection") or {}).get("resource") or {}).get("ownerDispatchId")
            if (any(attempt.get(key) != original.get(key) for key in
                    ("id", "runId", "taskId", "assigneeHandle", "status", "lastFailure"))
                    or attempt.get("assigneeHandle") not in (None, terminal)
                    or owner not in (None, dispatch)
                    or (fresh.get("worker") or {}).get("worktreeId") != show["worker"]["worktreeId"]):
                raise OrcaError("Dispatch identity changed before restart")
            if not leased and crash and attempt["status"] == "dispatched" and not worker_exited(fresh):
                raise OrcaError("worker is no longer exited or missing")
            if not leased and attempt["status"] == "dispatched":
                if usage:
                    tail = watch_host_call(host, "terminal", "read", "--terminal", terminal, "--screen")["terminal"]["tail"]
                    if f"usage limit ({screen_limit(tail, launch)})" != why:
                        raise OrcaError("usage limit changed before restart")
            if selected[:3] != current_route[:3] and (selected[0] == "codex" or len(selected) == 4 and selected[3]):
                worktree = show["worker"]["worktreeId"]
                checkout = tree or watch_host_call(host, "worktree", "show", "--worktree", "id:" + worktree)["worktree"]
                if checkout["id"] != worktree:
                    raise OrcaError("worker worktree changed")
                selected = selected if len(selected) == 4 else (*selected, None)
                if host == "local":
                    worker_settings(Path(checkout["path"]), selected)
                else:
                    remote_tree_settings(host, Path(checkout["path"]), checkout, selected)
                if leased:
                    fresh = restart_evidence()
                else:
                    current_watch(w, show, ticket)
            if show["dispatch"]["status"] == "dispatched":
                abandon = leased and crash
                if abandon:
                    # An exited process can still have an unfenced Dispatch or a newly attached pane.
                    current = next((row for row in fleet_workers(run, include_remote=False,
                                                                on=host if host != "local" else None)
                                    if row["dispatchId"] == dispatch), None)
                    if (not current or (current["runId"], current["taskId"], current["dispatchStatus"]) !=
                            (run, task_id, "dispatched")
                            or (current.get("resource") or {}).get("ownerDispatchId") not in (None, dispatch)):
                        raise OrcaError("Dispatch inventory changed before crash fence")
                    latest = {**current, "host": host}
                    evidence = current_watch(latest, fresh, ticket, "crash fence")
                    handle = watch_terminal(latest, evidence)
                    if (handle != watch_terminal(w, fresh) or not handle or not handle.startswith("term_")
                            or watch_liveness(evidence) not in ("exited", "unverifiable")
                            or handle in fleet_seat.live_handles(host)):
                        raise OrcaError("worker terminal is present or changed before crash fence")
                verb = "worker-abandon" if abandon else "worker-stop"
                stop = watch_host_call(host if abandon else "local", "orchestration", verb, "--dispatch", dispatch, "--full")
                expected_state = "abandoned" if abandon else "stopped"
                if (stop.get("dispatchId") != dispatch or stop.get("state") != expected_state
                        or stop.get("alreadySettled") is not False
                        or stop.get("stale", None if abandon else False) is not False):
                    raise OrcaError("worker Dispatch was not fenced by this watch attempt")
                require_task_owner(w, ("failed",))
                actions.append({"issue": number, "stopped": dispatch, "process": stop.get("processAction")})
            state["pending"].update(starting=True, dispatch=dispatch, task=task_id, number=number, title=title,
                                    worktree=show["worker"]["worktreeId"], route=selected, account=account["id"],
                                    label=account["label"], note=note, retry=retry and not fresh_task, role=role,
                                    host=host, repo=ticket and ticket["repo"], leased=leased,
                                    fallback=fleet_seat.fallback_note(route, selected, reason))
            if fresh_task:
                state["pending"].update(fresh_title=restart_title, fresh_spec=restart_spec)
            if checkpoint:
                state["pending"]["checkpoint"] = checkpoint
            with db:
                if restart_key:
                    db.execute("INSERT INTO watch_restarts VALUES (?,?,?,?,?,?)", (*restart_key, dispatch))
                save(terminal, state)

        try:
            start_args = (("--spec", restart_spec, "--task-title", restart_title) if fresh_task else
                          ("--task", task_id, *(("--retry-of", dispatch) if retry else ())))
            started = fleet_seat.start(seats, role, number, host, route, runtime=runtime,
                                   holds_path=holds_path, before_start=prepare, candidates=candidates,
                                   coder_models=coder_models, allow_named=allow_named,
                                   task_spec=task.get("spec"),
                                   prefer=(current_route, state["account"]) if state.get("account") and not usage else None,
                                   worker_args=(*actor, *start_args, "--worktree", "id:" + worktree))
        except fleet_seat.NoSeat as e:
            actions.append({"issue": number, "dispatch": dispatch, "waiting for seat": e.reasons})
            if usage and ticket:
                if leased:
                    restart_evidence()
                else:
                    current_watch(w, show, ticket)
                seat_wait(ticket, role, e.reasons, lambda: (actor, run), now)
            return
        except (fleet_seat.ClaimTaken, subprocess.SubprocessError) as e:
            raise OrcaError(str(e)) from e
        except StartNotApplied as e:
            with db:
                if restart_key:
                    db.execute("DELETE FROM watch_restarts WHERE run=? AND host=? AND worktree=? AND role=? AND head=? AND dispatch=?",
                               (*restart_key, dispatch))
                state["pending"] = {"why": why, "crash": crash}
                if leased and retry and not fresh_task and re.search(r"retry|not.startable|Task .*ready", str(e), re.I):
                    state["fresh_task"] = True
                save(terminal, state)
            send_note(terminal, state)
            raise OrcaError(f"restart of {dispatch} not applied: {e}") from e
        if error := started.get("restore_error"):
            errors.append({"seat restore pending": error})
        adopt(terminal, state, started["dispatch"], started["terminal"], turn_observed=started["turn_observed"])

    def resume_start(terminal, state, *, listed=None):
        """Adopt the retry Orca started for a lost worker-start response; otherwise ask the Run once."""
        p = state["pending"]
        task_id = p.get("task")
        if p.get("fresh_title"):
            matches = [task["id"] for task in (tasks if listed is None else listed).values() if task.get("task_title") == p["fresh_title"]
                       and task.get("spec") == p["fresh_spec"]]
            if len(matches) > 1:
                raise OrcaError(f"{len(matches)} Tasks match the pending restart of {p['dispatch']}")
            task_id = next(iter(matches), None)
        if task_id:
            host = p.get("host", "local")
            new = (task_attempt(task_id, host) or {}).get("id")
            if not p.get("leased") and host != "local" and new in (None, p["dispatch"]):
                new = next((worker["dispatchId"] for worker in roster if worker["taskId"] == task_id
                            and worker_host(worker) == host and worker["dispatchId"] != p["dispatch"]
                            and worker["dispatchStatus"] == "dispatched"), None)
            if new and new != p["dispatch"]:
                candidate = {"dispatchId": new, "host": host, "runId": run, "taskId": task_id}
                show = watch_show(candidate, p.get("repo") or "hr-relay")
                d, worker = show["dispatch"], show.get("worker") or {}
                lineage = p["dispatch"] if p.get("retry", True) else None
                if (d["id"] == new and d.get("retryOfDispatchId") == lineage and d["runId"] == run
                        and d["taskId"] == task_id and worker.get("worktreeId") == p["worktree"]
                        and start_identity(worker)[0] == new):
                    if p.get("leased"):
                        require_task_owner(candidate, (d["status"],))
                    adopt(terminal, state, *start_identity(worker))
                    return
                if p.get("leased"):
                    raise OrcaError("current Task attempt does not match the pending restart")
        if state.get("escalated") != "start":
            if p.get("fresh_title") and listed is None:
                # The fresh Task can be newer than this pass's Task list; resolve it again from a fresh list alone.
                return resume_start(terminal, state, listed={t["id"]: t for t in runtime(
                    "orchestration", "task-list", *(actor or ["--run", run]), "--full")["tasks"]})
            if p.get("task"):
                original = {"dispatchId": p["dispatch"], "host": p.get("host", "local"), "runId": run, "taskId": p["task"]}
                observed = watch_show(original, p.get("repo") or "hr-relay")
                require_task_owner(original, (observed["dispatch"]["status"],))
            escalate(p["number"], "restart unconfirmed",
                     f"Inspect the restart of Dispatch {p['dispatch']} in Run {run}, then clear its watch row.")
            stage(card_for(p["number"], p.get("repo")), "Needs you")
            state["escalated"] = "start"
            save(terminal, state)
            actions.append({"issue": p["number"], "dispatch": p["dispatch"], "reported": "start"})

    def adopt(terminal, state, new, handle, *, turn_observed=False):
        p = state["pending"]
        number, route, ticket = p["number"], p["route"], card_for(p["number"], p.get("repo"))
        with fleet_seat.edit_holds(holds_path) as edit:
            edit.pop(terminal, None)
            edit.setdefault(handle, dict(account=p["account"], label=p["label"], agent=route[0], model=route[1],
                                         effort=route[2], host=p.get("host", "local"), at=int(now)))
        host = p.get("host", "local")
        if route[0] == "grok" and not turn_observed and not grok_turn_observed(new, host):
            grok_starting.add(p["task"])
            if state.get("escalated") == "turn":
                return
            attempt = inspect_worker(new)["dispatch"]
            successor = {"dispatchId": new, "host": host, "runId": run, "taskId": attempt["taskId"]}
            observed = watch_show(successor, p.get("repo") or "hr-relay")
            require_task_owner(successor, (observed["dispatch"]["status"],))
            # A turn that arrived after the first transcript read confirms the start.
            observed = grok_turn_observed(new, host)
            if observed is None:
                raise OrcaError(f"Grok turn evidence for Dispatch {new} is unavailable")
            if not observed:
                escalate(number, "Grok restart unconfirmed", f"Orca has no observed turn for Dispatch {new}.")
                stage(ticket, "Needs you")
                state["escalated"] = "turn"
                save(terminal, state)
                return
            grok_starting.discard(p["task"])
        review = task_review(ticket, number)
        if review and review.get("coder") == p["dispatch"]:
            assign_coder(review, new, handle)
            if review.get("agent"):
                review["agent"] = card_agent(review["agent"], False, p["label"], route if p.get("fallback") else None)
        elif review and (review.get("reviewer") or {}).get("dispatch") == p["dispatch"]:
            review["reviewer"].update(dispatch=new, terminal=handle, holds=str(holds_path), route=route)
            review["expected"] = new
        else:
            review = None
        row = {"relaunched": bool(state.get("relaunched") or p["crash"]), "account": p["account"],
               "note": {"to": new, "subject": f"#{number}: resume" if number else "resume", "body": p["note"]}}
        if p.get("leased"):
            row["started_at"] = int(now)
            row["note"]["leased"] = True
        if p.get("fresh_title"):
            row.pop("note")
        if checkpoint := p.get("checkpoint") or state.get("checkpoint"):
            row["checkpoint"] = checkpoint
        if p.get("coordinator"):
            row["coordinator"] = p["coordinator"]
        role = p.get("role") or ("reviewer" if "review" in p["title"] else "coder")
        if "note" in row and role == "coder" and fleet_seat.last_spec_line(p["note"]).startswith("Claim: "):
            row["note"]["claim_issue"] = number
        if ticket:
            # The card leaves Handed off only once the resume note has a receipt.
            row["card"] = {"number": number, "stage": (state.get("card") or {}).get("stage") or phase(ticket, state, p["title"]),
                           "agent": card_agent(ticket["agent"], role == "reviewer", p["label"], route if p.get("fallback") else None),
                           "role": role, "fallback": p.get("fallback"), "dispatch": new}
            if p.get("leased"):
                row["card"]["repo"] = ticket["repo"]
        # A restarted coder's model counts for reviewer exclusion only once it reports green (#89).
        if review and role == "coder" and ticket and not ticket.get("research"):
            review.update(repo=f"{OWNER}/{ticket['repo']}", model=route[1] or review.get("model"))
        # One transaction: an interruption leaves either the predecessor row (adopted again) or the new row.
        with db:
            if review:
                db.execute("INSERT OR REPLACE INTO reviews VALUES (?,?,?)", (run, number, json.dumps(review)))
            db.execute("DELETE FROM watch WHERE run=? AND terminal=?", (run, terminal))
            db.execute("INSERT OR REPLACE INTO watch VALUES (?,?,?)", (run, handle, json.dumps(row)))
            if p.get("leased"):
                db.execute("INSERT OR IGNORE INTO watch_replaced VALUES (?,?)", (run, p["dispatch"]))
        if p.get("leased"):
            replaced.add(p["dispatch"])
        saved.pop(terminal, None)
        saved[handle] = json.dumps(row)
        actions.append({"issue": number, "restarted": p["dispatch"], "as": new, "why": p["why"], "account": p["label"]})
        send_note(handle, row)

    def sent_followup(note):
        """The follow-up Orca started for an earlier send of this note, as its receipt; None if there is none."""
        for task in tasks.values():
            if task.get("task_title") != note["subject"] or task.get("spec") != note["body"]:
                continue
            new = (runtime("orchestration", "dispatch-show", "--task", task["id"], "--full").get("dispatch") or {}).get("id")
            if not new:
                continue
            attempt = runtime("orchestration", "worker-show", "--dispatch", new, "--full")["dispatch"]
            # The Task's current attempt may be a retry of the follow-up; its lineage must still reach the note's target.
            if (attempt["id"] == new and attempt["runId"] == run and attempt["taskId"] == task["id"] and new != note["to"]
                    and in_coder_chain(attempt.get("retryOfDispatchId") or attempt.get("followUpOf"), note["to"], run)):
                return {"delivery": "follow_up", "followUpOf": note["to"], "dispatchId": new}
        return None

    def send_note(handle, row):
        """Retried each tick until confirmed: the coordinator's account, the resume note, then the card."""
        failure = None
        if row.get("coordinator"):
            try:
                restore_coordinator(row["coordinator"])
                row.pop("coordinator")
                save(handle, row)
            except (OrcaError, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as e:
                failure = e  # the note and card go on; the restore is retried next tick
        if row.get("note"):
            note = row["note"]
            # A send whose reply was lost may have started a follow-up already; adopt it rather than start another.
            # A row saved before request ids has neither mark, so look it up whenever no request id is saved.
            receipt = (note.get("sending") or not note.get("request")) and sent_followup(note)
            if not receipt:
                if note.get("claim_issue") is not None:
                    try:
                        fleet_seat.start_claim(note["claim_issue"], note["body"])
                    except (fleet_seat.ClaimTaken, subprocess.SubprocessError) as e:
                        raise OrcaError(str(e)) from e
                # Saved before the call, so a retry replays Orca's receipt whatever the first delivery was.
                note.setdefault("request", str(uuid.uuid4()))
                note["sending"] = True
                save(handle, row)
                receipt = runtime("orchestration", "send", *actor, "--to", "dispatch:" + note["to"],
                                  *(("--type", "question") if note.get("leased") else ()),
                                  "--subject", note["subject"], "--body", note["body"],
                                  "--retry-request", note["request"])
            row.pop("note")
            found = re.match(r"#(\d+):", note["subject"])
            number = int(found[1]) if found else None
            review = None
            if receipt.get("delivery") in ("follow_up", "reopened", "started_fresh"):
                # The replacement had settled, so the note started a new Dispatch; review must expect that one.
                new = followup_dispatch(receipt, note["to"], run)
                resend_brief(actor, receipt, new, note["subject"], note["body"])
                review = review_state(db, run, number) if number is not None else None
                coder = review and review.get("coder") == note["to"]
                reviewer = review and (review.get("reviewer") or {}).get("dispatch") == note["to"]
                # The follow-up may run in a fresh pane: review, the hold and this row move with its verified terminal.
                show = runtime("orchestration", "worker-show", "--dispatch", new, "--full")
                verified = (show["dispatch"]["id"] == new and show["dispatch"]["runId"] == run
                            and start_identity(show.get("worker") or {})[0] == new)
                if (coder or reviewer) and not verified:
                    raise OrcaError(f"unverified follow-up {new} of {note['to']}")
                terminal = start_identity(show["worker"])[1] if verified else handle
                if verified and row.get("checkpoint"):
                    row["checkpoint"]["task"] = show["dispatch"]["taskId"]
                if coder:
                    assign_coder(review, new, terminal)
                elif reviewer:
                    review["reviewer"].update(dispatch=new, terminal=terminal)
                    review["expected"] = new
                else:
                    review = None
                actions.append({"issue": number, "followed up": note["to"], "as": new})
            moved = None
            if receipt.get("delivery") in ("follow_up", "reopened", "started_fresh") and terminal != handle:
                moved = terminal
                with fleet_seat.edit_holds(holds_path) as edit:
                    if handle in edit:
                        edit[moved] = edit.pop(handle)
                if handle in holds:
                    holds[moved] = holds.pop(handle)
            # One transaction: review stays gated on the note until it expects the Dispatch that received it.
            with db:
                if review:
                    db.execute("INSERT OR REPLACE INTO reviews VALUES (?,?,?)", (run, number, json.dumps(review)))
                elif receipt.get("delivery") in ("follow_up", "reopened", "started_fresh") and number is not None:
                    # No review yet: its first discovery reads the follow-up's report, not the predecessor's.
                    db.execute("CREATE TABLE IF NOT EXISTS followups (run TEXT, issue INTEGER, dispatch TEXT,"
                               " PRIMARY KEY(run,issue))")
                    db.execute("INSERT OR REPLACE INTO followups VALUES (?,?,?)", (run, number, new))
                if moved:
                    db.execute("DELETE FROM watch WHERE run=? AND terminal=?", (run, handle))
                db.execute("INSERT OR REPLACE INTO watch VALUES (?,?,?)", (run, moved or handle, json.dumps(row)))
            if moved:
                saved.pop(handle, None)
                handle = moved
            saved[handle] = json.dumps(row)
            actions.append({"note": receipt.get("delivery"), "to": note["to"]})
        if row.get("card"):
            card = row["card"]
            ticket = card_for(card["number"], card.get("repo"))
            stage(ticket, card["stage"], card["agent"])
            if ticket and card.get("role"):
                repo = f"{OWNER}/{ticket['repo']}"
                if note := card.get("fallback"):
                    fleet_seat.comment_once(command, repo, card["number"], note, card["dispatch"])
                fleet_seat.clear_wait(repo, card["number"], card["role"])
            row.pop("card")
            save(handle, row)
        if failure:
            raise failure

    def follow_pane(terminal, dispatch, number, state):
        """An Orca restart resumes a worker in a new pane: its review row, watch row and hold follow the Dispatch."""
        review = (review_state(db, run, number) or {}) if number is not None else {}
        reviewer = review.get("reviewer") or {}
        if review.get("coder") == dispatch:
            old, review["coder_terminal"] = review.get("coder_terminal"), terminal
        elif reviewer.get("dispatch") == dispatch:
            old, reviewer["terminal"] = reviewer.get("terminal"), terminal
        else:
            return state
        if old == terminal:
            return state
        moved = None if state else json.loads(saved.get(old) or "null")
        with db:
            db.execute("INSERT OR REPLACE INTO reviews VALUES (?,?,?)", (run, number, json.dumps(review)))
            if moved is not None:
                db.execute("DELETE FROM watch WHERE run=? AND terminal=?", (run, old))
                db.execute("INSERT OR REPLACE INTO watch VALUES (?,?,?)", (run, terminal, json.dumps(moved)))
        if moved is not None:
            saved.pop(old, None)
            saved[terminal] = json.dumps(moved)
        with fleet_seat.edit_holds(holds_path) as edit:
            if old in edit and terminal not in edit:
                edit[terminal] = edit.pop(old)
        if old in holds and terminal not in holds:
            holds[terminal] = holds.pop(old)
        actions.append({"issue": number, "dispatch": dispatch, "pane": terminal, "was": old})
        return state if moved is None else moved

    def card_hold(ticket, title, show, host):
        """The hold a live worker lost with its old pane (the picker prunes dead handles), from the seat its card names."""
        parts = ((ticket or {}).get("agent") or "").split(" · ")
        reviewer = "review" in title
        if reviewer and len(parts) < 2:
            return None
        _, at, label = parts[1 if reviewer else 0].rpartition("@")
        rows = [r for r in cfg["account"] if at and r.get("host", "local") == host and r.get("label") == label.strip()]
        if at and host == "local" and label.strip() == fleet_seat.ANTIGRAVITY["label"]:
            rows.append(fleet_seat.ANTIGRAVITY)
        if not rows:
            return None
        launch = (((show.get("worker") or {}).get("startOptions") or {}).get("launch") or {}).get("effective") or {}
        route = fleet_seat.effective_route(launch)
        try:
            route = followup_route(show, ticket, title) if None in route else route
        except OrcaError:
            return None
        row = next((r for r in rows if r.get("agent") == route[0]), None)
        return row and dict(account=row["id"], label=row["label"], agent=route[0], model=route[1], effort=route[2],
                            host=host, at=int(now))

    def restore_prompt(ticket, state, title):
        """The forwarded prompt was answered: give the card back so review_tick reads the coder's report."""
        if not state.get("prompt"):
            return
        if ticket and ticket["stage"] == "Needs you":
            stage(ticket, state.get("prompt_stage") or phase(ticket, state, title))
        for key in ("prompt", "prompt_stage"):
            state.pop(key, None)
        actions.append({"issue": ticket and ticket["number"], "prompt cleared": True})

    roster = []
    for w in pass_workers(run, getattr(args, "workers", None)):
        if w["runId"] != run:
            if worker_host(w) == "local":
                raise OrcaError("worker-list returned a different Run")
            continue
        if worker_host(w) == "local" and not (((w.get("projection") or {}).get("host") or {}).get("kind")):
            raise OrcaError("worker-list row has no projected host")
        roster.append(w)
    roster_by_dispatch = {w["dispatchId"]: w for w in roster}
    worker_order = {w["dispatchId"]: pos for pos, w in enumerate(roster)}
    task_of = {w["dispatchId"]: w["taskId"] for w in roster}
    due = {}
    for host in sorted({"local", *(worker_host(w) for w in roster)}):
        try:
            due.update(((host, handle), why) for _, handle, why in fleet_seat.due(cfg, host, now))
        except (OrcaError, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            errors.append({"host": host, "handoff check": str(error)})

    # The retry of a lost start is listed first and hides the old row from the loop below.
    for terminal, raw in list(saved.items()):
        state = json.loads(raw)
        try:
            if (state.get("pending") or {}).get("starting"):
                resume_start(terminal, state)
            elif state.get("coordinator") or state.get("note") or state.get("card"):
                send_note(terminal, state)
        except (OrcaError, OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as e:
            errors.append({"terminal": terminal, "error": str(e)})

    seen_terminals, seen_tasks = set(), set()
    research = research_root()
    candidates = []
    live_reads = {}
    for w in roster:
        terminal, dispatch, task_id = w["agentTerminalHandle"], w["dispatchId"], w["taskId"]
        task, number = issue_of(task_id)
        host = worker_host(w)
        if host != "local" and (not task or number is None):
            continue
        try:
            ticket = task_card(task, number)
        except (OrcaError, ValueError, KeyError, TypeError) as error:
            errors.append({"dispatch": dispatch, "error": str(error)})
            continue
        if host != "local" and not (ticket and "lease" in ticket):
            continue
        if (task_id in grok_starting or re.fullmatch(r"#\d+ research", task.get("task_title") or "")
                or (ticket or {}).get("research")):
            continue
        owner = (w.get("resource") or {}).get("ownerDispatchId")
        # worker-list is newest first: act only on the current attempt of each pane and Task.
        if (not terminal and not (ticket and "lease" in ticket)) or (owner and owner != dispatch):
            # Without a pane record, or on a pane handed to another Task's follow-up, this is still its Task's
            # newest attempt; an owner in the same Task is listed later as that attempt.
            if not (owner and owner != dispatch and task_of.get(owner) == task_id):
                seen_tasks.add(task_id)
            continue
        # A newer attempt on a pane a follow-up took is still its Task's current one: record both first.
        pane = (host, terminal) if terminal else None
        history = (pane is not None and pane in seen_terminals) or task_id in seen_tasks
        if pane:
            seen_terminals.add(pane)
        seen_tasks.add(task_id)
        if history or dispatch in replaced:
            continue
        state = json.loads(saved.get(terminal) or "null")
        unwatched = state is None
        live = w["dispatchStatus"] == "dispatched"
        handed_off = ticket and ticket["stage"] == "Handed off"
        lease_card = ticket and "lease" in ticket
        if (not live and unwatched and not handed_off
                and (w["dispatchStatus"] != "failed" or (w.get("workerState") == "stopped" and not lease_card))):
            continue
        review = task_review(ticket, number)
        named = {review.get("coder"), review.get("expected"), (review.get("reviewer") or {}).get("dispatch")}
        in_work = ticket and (ticket["stage"] in ACTIVE or ("lease" in ticket and ticket["stage"] == "Merging"))
        if not live and unwatched and not (ticket and (in_work or dispatch in named)):
            continue  # Only a ticket still in work can have a current crash.
        candidates.append((w, task, number, ticket, state))
        if live:
            live_reads[dispatch] = reads.submit(watch_show, w, ticket["repo"] if ticket else "hr-relay")

    for w, task, number, ticket, state in candidates:
        terminal, dispatch = w["agentTerminalHandle"], w["dispatchId"]
        host = worker_host(w)
        live = dispatch in live_reads
        unwatched = state is None
        state = state or {}
        title = task.get("task_title") or ""
        leased = bool(ticket and "lease" in ticket)
        try:
            facts = released_history.cached(w)
            if (facts and facts["finished"] and not (state.get("pending") or state.get("handoff"))
                    and not (leased and w["dispatchStatus"] == "failed" and w.get("workerState") == "stopped")
                    and not (ticket and ticket["stage"] == "Handed off")):
                restore_prompt(ticket, state, title)
                keep = state.get("coordinator") or state.get("note") or state.get("card")
                save(terminal, state if keep else None)
                continue
            show = live_reads[dispatch].result() if live else watch_show(w, ticket["repo"] if ticket else "hr-relay")
            attempt = show["dispatch"]
            if (attempt["id"], attempt["runId"], attempt["taskId"]) != (dispatch, run, w["taskId"]):
                raise OrcaError("Dispatch identity changed")
            if attempt["status"] != w["dispatchStatus"]:
                continue  # The inventory crossed a transition. Let the next pass classify the new state.
            actual_terminal = watch_terminal(w, show) if leased else attempt.get("assigneeHandle")
            if terminal and actual_terminal and terminal != actual_terminal:
                continue
            if not terminal:
                terminal = actual_terminal or dispatch
                w = {**w, "agentTerminalHandle": terminal}
                state = json.loads(saved.get(terminal) or "{}")
                unwatched = not state
            worktree = (show.get("worker") or {}).get("worktreeId") or ""
            if Path(worktree.partition("::")[2]).parent == research:
                continue
            released_history.remember(w, show)
            pane_owner = ((show.get("projection") or {}).get("resource") or show.get("terminalResource") or {}).get("ownerDispatchId")
            if not live and pane_owner not in (None, dispatch):
                # Its pane now belongs to a newer Dispatch, whose watch row it shares: settled history.
                with db:
                    db.execute("INSERT OR IGNORE INTO watch_replaced VALUES (?,?)", (run, dispatch))
                replaced.add(dispatch)
                continue
            if not live and number is not None and not ticket and not state.get("coordinator"):
                # The issue is closed: its handoffs and crashes have nothing left to restart on.
                save(terminal, None, replaced_dispatch=dispatch)
                replaced.add(dispatch)
                actions.append({"issue": number, "dispatch": dispatch, "skipped": "issue closed"})
                continue
            if live and (show.get("worker") or {}).get("state") == "stop_unknown":
                if not ticket or "lease" not in ticket:
                    save(terminal, {"coordinator": state["coordinator"]} if state.get("coordinator") else None)
                    continue
            if leased and ticket["lease"] is None and "lease_seen" not in state:
                state["lease_seen"] = int(now)
                save(terminal, state)
            if live:
                state = follow_pane(terminal, dispatch, number, state)
                if terminal not in holds and (rebuilt := card_hold(ticket, title, show, host)):
                    with fleet_seat.edit_holds(holds_path) as edit:
                        holds[terminal] = edit.setdefault(terminal, rebuilt)
                    actions.append({"issue": number, "dispatch": dispatch, "hold restored": rebuilt["label"]})
            hold = (holds.get(terminal) or {}).get("account")
            if hold and state.get("account") != hold:
                state["account"] = hold
                save(terminal, state)
            report = failure_of(show)
            reported = isinstance(report, dict) and report.get("provenance") == "worker_report"
            stopped = (show.get("worker") or {}).get("state") == "stopped"
            verdict = watch_liveness(show)
            exited = verdict == "exited" if leased else worker_exited(show)
            pending = state.get("pending")
            if leased and ticket["stage"] == "Needs you" and not state.get("prompt"):
                continue
            if leased and pending and not pending.get("starting") and pending["crash"]:
                # The attempt can recover while the picker waits for a seat.
                state.pop("pending")
                if not expired(ticket, state) or not (exited or unverifiable_terminal_present(w, show) is False):
                    state.pop("fresh_task", None)
                save(terminal, state)
                pending = None
            # A limit restart waiting for a seat stops the worker only if the limit is still on screen.
            if pending and (pending.get("starting") or (not leased and not (
                    live and pending["why"].startswith("usage limit")))):
                restart(w, show, state, pending["why"], pending.get("crash", False))
                continue
            if not live:
                checkpoint = reported and report.get("outcome") == "failed" and report.get("reportPath")
                if (reported and (state.get("handoff") or checkpoint)) or (leased and ticket["stage"] == "Handed off"):
                    detail = " ".join(report.get(key) or "" for key in ("subject", "body")) if reported else ""
                    limit = USAGE_REPORT.search(detail)
                    reason = state.get("handoff_reason") or (limit[0] if limit else None)
                    why = CHECKPOINT_HANDOFF
                    if leased and pending and pending["why"].startswith("usage limit"):
                        why = pending["why"]
                    elif state.get("handoff") or limit:
                        why = f"handed off at a usage limit ({reason or 'window unknown'})"
                    restart(w, show, state, why, False, fresh_handoff=unwatched)
                    continue
                if w["dispatchStatus"] != "failed" or reported or (stopped and not leased):
                    restore_prompt(ticket, state, title)  # answered, then finished before this tick
                    # Finished, reported or stopped; an unconfirmed restore, resume note or card target is kept.
                    keep = state.get("coordinator") or state.get("note") or state.get("card")
                    save(terminal, state if keep else None)
                    continue
                if not leased:
                    exited = True
            if leased and (exited or verdict == "unverifiable"):
                if not expired(ticket, state):
                    continue
                present = unverifiable_terminal_present(w, show)
                if exited or present is False:
                    restart(w, show, state, "its agent exited" if exited else "its terminal is missing", True)
                elif present:
                    lease_attention(w, show, ticket, terminal, state, "worker liveness unverifiable")
                continue
            if leased and not live:
                continue
            if exited:
                if not state.get("relaunched"):
                    restart(w, show, state, "its agent exited", True)
                elif not state.get("escalated"):
                    if not worker_exited(current_watch(w, show, ticket)):
                        continue
                    escalate(number, "worker crashed again", f"Dispatch {dispatch} exited after its relaunch.")
                    stage(ticket, "Needs you")
                    state["escalated"] = "crash"
                    save(terminal, state)
                    actions.append({"issue": number, "dispatch": dispatch, "reported": "crashed again"})
                continue
            term = show.get("terminal") or {}
            wait = (show.get("observation") or {}).get("agentWait") or term.get("agentWait")
            launch = (((show.get("worker") or {}).get("startOptions") or {}).get("launch") or {}).get("effective") or {}
            tail = []
            if not leased or terminal.startswith("term_"):
                try:
                    tail = watch_host_call(host, "terminal", "read", "--terminal", terminal, "--screen")["terminal"]["tail"]
                except (OrcaError, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
                    if not leased:
                        raise
                    errors.append({"dispatch": dispatch, "screen unavailable": str(error)})
            hooks = codex_prompt(tail)
            prompt = wait or (hooks if hooks and hooks.lower().lstrip().startswith("hooks need review") else None)
            hit = screen_limit(tail, launch)
            if pending and not hit:
                stage(ticket, phase(ticket, state, title))
                for key in ("pending", "previous_stage"):
                    state.pop(key, None)
                save(terminal, state)
                actions.append({"issue": number, "dispatch": dispatch, "recovered": pending["why"]})
            if not prompt and state.get("prompt"):
                restore_prompt(ticket, state, title)
                save(terminal, state)
            if hit:
                actions.append({"issue": number, "dispatch": dispatch, "limit": hit})
                restart(w, show, state, f"usage limit ({hit})", False)
            elif prompt:
                key = json.dumps(prompt, ensure_ascii=False, sort_keys=True)
                if state.get("prompt") != key:
                    fresh = current_watch(w, show, ticket)
                    fresh_wait = (fresh.get("observation") or {}).get("agentWait") or (fresh.get("terminal") or {}).get("agentWait")
                    if wait and fresh_wait != wait:
                        continue
                    if not wait and codex_prompt(watch_host_call(
                            host, "terminal", "read", "--terminal", terminal, "--screen")["terminal"]["tail"]) != hooks:
                        continue
                    escalate(number, "permission prompt", f"Dispatch {dispatch} is waiting on: {key}")
                    state.setdefault("prompt_stage", phase(ticket, state, title))
                    stage(ticket, "Needs you")
                    state["prompt"] = key
                    save(terminal, state)
                    actions.append({"issue": number, "dispatch": dispatch, "forwarded": prompt})
            elif (near := next((line.strip() for line in tail if NEAR_LIMIT.match(line)), None) or due.get((host, terminal))):
                if not state.get("handoff"):
                    request = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{run}/{dispatch}/usage-handoff"))
                    if leased:
                        if watch_liveness(current_watch(w, show, ticket)) != "live":
                            continue
                        near = state.setdefault("handoff_reason", near)
                        save(terminal, state)
                    runtime("orchestration", "send", *actor, "--to", "dispatch:" + dispatch,
                            *(("--type", "question", "--retry-request", request) if leased else ()),
                            "--subject", f"#{number}: hand off now" if number else "hand off now",
                            "--body", HANDOFF.format(why=near))
                    state.update(handoff=int(now), handoff_reason=near, previous_stage=phase(ticket, state, title))
                    stage(ticket, "Handed off")
                    save(terminal, state)
                    actions.append({"issue": number, "dispatch": dispatch, "handoff": near})
            elif leased:
                if verdict != "live" or not expired(ticket, state, after_nudge=True):
                    continue
                if state.get("lease_nudge"):
                    lease_attention(w, show, ticket, terminal, state, "worker Lease expired after nudge")
                    continue
                if watch_liveness(current_watch(w, show, ticket)) != "live":
                    continue
                runtime("orchestration", "send", *actor, "--to", "dispatch:" + dispatch, "--type", "question",
                        "--subject", f"#{number}: still working?", "--body", LEASE_NUDGE,
                        "--retry-request", str(uuid.uuid5(uuid.NAMESPACE_URL, f"{run}/{dispatch}/lease-nudge")))
                state["lease_nudge"] = int(now)
                save(terminal, state)
                actions.append({"issue": number, "dispatch": dispatch, "nudged": "Lease expired"})
            else:
                digest = hashlib.sha256("\n".join(tail).encode()).hexdigest()
                if state.get("screen") != digest:
                    state.update(screen=digest, since=int(now))
                    save(terminal, state)
                elif now - state["since"] >= QUIET_MINUTES * 60 and state.get("escalated") != "silent":
                    if not state.get("nudged"):
                        runtime("orchestration", "send", *actor, "--to", "dispatch:" + dispatch,
                                "--subject", f"#{number}: still working?" if number else "still working?",
                                "--body", NUDGE.format(minutes=QUIET_MINUTES))
                        state.update(nudged=True, since=int(now))
                        actions.append({"issue": number, "dispatch": dispatch, "nudged": QUIET_MINUTES})
                    else:
                        escalate(number, "silent worker",
                                 f"Dispatch {dispatch} showed the same screen for {QUIET_MINUTES} minutes after a nudge.")
                        state["escalated"] = "silent"
                        actions.append({"issue": number, "dispatch": dispatch, "reported": "silent after nudge"})
                    save(terminal, state)
        except (OrcaError, OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as e:
            errors.append({"dispatch": dispatch, "error": str(e)})


def failure_of(show):
    """The Dispatch's lastFailure: a worker report's fields as a dict, else Orca's string (such as "stopped")."""
    failure = show["dispatch"].get("lastFailure") or ""
    try:
        return json.loads(failure) if failure.startswith("{") else failure
    except ValueError:
        return failure


def worker_exited(show):
    return (show["projection"]["liveness"]["verdict"] == "exited"
            or (show.get("observation") or {}).get("status") == "exited")


def watch_liveness(show):
    return ((show.get("projection") or {}).get("liveness") or {}).get("verdict")


def watch_workers(args):
    import fcntl
    state = Path.home() / ".local/state/dev-auto"
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (state / "fill.lock").open("a+") as lock, sqlite3.connect(state / "starts.sqlite") as db:
        fcntl.flock(lock, fcntl.LOCK_EX)
        watch_tick(args, db)


FULL_RUN_REPO = "julianthant/hr-relay"
FULL_RUN_WORKFLOW = "full.yml"
FULL_RUN_BRANCH = "development"
FULL_RUN_SECONDS = 20 * 60
FULL_RUN_STAMP = SNAPSHOT.with_name("full-run.json")


def full_run_tick(now=None):
    """Dispatch the development full run at most every 20 minutes; the workflow decides whether it is needed."""
    now = time.time() if now is None else now
    last = read_stamp().get("at", 0)
    if now - last < FULL_RUN_SECONDS:
        log("full-run", "skipped: dispatched within 20 minutes")
        return
    runs = github_state("runs", repo="hr-relay", workflow=FULL_RUN_WORKFLOW, branch=FULL_RUN_BRANCH)
    if any(r.get("status") in ("queued", "in_progress", "waiting", "requested", "pending") for r in runs):
        log("full-run", "skipped: a full run is already queued or running")
        return
    out = command("gh", "workflow", "run", FULL_RUN_WORKFLOW, "-R", FULL_RUN_REPO, "--ref", FULL_RUN_BRANCH) or ""
    # gh prints the created run's URL when GitHub returns it; signal_tick watches only runs it recorded.
    # Runs still waiting for a signal survive the next dispatch.
    stamp = {"at": now, "pending": read_stamp().get("pending", [])}
    if m := re.search(r"/actions/runs/(\d+)", out):
        stamp["pending"].append({"run": int(m[1])})
    write_stamp(stamp)
    log("full-run", f"dispatched {FULL_RUN_WORKFLOW} on {FULL_RUN_BRANCH}" + (f" as run {m[1]}" if m else ""))


def read_stamp():
    try:
        stamp = json.loads(FULL_RUN_STAMP.read_text())
    except (OSError, ValueError):
        return {}
    return stamp if isinstance(stamp, dict) else {}


def write_stamp(stamp):
    FULL_RUN_STAMP.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = FULL_RUN_STAMP.with_suffix(".tmp")
    tmp.write_text(json.dumps(stamp))
    tmp.replace(FULL_RUN_STAMP)


def signal_tick(opts, checkout):
    """Start one signal worker per dispatched full run whose own attempt concluded failure."""
    stamp = read_stamp()
    failures = []
    for entry in list(stamp.get("pending", [])):
        run_id = entry["run"]
        title = f"signal {run_id} attempt 1"
        saved_title = entry.get("task_title")
        try:
            if saved_title or entry.get("starting"):
                _, run = supervisor(opts)
                try:
                    reply = runtime("orchestration", "task-list", "--run", run, "--full")
                except AttributeError as e:
                    raise OrcaError("malformed signal task-list envelope") from e
                tasks = reply.get("tasks") if isinstance(reply, dict) and not reply.get("truncated") else None
                if not isinstance(tasks, list) or not all(
                        isinstance(task, dict) and isinstance(task.get("task_title"), str) for task in tasks):
                    raise OrcaError("malformed or incomplete signal task-list reply")
                reconciled_title = saved_title or title
                if any(task["task_title"] == reconciled_title for task in tasks):
                    log("signal", {"run": run_id, "adopted": reconciled_title})
                    stamp["pending"].remove(entry)
                    write_stamp(stamp)
                    continue
                if entry.get("starting"):
                    raise OrcaError(f"signal start unconfirmed for {reconciled_title}")

            # signal_run writes the entry before seat.start and keeps the title on a definitive refusal.
            entry["task_title"] = title
            refused = False
            try:
                finished = signal_run(opts, checkout, stamp, entry)
            except (StartNotApplied, fleet_seat.NoSeat):
                refused = True
                raise
            finally:
                if not refused and not entry.get("starting"):
                    if saved_title:
                        entry["task_title"] = saved_title
                    else:
                        del entry["task_title"]
            if finished:
                stamp["pending"].remove(entry)
                write_stamp(stamp)
        except (OrcaError, OSError, ValueError, KeyError, subprocess.SubprocessError, fleet_seat.NoSeat) as e:
            # One run's lookup or start failure stays pending without holding back the runs after it.
            log("signal", {"run": run_id, "reason": str(e)})
            failures.append(run_id)
    if failures:
        raise OrcaError(f"signal pending for runs {failures}")


def signal_run(opts, checkout, stamp, entry):
    """True when the run needs nothing more: green, or its signal worker started."""
    run_id = entry["run"]
    title = f"signal {run_id} attempt 1"
    if entry.get("starting"):
        _, run = supervisor(opts)
        # An earlier start had no clean receipt; its Task title says whether it took effect.
        tasks = runtime("orchestration", "task-list", "--run", run, "--full")["tasks"]
        if any(t.get("task_title") == title for t in tasks):
            log("signal", {"run": run_id, "adopted": title})
            return True
    # The dispatch is attempt 1; a manual rerun adds attempts under the same id. Read GitHub directly:
    # the roadmap drops an on-demand lookup unread for longer than the sweep interval.
    attempt = json.loads(command("gh", "api", f"repos/{FULL_RUN_REPO}/actions/runs/{run_id}/attempts/1"))
    if attempt.get("status") != "completed":
        return False
    if attempt.get("conclusion") != "failure":
        return True
    route = tuple(fleet_seat.LIM["chains"]["loop_worker"][0].split("/"))
    url = f"https://github.com/{FULL_RUN_REPO}/actions/runs/{run_id}/attempts/1"
    spec = (f"/goal Group the failures of red full run {run_id} attempt 1 in {FULL_RUN_REPO} into one Bug per root cause. "
            f"Load the signal skill and follow it for run {run_id} attempt 1 in {FULL_RUN_REPO} ({url}). "
            "Change no repository files; finish with worker_done listing the Bugs you filed or commented on.")
    actor, _ = supervisor(opts)
    entry["starting"] = True
    write_stamp(stamp)
    try:
        receipt = fleet_seat.start(
            fleet_seat.account_usage.load_config(), "research", None, "local", route, runtime=runtime,
            candidates=fleet_seat.routes_for("loop_worker", route),
            worker_args=[*actor, "--task-title", title, "--spec", spec, "--worktree", "path:" + str(checkout)])
    except (StartNotApplied, fleet_seat.NoSeat):
        entry.pop("starting")  # nothing started: the next sweep may start afresh
        write_stamp(stamp)
        raise
    log("signal", {"run": run_id, "dispatch": receipt["dispatch"], "route": receipt["route"]})
    return True


RETRO_SECONDS = 7 * 24 * 3600
RETRO_STAMP = SNAPSHOT.with_name("retro.json")


def retro_tick(opts, checkout, now=None):
    """Start one retro worker a week on the loop_worker chain."""
    now = time.time() if now is None else now
    try:
        saved = json.loads(RETRO_STAMP.read_text())
    except (OSError, ValueError):
        saved = {}
    saved = saved if isinstance(saved, dict) else {}
    last = saved.get("at", 0)
    if now - last < RETRO_SECONDS:
        log("retro", "skipped: started within 7 days")
        return
    date = time.strftime("%Y-%m-%d", time.gmtime(now))
    route = tuple(fleet_seat.LIM["chains"]["loop_worker"][0].split("/"))
    try:
        cfg = fleet_seat.account_usage.load_config()
    except (Exception, SystemExit) as e:  # load_config exits on a bad account row; keep any failure inside this phase
        raise OrcaError(f"retro account config: {e}") from None
    previous = saved.get("issue")
    spec = (f"/goal Post the retro proposals issue for the week ending {date}. Load the retro skill and follow it. "
            + (f"The previous retro issue is julianthant/dot-agents#{previous}. " if isinstance(previous, int)
               else "There is no previous retro issue. ")
            + f"Record the new issue's number in {RETRO_STAMP}. "
            "Change no repository files; finish with worker_done naming the proposals issue and the tickets you filed.")
    actor, _ = supervisor(opts)

    def stamp(at):
        RETRO_STAMP.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = RETRO_STAMP.with_suffix(".tmp")
        tmp.write_text(json.dumps({**saved, "at": at}))
        tmp.replace(RETRO_STAMP)

    # Stamped once a launch may happen: a start with no clean receipt waits a week rather than risk a second worker.
    stamp(now)
    try:
        receipt = fleet_seat.start(
            cfg, "research", None, "local", route, runtime=runtime,
            candidates=fleet_seat.routes_for("loop_worker", route),
            worker_args=[*actor, "--task-title", f"retro {date}", "--spec", spec, "--worktree", "path:" + str(checkout)])
    except (StartNotApplied, fleet_seat.NoSeat):
        stamp(last)  # nothing started: the next sweep may start afresh
        raise
    log("retro", {"dispatch": receipt["dispatch"], "route": receipt["route"]})


@contextmanager
def run_bind_lock(state):
    import fcntl

    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (state / "run-bind.lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def bind_run(run):
    with run_bind_lock(SNAPSHOT.parent):
        runtime("orchestration", "run-use", "--id", run)
    log("bound Run", run)


def scheduled_supervisor(opts, path, checkout):
    require_pane_less(opts.run)
    saved = json.loads(path.read_text()) if path.exists() else {}
    if saved.get("run") != opts.run:
        saved = {}
    fallback = saved.get("anchor") or opts.anchor

    def store(pending=False):
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"run": opts.run, "anchor": fallback, "pending": pending}))
        tmp.replace(path)

    owner = run_coordinator(opts.run)
    handles = supervisor_terminals()
    if owner not in handles:
        if owner and not owner.startswith("term_"):
            raise OrcaError(f"cannot verify whether the configured Run's coordinator is absent: {owner}")
        if fallback not in handles or not saved:
            result = runtime("terminal", "create", "--worktree", f"path:{checkout.resolve()}",
                             "--title", "dev-auto supervisor")
            fallback = result["terminal"]["handle"]
            store(pending=True)
        # Orca's run-use is unconditional. Serialize the last owner check and bind with bind-run.
        with run_bind_lock(path.parent):
            observed = run_coordinator(opts.run)
            if observed in supervisor_terminals():
                owner = observed
            elif observed != owner:
                raise OrcaError("configured Run changed coordinator during supervisor recovery")
            else:
                try:
                    runtime("orchestration", "run-use", "--id", opts.run, "--from", fallback)
                except (OrcaError, OSError, ValueError, subprocess.TimeoutExpired):
                    owner = run_coordinator(opts.run)
                    if owner == fallback or owner not in supervisor_terminals():
                        raise
                else:
                    owner = run_coordinator(opts.run)
                    if owner == fallback:
                        log("adopt", {"run": opts.run, "anchor": fallback})
                    elif owner not in supervisor_terminals():
                        raise OrcaError("no live coordinator after supervisor recovery")
    opts.anchor = owner
    if owner == fallback and (saved.get("anchor") != fallback or saved.get("pending")):
        store()

    tmp = path.with_name("run.tmp")
    tmp.write_text(json.dumps({"run": opts.run}))
    tmp.replace(path.with_name("run.json"))


def scheduled_tick(args):
    import fcntl

    state = SNAPSHOT.parent
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (state / "fill.lock").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("scheduled", "another tick is active")
            return 0

        started = datetime.datetime.now(datetime.timezone.utc).isoformat()
        status = {"lastRun": started, "errors": []}
        log("tick start", started)

        def step(phase, action, *params):
            log("phase start", phase)
            scope = SCHEDULED_RUN.set(args.run)
            try:
                action(*params)
            except Exception as e:
                # CLI diagnostics can name accounts, panes and local paths. Keep them in the local log.
                status["errors"].append({"phase": phase, "error": type(e).__name__})
                log("tick error", {"phase": phase, "reason": str(e)})
                return False
            finally:
                SCHEDULED_RUN.reset(scope)
            return True

        opts = argparse.Namespace(anchor=args.anchor, run=args.run, issue=None, holds=None, coder=None, scheduled=True,
                                  dry_run=False, repo_path=None, workers=WorkerInventory(args.run))
        # The existing Run and state contain the dispatches, holds and card reservations to adopt.
        if step("adopt", scheduled_supervisor, opts, state / "anchor.json", args.repo_paths[0]):
            def advance():
                with sqlite3.connect(state / "starts.sqlite") as db:
                    step("watch", watch_tick, opts, db)
                    step("review", review_tick, opts, db)
                    for phase, action in (("close", close_tick), ("fill", fill_tick)):
                        for repo in args.repo_paths:
                            opts.repo_path = repo
                            step(phase, action, opts, db)
            step("state", advance)
            step("signal", signal_tick, opts, args.repo_paths[0])
            step("full-run", full_run_tick)
            step("retro", retro_tick, opts, args.repo_paths[0])

        path = state / "tick.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(status))
        tmp.replace(path)
        log("tick end", {**status, "finishedAt": datetime.datetime.now(datetime.timezone.utc).isoformat()})
        return int(bool(status["errors"]))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    scheduled = sub.add_parser("scheduled", help="adopt and advance the existing fleet from launchd")
    scheduled.add_argument("--anchor", help="initial anchor for an existing launchd configuration")
    scheduled.add_argument("--run", required=True)
    scheduled.add_argument("--repo-path", dest="repo_paths", type=Path, action="append", required=True)
    bind = sub.add_parser("bind-run", help="bind the Run from this orchestrator terminal")
    bind.add_argument("--run", required=True)
    s = sub.add_parser("start")
    s.add_argument("--repo", required=True)
    s.add_argument("--state", required=True)
    sub.add_parser("resume").add_argument("--state", required=True)
    f = sub.add_parser("fill")
    f.add_argument("--dry-run", action="store_true")
    f.add_argument("--repo-path", type=Path, help="registered target repository checkout")
    f.add_argument("--release", type=int, help="delete one ticket's claim ref after inspecting its Task, then exit")
    f.add_argument("--issue", type=int, help="restrict the tick to one issue")
    f.add_argument("--holds", type=Path, help="existing fleet picker's holds.json when testing from a worktree")
    f.add_argument("--anchor", help="pane-less supervisor anchor from #549")
    f.add_argument("--run", help="Run already bound to that anchor")
    r = sub.add_parser("review", help="advance coder reports and review verdicts in the coordinating Run")
    r.add_argument("--issue", type=int, help="restrict review to this ticket")
    r.add_argument("--release", type=int, help="release one inspected pending review in the owning Run, then exit")
    r.add_argument("--coder", help="initial coder Dispatch for a manually started ticket")
    r.add_argument("--anchor", help="pane-less supervisor anchor")
    r.add_argument("--run", help="Run already bound to the anchor")
    c = sub.add_parser("close", help="release the coordinating Run's workers for closed issues",
                       description="Clean up closed issues and report blocked cleanup to the coordinator that owns the Run.")
    c.add_argument("--repo-path", type=Path, required=True, help="registered repository root checkout")
    c.add_argument("--issue", type=int, help="restrict cleanup to one ticket")
    c.add_argument("--holds", type=Path, help="existing fleet picker's holds.json")
    c.add_argument("--anchor", help="pane-less supervisor anchor")
    c.add_argument("--run", help="Run already bound to the anchor")
    w = sub.add_parser("watch", help="hand off, relaunch, nudge or report the coordinating Run's live workers",
                       description="Check every live worker once and report what needs the coordinator that owns the Run.")
    w.add_argument("--holds", type=Path, help="existing fleet picker's holds.json")
    w.add_argument("--anchor", help="pane-less supervisor anchor")
    w.add_argument("--run", help="Run already bound to the anchor")
    args = ap.parse_args(argv)
    if args.cmd == "scheduled":
        return scheduled_tick(args)
    if args.cmd == "bind-run":
        try:
            bind_run(args.run)
        except (OrcaError, OSError, ValueError, subprocess.TimeoutExpired) as e:
            ap.exit(1, f"bind-run: {e}\n")
        return 0
    if args.cmd == "watch":
        try:
            return watch_workers(args)
        except (OSError, OrcaError, ValueError, KeyError, sqlite3.Error, subprocess.TimeoutExpired) as e:
            ap.exit(1, f"watch: {e}\n")
    if args.cmd == "close":
        if args.issue is not None and args.issue <= 0:
            c.error("--issue requires a positive issue number")
        try:
            return close(args)
        except (OSError, OrcaError, ValueError, KeyError, sqlite3.Error, subprocess.TimeoutExpired) as e:
            ap.exit(1, f"close: {e}\n")
    if args.cmd == "review":
        if args.release is not None and (args.release <= 0 or args.issue is not None or args.coder):
            r.error("--release requires a positive issue number and cannot combine with --issue or --coder")
        if args.coder and not args.issue:
            r.error("--coder requires --issue")
        try:
            return review(args)
        except (OSError, OrcaError, ValueError, sqlite3.Error, subprocess.TimeoutExpired) as e:
            ap.exit(1, f"review: {e}\n")
    if args.cmd == "fill":
        if not args.repo_path:
            f.error("fill requires --repo-path")
        if args.release is not None and (args.release <= 0 or args.dry_run or args.issue is not None):
            f.error("--release requires a positive issue number and cannot combine with --issue or --dry-run")
        try:
            fill(args)
            return 0
        except (OSError, OrcaError, ValueError, subprocess.TimeoutExpired) as e:
            ap.exit(1, f"fill: {e}\n")
    start(args.repo, args.state) if args.cmd == "start" else resume(args.state)


if __name__ == "__main__":
    sys.exit(main())
