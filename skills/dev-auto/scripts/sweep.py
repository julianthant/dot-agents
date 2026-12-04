"""Run the scheduled fleet sweep or bind its existing Run from an orchestrator terminal."""

from pathlib import Path
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from contextvars import ContextVar
import datetime
from functools import cached_property, partial
import hashlib
import inspect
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


class OrcaError(RuntimeError):
    pass


class UncertainReview(OrcaError):
    pass


class RouteError(OrcaError):
    """The ticket's own Coder or Reviewer line is unusable; no other ticket is affected."""


def limited(tail):
    """The screen's newest limit line, unless output follows it."""
    hit = None
    for line in tail:
        if LIMIT.match(line):
            hit = line.strip()
        elif hit and line.lstrip().startswith(OUTPUT) and not LIMIT_STATUS.match(line.lstrip()):
            hit = None
    return hit


# A release that proves the worker's terminal is closed; anything else may leave it live.
RELEASED = ("released", "already_released")


def log(step, value):
    print(f"{step:<12} {json.dumps(value, ensure_ascii=False)}", flush=True)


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
    step:fieldValueByName(name:"Step"){... on ProjectV2ItemFieldTextValue{text}}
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
SCHEDULE_STATUS = "tick.json"
CLOSED_FULL_SECONDS = 600
CLOSED_KEPT = 400
CLOSED_DELTA_PAGES = 2
# The Project's id and its field and option ids are stable; field-list alone costs about 100 GraphQL points.
PROJECT_CACHE = SNAPSHOT.with_name("project.json")


class StartNotApplied(OrcaError):
    pass


class RunSenderFenced(OrcaError):
    pass


SCHEDULED_RUN = ContextVar("scheduled_run", default=None)
RUN_SENDER_MUTATIONS = {"send", "task-create", "task-update", "worker-start"}


def command(*args, update_snapshot=True):
    result = subprocess.run(args, capture_output=True, text=True, timeout=900 if "worker-start" in args else 90)
    if args[:3] == ("gh", "project", "item-edit"):
        if not result.returncode or (result.stderr or result.stdout).strip() in (
                "error: no changes to make", "no changes to make"):
            if update_snapshot:
                write_through(args)
            return result.stdout
        if update_snapshot:
            stale_snapshot()
        PROJECT_CACHE.unlink(missing_ok=True)  # a failed edit may mean renamed ids: refetch them next time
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
        subcommand = " ".join(args[:3] if args[1] == "orchestration" else args[:2])
        raise OrcaError(f"{subcommand} failed: {(result.stderr or result.stdout).strip()[:500]}")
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


def issue_page(state, since=None, cursor=None, *, query=None):
    order = ",orderBy:{field:UPDATED_AT,direction:DESC}" if state == "CLOSED" else ""
    fields = ISSUES_QUERY % order
    args = ["-f", "states=" + state]
    args += ["-f", "since=" + since] if since else []
    args += ["-f", "endCursor=" + cursor] if cursor else []
    data = (query(fields, *args) if query else
            json.loads(command("gh", "api", "graphql", "-f", "query=" + fields, *args))["data"])
    return data["repository"]["issues"]


def issue_nodes(state, since=None, limit=None, *, query=None):
    out, cursor = [], None
    while limit is None or len(out) < limit:
        page = issue_page(state, since, cursor, query=query)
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
        # Closed issues change only when updated, so read the recent ones and rebuild the full list every ten minutes.
        closed = {i["number"]: i for i in old.get("closed", [])}
        # A few delta pages per refresh keep every refresh short; a longer list continues from its cursor next time.
        # With no snapshot yet, the delta looks back one rebuild period and rebuild_closed fills in the rest.
        read = old.get("read", now - CLOSED_FULL_SECONDS)
        delta = old.get("closed_delta") or {"since": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(read - 120)),
                                            "cursor": None, "started": now}
        for _ in range(CLOSED_DELTA_PAGES):
            page = issue_page("CLOSED", delta["since"], delta["cursor"], query=query)
            closed.update((i["number"], i) for i in page["nodes"])
            delta = {**delta, "cursor": page["pageInfo"]["endCursor"] if page["pageInfo"]["hasNextPage"] else None}
            if not delta["cursor"]:
                break
        read, delta = (read, delta) if delta["cursor"] else (delta["started"], None)
        numbers = {i["number"] for i in opened}
        closed = sorted((i for n, i in closed.items() if n not in numbers), key=lambda i: i["updatedAt"], reverse=True)
        new = {"fetched": time.time(), "read": read, "closed_full": old.get("closed_full", 0), "open": opened,
               "closed": closed[:CLOSED_KEPT], **({"closed_scan": old["closed_scan"]} if "closed_scan" in old else {}),
               **({"closed_delta": delta} if delta else {})}
        tmp = SNAPSHOT.with_suffix(".tmp")
        tmp.write_text(json.dumps(new))
        tmp.replace(SNAPSHOT)
        return new


def rebuild_closed(query=None):
    """Read one page of the ten-minute closed-issue rebuild into the snapshot, after a refresh has published it.
    The rebuild is optional: a refused or failed page keeps its cursor for the next call. Returns the new snapshot."""
    try:
        old = json.loads(SNAPSHOT.read_text())
    except (OSError, ValueError):
        return None
    now = time.time()
    scan = old.get("closed_scan")
    if scan is None:
        if 0 <= now - old.get("closed_full", 0) < CLOSED_FULL_SECONDS:
            return None
        scan = {"since": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 120)), "cursor": None, "rows": []}
    try:
        page = issue_page("CLOSED", cursor=scan["cursor"], query=query)
    except (github_poller.Unavailable, OrcaError, ValueError, KeyError, OSError, subprocess.SubprocessError):
        return None
    rows = scan["rows"] + page["nodes"]

    def change(snap):
        if page["pageInfo"]["hasNextPage"] and len(rows) < CLOSED_KEPT:
            return {**snap, "closed_scan": {**scan, "cursor": page["pageInfo"]["endCursor"], "rows": rows}}
        # Swap in the full list, keeping rows the refreshes updated since the rebuild began.
        closed = {i["number"]: i for i in rows}
        closed.update((i["number"], i) for i in snap["closed"] if i["updatedAt"] >= scan["since"])
        numbers = {i["number"] for i in snap["open"]}
        closed = sorted((i for n, i in closed.items() if n not in numbers), key=lambda i: i["updatedAt"], reverse=True)
        return {**{k: v for k, v in snap.items() if k != "closed_scan"}, "closed": closed[:CLOSED_KEPT], "closed_full": now}

    edit_snapshot(change)
    return json.loads(SNAPSHOT.read_text())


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


CARD_KEYS = {"Status": "status", "Agent": "agent", "Agent state": "stage", "Area": "area", "Lease": "lease", "Step": "step"}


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


def project_card_editor(issue_repo):
    # Native dot-agents cards come from agent-issues, outside the HR Relay snapshot.
    return partial(command, update_snapshot=False) if issue_repo == "dot-agents" else command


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
        elif target := re.search(r"\bPR into\s+`?(?:origin/)?([\w./-]+)", branch_section, re.I):
            base = "origin/" + target[1].rstrip(".")
        elif "development" in branch_section and "feature/" not in branch_section:
            base = "origin/development"
        else:
            base = "origin/feature/" + branch.split("/")[1] if branch else None
        blockers = [b["number"] for b in nodes(i["blockedBy"]) if b["state"] == "OPEN"]
        result.append({
            "number": i["number"], "title": i["title"], "item": card.get("id"), "body": body,
            "agent": (card.get("agent") or {}).get("text"), "stage": stage,
            "step": (card.get("step") or {}).get("text"),
            "status": (card.get("status") or {}).get("name"), "kind": (i["issueType"] or {}).get("name"),
            "assigned": bool(i["assignees"]["totalCount"] or (card.get("agent") or {}).get("text")),
            "busy": bool(i["closedByPullRequestsReferences"]["totalCount"] or stage not in (None, "Queued")),
            "later": (i["milestone"] or {}).get("title", "").lower() == "later"
                     or any(label["name"].lower() == "later" for label in nodes(i["labels"])),
            "blocked": bool(i["subIssues"]["totalCount"] or blockers), "blockers": blockers,
            "score": sum(b["state"] == "OPEN" for b in nodes(i["blocking"])),
            "route": coder_route(body), "paths": [] if research else owned_paths(body), "branch": branch,
            "base": base, "research": research, "area": (card.get("area") or {}).get("name"),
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


CEILINGS = "tests/architecture/tooling/helpers/source-size-ceilings.json"


def over_ceiling(repo_path, ref, paths, *, host="local"):
    """Owned files the repository's size guard lists at ref: the files over their ceiling (tickets skill, T3)."""
    git = lambda *a: checkout_git(host, repo_path, *a)
    if not paths or not git("ls-tree", "--name-only", ref, "--", CEILINGS).strip():
        return set()
    return {f for f in json.loads(git("show", f"{ref}:{CEILINGS}"))["files"] if overlap([f], paths)}


def fill_plan(tickets, seat, issue=None):
    """Plan a seat for each eligible ticket in priority order."""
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
        command("gh", "api", "-X", "POST", f"repos/{repo}/issues/{number}/comments", "-f", f"body={note}\n\n{marker}")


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
    if step := fields.get("Step"):
        edits.append([step["id"], None])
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
    edit = ("gh", "project", "item-edit", "--project-id", project, "--id", rec["item"], "--field-id")
    for field, value in fields[:3]:
        command(*edit, field, *(("--single-select-option-id", value) if value else ("--text", agent)))
    if fields[3:]:
        command(*edit, fields[3][0], "--text", "Starting research." if rec.get("research") else "Starting work on the ticket.")
    if repo := rec.get("repo"):
        if note := rec.get("fallback"):
            fleet_seat.comment_once(command, repo, number, note, rec["dispatch"])
        fleet_seat.clear_wait(repo, number, role)


def inventory(repo_path, issues, repo, emit=log, host="local", counts=None, *, closed=()):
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
                            if term.get("agentIdentity") and term["worktreeId"] not in closed and (
                                (term.get("branch") or "").removeprefix("refs/heads/").startswith("task/")
                                or (research and Path(term.get("worktreePath") or "").parent == research))})
    repo_issues = [t for t in issues if t["repo"] == repo]
    for tree in trees["worktrees"]:
        if tree["id"] in closed:
            continue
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


def checkout_git(host, path, *args):
    argv = ("git", "-C", str(path), *args)
    return command(*argv) if host == "local" else fleet_seat.account_usage.remote_output(host, path, argv)


def fetch_base(host, path, ticket):
    ref = "refs/heads/" + ticket["base"].removeprefix("origin/")
    checkout_git(host, path, "fetch", "--no-tags", "origin", ref + ":refs/remotes/" + ticket["base"])
    return ref


def base_sha(host, path, ticket):
    """Fetch the ticket's base on the execution host; refuse when its task branch already exists on origin."""
    ref = fetch_base(host, path, ticket)
    wanted = ["refs/heads/" + ticket["branch"]] if ticket["branch"] else []
    latest_refs = checkout_git(host, path, "ls-remote", "--heads", "origin", ref, *wanted)
    sha = checkout_git(host, path, "rev-parse", "--verify", ticket["base"]).strip()
    if latest_refs.split() != [sha, ref]:
        raise OrcaError(f"#{ticket['number']} base changed or task branch already exists on origin")
    return sha


def fill_tick(args, *, issues=None, heads=None, emit=log):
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

    if issues is None and getattr(args, "scheduled", False):
        issues = tickets(rows=github_state("issues", wait_for_fresh=60)["open"])
    everything = [dict(t) for t in (tickets() if issues is None else issues)]
    issues = mark_claimed([t for t in everything if t["repo"] == repo])
    cfg = fleet_seat.account_usage.load_config()
    wsl = "Juzzark-WSL"
    targets = {"local": cfg.get("local_target_tickets", float("inf"))}
    paths = {"local": repo_path}
    remote_target = cfg.get("hosts", {}).get(wsl, {}).get("target_tickets", 0)
    if remote_target > 0:
        targets[wsl] = remote_target

    def scan_host(host, items, counts):
        closed = getattr(args, "closed_worktrees", {}).get(host)
        options = {"closed": closed} if closed else {}
        return inventory(paths[host], items, repo, emit, host, counts, **options)

    def scan(items):
        counts = {}
        live = {"local": scan_host("local", items, counts)}
        if wsl in targets:
            try:
                if wsl not in paths:
                    paths[wsl] = Path(fleet_seat.account_usage.host_checkout(wsl, repo))
                live[wsl] = scan_host(wsl, items, counts)
            except (OSError, ValueError, OrcaError, subprocess.TimeoutExpired) as exc:
                emit("skip", {"host": wsl, "reason": str(exc)})
                del targets[wsl]
                paths.pop(wsl, None)
        return live, counts, time.time()

    snapshot = scan(issues)
    if getattr(args, "scheduled", False):
        for host, count in snapshot[1].items():
            target = targets[host]
            emit("ticket capacity", {"repo": repo, "host": host, "active": count,
                                     "target": None if target == float("inf") else target})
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
            launch(path, t, host, args, holds_path, held, reserved=reservations(holds_path, pending, snapshot, n))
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
                body = command("gh", "api", f"repos/{OWNER}/{repo}/issues/{n}", "--jq", '.body // ""')
                if branch := re.search(r"\btask/[\w-]+/[\w-]+", section(body, "Branch")):
                    release_stale(dict(number=n, branch=branch[0], repo=repo), held, native, ())
            except (OrcaError, OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as e:
                emit("pending", {"issue": n, "repo": repo, "reason": str(e)})

    refs = set(command("git", "-C", str(repo_path), "for-each-ref", "--format=%(refname:short)",
                       "refs/heads", "refs/remotes/origin").splitlines())
    repo_heads = (github_state("heads") if heads is None else heads)[repo]
    admitted = {}

    def ceiling_conflicts(ticket, items, host="local", sha=None):
        rivals = admitted | {t["number"]: t for t in items if t.get("live") or t["number"] in pending}
        rivals = [t for n, t in rivals.items() if n != ticket["number"] and overlap(t["paths"], ticket["paths"])]
        if not rivals:
            return []
        path = paths[host]
        try:
            if sha is None and not args.dry_run:
                fetch_base(host, path, ticket)
            big = over_ceiling(path, sha or ticket["base"], ticket["paths"], host=host)
        except (OrcaError, subprocess.SubprocessError) as e:
            return [f"owned file sizes unknown: {e}"]
        return [f"live #{t['number']} owns over-ceiling {f}" for t in rivals
                for f in sorted(big) if overlap([f], t["paths"])]

    for t in issues:
        t["skip"] = []
        if t["branch"] in refs or "origin/" + (t["branch"] or "") in refs or t["branch"] in repo_heads:
            t["skip"].append("task branch exists")
        if not t["base"] or t["base"].removeprefix("origin/") not in repo_heads:
            t["skip"].append("base missing on origin")
        elif not t.get("live") and not t["skip"]:
            t["skip"].extend(ceiling_conflicts(t, issues))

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
        candidates = fleet_seat.routes_for(role, ticket["route"], section(ticket.get("body", ""), "Tier"))
        for route in candidates:
            blocked = []
            for host, held in available.items():
                acct, _, why = fleet_seat.choose(cfg, (route,), host, now, holds=held)
                if acct:
                    return acct, route, reasons
                blocked.extend(reason.partition(": ")[2] for reason in why)
            reasons.append(f"{fleet_seat.route_text(route)}: " + ", ".join(dict.fromkeys(blocked)))
        return None, None, reasons

    count = 0
    decisions = {}
    for ticket, acct, reason in fill_plan(issues, seat, args.issue):
        route, n = ticket["route"], ticket["number"]
        decisions[n] = reason
        if reason:
            emit("skip", {"issue": n, "reason": reason})
            if reason == "no seat" and not args.dry_run and not ticket.get("research"):
                seat_wait(ticket, "coder", ticket["seat_reasons"], lambda: supervisor(args), snapshot[2])
            continue
        host = acct.get("host", "local")
        start = dict(issue=n, repo=repo, branch=ticket["branch"], base=ticket["base"], host=host,
                     agent=route[0], model=route[1], effort=route[2], advisor=route[3], account=acct["label"])
        if args.dry_run:
            emit("would start", start)
        if not args.dry_run:
            # Refresh GitHub, ownership and the picker immediately before committing to side effects.
            current = mark_claimed([t for t in tickets(fresh=True) if t["repo"] == repo])
            latest = scan(current)
            if host not in targets:
                decisions[n] = "host unavailable"
                continue
            candidate = next(fill_plan(current, lambda r, extra, **opts: seat(r, extra, latest, **opts),
                                       n), None)
            # A failed WSL usage refresh can hide its seat while the Mac can still take other tickets.
            if candidate and candidate[2] in ("no seat", "ticket target reached"):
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
            if conflicts := ceiling_conflicts(candidate[0], current, host, sha):
                decisions[n] = conflicts[0]
                emit("skip", {"issue": n, "reason": conflicts[0]})
                continue
            try:
                held = fleet_seat.claim(claim_git, "hr-relay", n, starter="tick", run=run, host=host)
            except fleet_seat.ClaimTaken as e:
                # Another starter holds the ticket, or admission refused it: start nothing, write nothing, send nothing.
                decisions[n] = str(e) if isinstance(e, fleet_seat.ClaimRefused) else "claimed"
                emit("skip", {"issue": n, "reason": str(e)})
                for note in getattr(e, "__notes__", ()):
                    emit("claim release pending", {"issue": n, "reason": note})
                continue
            claims[n] = held["sha"]
            pending[n] = held
            admitted[n] = candidate[0]
            emit("start", start)
            try:
                launch(paths[host], dict(candidate[0], sha=sha, overlap_note=overlap_note(ticket, current)),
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


def run_coordinator(run_id, *, read=None):
    run = (read or runtime)("orchestration", "run-show", "--id", run_id, "--full")["run"]
    if run["id"] != run_id:
        raise OrcaError("supervisor recovery returned a different Run")
    return run["coordinator_handle"]


def supervisor_terminals(*, read=None):
    listing = (read or runtime)("terminal", "list", "--limit", "10000")
    if listing["truncated"]:
        raise OrcaError("incomplete Orca terminal inventory for supervisor recovery")
    return {t["handle"] for t in listing["terminals"]}


def supervisor(args, *, read=None):
    if args.anchor or args.run:
        require_pane_less(args.run)
        if not args.anchor:
            raise OrcaError("an explicit supervisor anchor and Run are for a pane-less invocation only")
        owner = run_coordinator(args.run, read=read)
        if owner != args.anchor:
            if not getattr(args, "scheduled", False) or owner not in supervisor_terminals(read=read):
                raise OrcaError("supervisor anchor is not bound to the configured Run")
            args.anchor = owner
        return ["--from", args.anchor, "--run", args.run], args.run
    if not os.environ.get("ORCA_TERMINAL_HANDLE"):
        raise OrcaError("launch from the coordinating Run, or configure its launchd anchor and Run")
    current = (read or runtime)("orchestration", "run-current")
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


class Unclaimed(OrcaError):
    """A start failed before any worker-start was sent: the prepared worktree and Task are undone, the claim released."""


def launch(repo_path, t, host, args, holds_path, claim, reserved=()):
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
                f"{fleet_seat.role_prompt(route[0], 'worker')}\n"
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
               dispatch=started["dispatch"], terminal=started["terminal"])
    confirm_start(number, rec, actor)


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


def fleet_workers(run, *, include_remote=True, on=None, read=None):
    cursor = []
    seen = set()
    host_args = ("--on", on) if on else ("--include-remote",) if include_remote else ()
    while True:
        inventory = (read or runtime)("orchestration", "worker-list", "--run", run, *host_args,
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
    def __init__(self, run, *, read=None):
        self.run = run
        self.read = read

    @cached_property
    def _listing(self):
        try:
            return tuple(fleet_workers(self.run, read=self.read))
        except (OrcaError, OSError, KeyError, ValueError, subprocess.TimeoutExpired) as error:
            return error

    @property
    def rows(self):
        if isinstance(self._listing, Exception):
            raise self._listing
        return self._listing

    def invalidate(self):
        self.__dict__.pop("_listing", None)


def pass_workers(run, inventory, *, read=None):
    if inventory is None:
        return fleet_workers(run, read=read)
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
    transcript = read.get("transcript")
    messages = transcript.get("messages") if isinstance(transcript, dict) else None
    if not isinstance(messages, list):
        return None
    if any(not isinstance(message, dict) for message in messages):
        return None
    return any(m.get("role") in ("assistant", "reasoning", "tool") and m.get("blocks") for m in messages)


def startup_needs_you(number, rec, actor, prompt):
    notice = {"issue": number, "task": rec["task"], "dispatch": rec["dispatch"], "prompt": prompt}
    # Orca replays a send with the same request id, so a prompt is forwarded once however often fill sees it.
    runtime("orchestration", "send", *actor, "--to", "run:" + rec["run"], "--type", "status",
            "--subject", f"#{number} waiting for operator input", "--body", json.dumps(notice, ensure_ascii=False),
            "--retry-request", derived_request(rec, "notice:" + prompt))
    if rec.get("stage") != "Needs you":
        project, fields, (field, option) = project_fields()
        edit = ("gh", "project", "item-edit", "--project-id", project, "--id", rec["item"], "--field-id")
        command(*edit, field, "--single-select-option-id", option)
        if fields[3:]:
            command(*edit, fields[3][0], "--text", "Waiting for the operator to answer the worker's startup prompt.")
        rec["stage"] = "Needs you"
    post_overlap_note(number, rec)
    log("waiting for operator input", notice)


def confirm_start(number, rec, actor):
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
        record_hold(rec)
    grok = rec["route"][0] == "grok"
    if grok and dispatch.get("status") != "completed":
        turn = grok_turn_observed(dispatch_id, host)
        if turn is None:
            raise OrcaError(f"Grok turn evidence for Dispatch {dispatch_id} is unavailable")
        if not turn:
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
    return fill_tick(args, issues=issues, heads=heads, emit=emit)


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


CHECKPOINT_HANDOFF = "handed off with a checkpoint"
USAGE_REPORT = re.compile(r"\b(?:(?:usage|rate|5[- ]?hour|5h|weekly|session)\s+limit|quota (?:exhausted|exceeded))\b",
                          re.IGNORECASE)
CONTEXT_HANDOFF_REPORT = re.compile(
    r"\bcontext(?:[-\s]+(?:limit|handoff)|\s+(?:window|budget)(?:\s+is)?\s+(?:full|exhausted))\b",
    re.IGNORECASE)


def review_ci(ticket, sha):
    repo = f"{OWNER}/{ticket['repo']}"
    branch = ticket["branch"]
    workflow, event = github_poller.task_workflow(ticket["repo"])
    try:
        current = command("gh", "api", f"repos/{repo}/git/matching-refs/heads/{branch}", "--jq",
                          f'.[] | select(.ref == "refs/heads/{branch}") | .object.sha').strip()
    except (OrcaError, OSError, subprocess.TimeoutExpired):
        return None
    if current != sha:
        return None

    def result(run):
        status, conclusion = run.get("status"), run.get("conclusion")
        if status == "completed":
            if conclusion == "success":
                return True
            if conclusion in ("failure", "timed_out", "startup_failure"):
                return False
        if status in ("queued", "in_progress", "pending", "requested", "waiting"):
            return False
        return None

    # Check runs expose workflow IDs even when Actions hasn't indexed the SHA for filtered search.
    try:
        pages = json.loads(command("gh", "api", "--paginate", "--slurp",
                                   f"repos/{repo}/commits/{sha}/check-runs?filter=all&per_page=100"))
        url = re.compile(rf"https://github\.com/{re.escape(repo)}/actions/runs/(\d+)/job/\d+")
        ids = {int(match[1]) for page in pages for check in page["check_runs"] if check["head_sha"] == sha
               and (match := url.fullmatch(check.get("details_url") or ""))}
        for run_id in sorted(ids, reverse=True):
            run = json.loads(command("gh", "api", f"repos/{repo}/actions/runs/{run_id}"))
            if ((run.get("head_sha"), run.get("head_branch"), run.get("event")) == (sha, branch, event)
                    and github_poller.workflow_matches(run, workflow)):
                return result(run)
    except (OrcaError, OSError, subprocess.TimeoutExpired, ValueError, TypeError, KeyError):
        pass

    try:
        runs = json.loads(command("gh", "run", "list", "--repo", repo, "--branch", branch, "--commit", sha,
                                  "--workflow", workflow, "--event", event, "--limit", "1",
                                  "--json", "headSha,headBranch,status,conclusion"))
        if runs and (runs[0].get("headSha"), runs[0].get("headBranch")) == (sha, branch):
            return result(runs[0])
    except (OrcaError, OSError, subprocess.TimeoutExpired, ValueError, TypeError, KeyError):
        pass
    return None


SONNET_ADVISOR = ("claude", "claude-sonnet-5-5", "medium", "opus")


def ui_advisor_route(body, coder, reviewer, models):
    return (coder == reviewer == SONNET_ADVISOR
            and re.search(r"(?i)\bTier:\s*UI,?\s+multi-step\b", body)
            and fleet_seat.sonnet_only(models))


def review_seat(ticket, route, coder_models):
    body = ticket.get("body", "")
    ui_advisor = ui_advisor_route(body, ticket.get("route"), route, coder_models)
    if (route == ticket.get("route") == SONNET_ADVISOR and SONNET_ADVISOR[1] in coder_models
            and not re.search(r"(?i)\bTier:\s*UI,?\s+multi-step\b", body)):
        raise OrcaError("reviewer must use a different model from the coder")
    candidates = fleet_seat.routes_for("reviewer", route, section(body, "Tier"))
    return candidates, ui_advisor


def seat_wait(ticket, role, reasons, supervisor_for_wait, now):
    def notify(note, request):
        actor, run = supervisor_for_wait()
        runtime("orchestration", "send", *actor, "--to", "run:" + run, "--type", "status",
                "--subject", f"#{ticket['number']}: waiting for a {role} seat", "--body", note, "--retry-request", request)

    fleet_seat.wait_for_seat(command, issue_slug(ticket), ticket["number"], role, reasons, now, notify)


def review_card(ticket, stage, agent, step=None):
    def ids(meta):
        fields = meta["fields"]
        options = {o["name"]: o["id"] for o in fields["Agent state"]["options"]}
        return meta["id"], fields["Agent"]["id"], fields["Agent state"]["id"], options[stage], fields.get("Step")
    project, agent_field, stage_field, option, step_field = with_project(ids)
    edits = []
    if agent != ticket.get("agent"):
        edits.append((agent_field, "--text", agent))
    if stage != ticket.get("stage"):
        edits.append((stage_field, "--single-select-option-id", option))
    if step and step_field and step != ticket.get("step"):
        edits.append((step_field["id"], "--text", step))
    edit = project_card_editor(ticket.get("issue_repo"))
    for field, flag, value in edits:
        edit("gh", "project", "item-edit", "--project-id", project, "--id", ticket["item"],
             "--field-id", field, flag, value)


def recorded_coder_models(db, repo, issue):
    """Coder models observed on green requests, ordered by most recent observation last."""
    if not repo or not db.execute("SELECT 1 FROM sqlite_master WHERE name='review_coder_models'").fetchone():
        return []
    return list(dict.fromkeys(model for (model,) in db.execute(
        "SELECT model FROM review_coder_models WHERE repo=? AND issue=? ORDER BY rowid", (repo, issue)) if model))


def remember_coder_models(db, repo, issue, *observed):
    models = dict.fromkeys(model for model in observed if model)
    if repo and models:
        db.execute("CREATE TABLE IF NOT EXISTS review_coder_models (repo TEXT, issue INTEGER, model TEXT,"
                   " PRIMARY KEY(repo,issue,model))")
        for model in models:
            db.execute("INSERT OR REPLACE INTO review_coder_models VALUES (?,?,?)", (repo, issue, model))


def coder_models_for_review(db, ticket):
    return recorded_coder_models(db, issue_slug(ticket), ticket["number"])


REVIEW_REQUEST = re.compile(r"Review request: ([0-9a-f]{40})")
REVIEW_VERDICT = re.compile(r"REVIEW VERDICT: (PUSH|FIX) ([0-9a-f]{40})")


def reviewer_spec(repo, ticket, sha, coder, agent="codex"):
    base = ticket["base"]
    if ticket["repo"] == "hr-relay" and not section(ticket["body"], "Branch"):
        # Signal bugs without a Branch declaration may open PRs directly into development.
        pages = json.loads(command("gh", "api", "--method", "GET", "--paginate", "--slurp", f"repos/{repo}/pulls",
                                   "-f", "state=open", "-f", f"head={OWNER}:{ticket['branch']}"))
        bases = {pr["base"]["ref"] for page in pages for pr in page
                 if pr["head"]["sha"] == sha and (pr["head"]["repo"] or {}).get("full_name") == repo}
        if len(bases) > 1:
            raise UncertainReview(f"#{ticket['number']}: multiple PR bases for {sha}")
        if bases:
            base = "origin/" + bases.pop()
    return (f"/goal Review {sha} and return its verdict.\n"
            f"{fleet_seat.role_prompt(agent, 'reviewer')}\n"
            f"Review {repo}#{ticket['number']} at SHA {sha} against base {base}.\n"
            f"After posting the issue comment, send the same verdict directly to Dispatch {coder}. "
            "Then report it to the Run as worker_done.")


def find_review_coder(run, ticket, tasks, workers):
    by_task = {task["id"]: task for task in tasks}

    candidates, claims = [], {}
    for worker in workers:
        if (worker.get("runId") != run or worker["dispatchStatus"] != "dispatched"
                or watch_liveness(worker) == "exited"):
            continue
        task = by_task.get(worker["taskId"], {})
        role = task_role(task)
        if role in ("reviewer", "research"):
            continue
        dispatch, host = worker["dispatchId"], worker_host(worker)
        tree_id = worker_worktree(worker)
        show = None
        if not tree_id:
            show = watch_show(worker, ticket["repo"])
            tree_id = (show.get("worker") or {}).get("worktreeId") or worker_worktree(show)
        if not tree_id:
            continue
        try:
            tree = watch_host_call(host, "worktree", "show", "--worktree", "id:" + tree_id)["worktree"]
        except (OrcaError, OSError) as e:
            if not missing_worktree(e):
                raise
            tree = None
        if tree is not None and (
                tree["id"] != tree_id or (tree.get("branch") or "").removeprefix("refs/heads/") != ticket["branch"]
                or checkout_name(host, Path(tree["path"])) != ticket["repo"]):
            continue

        show = show or watch_show(worker, ticket["repo"])
        attempt = show["dispatch"]
        receipt = show.get("worker") or {}
        shown_tree = receipt.get("worktreeId") or worker_worktree(show)
        if (attempt["status"] != "dispatched" or watch_liveness(show) == "exited"
                or shown_tree not in (None, tree_id) or terminal_owner(show) not in (None, dispatch)):
            continue
        number, repo = task_identity(task) if tree is None else (None, None)
        seen = {dispatch}
        while ((role is None or (tree is None and not repo))
               and (prior := attempt.get("retryOfDispatchId") or attempt.get("followUpOf"))):
            if prior in seen:
                raise UncertainReview("coder Dispatch lineage is cyclic")
            seen.add(prior)
            attempt = inspect_worker(prior)["dispatch"]
            if (attempt["id"], attempt["runId"]) != (prior, run):
                raise UncertainReview("coder Dispatch lineage changed")
            task = by_task.get(attempt["taskId"], {})
            role = role or task_role(task)
            if tree is None and not repo:
                prior_number, prior_repo = task_identity(task)
                if number in (None, prior_number) and prior_number is not None:
                    number, repo = prior_number, prior_repo
        if role in ("reviewer", "research"):
            continue
        if tree is None:
            if number is None:
                number, repo = ticket["number"], ticket.get("issue_repo", "hr-relay")
            require_unclaimed(claims, number, repo, "Task worktree lookup returned selector_not_found")
            continue
        candidates.append((dispatch, host, tree, receipt))
    if len(candidates) > 1:
        raise UncertainReview("multiple live coder Dispatches match the issue worktree")
    return next(iter(candidates), None)


def card_coder_model(agent):
    coder = re.search(r"(?:^| · )coder ([^ @]+)", agent or "")
    if not coder:
        return None
    route = coder[1].split("/")
    return route[1] if len(route) > 1 else route[0]


def worker_review_request(db, run, actor, ticket, tasks, inventory):
    number = ticket["number"]
    repo = issue_slug(ticket)
    pages = json.loads(command("gh", "api", "--paginate", "--slurp",
                               f"repos/{repo}/issues/{number}/comments?per_page=100"))
    request, verdicts = None, {}

    def skip(reason):
        log("review skip", {"repo": repo, "issue": number, "sha": request[1] if request else None, "reason": reason})

    for comment in (entry for page in pages for entry in page):
        if comment["author_association"] not in ("OWNER", "MEMBER", "COLLABORATOR"):
            continue
        header = comment["body"].partition("\n")[0].rstrip("\r")
        if match := REVIEW_REQUEST.fullmatch(comment["body"].strip()):
            if request is None or comment["id"] > request[0]:
                request = comment["id"], match[1]
        elif verdict := REVIEW_VERDICT.fullmatch(header):
            verdicts[verdict[2]] = max(verdicts.get(verdict[2], 0), comment["id"])
    if not request:
        return skip("no review request")

    request_id, sha = request
    if request_id <= verdicts.get(sha, 0):
        return skip("already reviewed")
    title = f"#{number} reviewer {sha} "
    task_ids = {}
    for task in tasks:
        name = task.get("task_title") or task.get("title") or ""
        task_ids.setdefault(name, set()).add(task["id"])
    db.execute("CREATE TABLE IF NOT EXISTS review_requests (run TEXT, issue INTEGER, sha TEXT, "
               "request INTEGER PRIMARY KEY)")
    rows = db.execute("SELECT request FROM review_requests WHERE run=? AND issue=? AND sha=?",
                      (run, number, sha)).fetchall()
    if any(title + str(saved) not in task_ids for (saved,) in rows):
        raise UncertainReview(f"#{number}: reviewer start unconfirmed for {sha}")
    if any(saved == request_id for (saved,) in rows):
        return skip("reviewer already started for this request")

    reviewer_tasks = {task_id for name, ids in task_ids.items() if name.startswith(title) for task_id in ids}
    # Also recognize the helper title from the previous worker skill during cutover.
    for task in tasks:
        if ((task.get("task_title") or "").startswith(f"review {repo}#{number} ")
                and sha in (task.get("spec") or "")):
            reviewer_tasks.add(task["id"])
    if reviewer_tasks and any(w.get("runId") == run and w["taskId"] in reviewer_tasks
                              and w["dispatchStatus"] == "dispatched" for w in pass_workers(run, inventory)):
        return skip("reviewer already dispatched")
    ci = review_ci(ticket, sha)
    if ci is None:
        return skip("CI unknown")
    if not ci:
        fleet_seat.comment_once(command, repo, number, f"Task CI is not green for {sha}.",
                                f"review-request-{request_id}")
        return skip("Task CI is not green for this SHA")

    route = review_route(ticket["body"])
    if not route:
        return skip("no reviewer route")
    candidate = find_review_coder(run, ticket, tasks, pass_workers(run, inventory))
    if candidate is None:
        return skip("no live coder found for the issue worktree")
    coder, host, tree, worker_receipt = candidate
    tree_id = tree["id"]
    models = recorded_coder_models(db, repo, number)
    launch = ((worker_receipt.get("startOptions") or {}).get("launch") or {}).get("effective") or {}
    model = launch.get("model") or (models[-1] if models else card_coder_model(ticket.get("agent")))
    if not model:
        return skip("no coder model available")
    # A coder's model counts once it asks for review on a green SHA (#89).
    with db:
        remember_coder_models(db, repo, number, model)
    models = recorded_coder_models(db, repo, number)

    def reserve_request(row, selected, reason):
        path = Path(tree["path"])
        if host == "local":
            worker_settings(path, selected)
        elif selected[0] == "codex" or selected[3]:
            remote_tree_settings(host, path, tree, selected)
        # A missing response can still leave a reviewer Task in the Run.
        with db:
            db.execute("INSERT INTO review_requests (run,issue,sha,request) VALUES (?,?,?,?)",
                       (run, number, sha, request_id))
        inventory.invalidate()

    try:
        receipt = fleet_seat.start(fleet_seat.account_usage.load_config(), "reviewer", number, host, route,
                                   runtime=runtime, before_start=reserve_request, coder_models=models,
                                   tier=section(ticket["body"], "Tier"),
                                   worker_args=(*actor, "--worktree", "id:" + tree_id,
                                                "--task-title", title + str(request_id),
                                                "--spec", reviewer_spec(repo, ticket, sha, coder, route[0])))
    except StartNotApplied:
        with db:
            db.execute("DELETE FROM review_requests WHERE request=?", (request_id,))
        raise
    except fleet_seat.NoSeat as e:
        seat_wait(ticket, "reviewer", e.reasons, lambda: (actor, run), time.time())
        return skip("no reviewer seat available")
    if error := receipt.get("restore_error"):
        log("seat restore pending", {"issue": number, "host": host, "reason": error})
    if ticket.get("item"):
        agent = card_agent(ticket.get("agent"), True, receipt["label"], receipt["route"])
        review_card(ticket, "Reviewing", agent, "Reviewing the changes after CI passed.")
    fleet_seat.clear_wait(repo, number, "reviewer")


def review_tick(args, db):
    actor, run = supervisor(args)
    inventory = getattr(args, "workers", None) or WorkerInventory(run)
    selected = [t for t in tickets() if t.get("stage") == "Reviewing" and not t.get("research")]
    tasks = []
    for task in runtime("orchestration", "task-list", "--run", run, "--full")["tasks"]:
        try:
            tasks.append({**task, "identity": task_identity(task)})
        except OrcaError as e:
            log("review defer", {"task": task["id"], "reason": str(e)})
    native = {number for task in tasks if (identity := task["identity"])[1] == "dot-agents"
              and (number := identity[0]) is not None}
    if native:
        selected.extend(t for t in agent_tickets() if t["number"] in native and t["stage"] == "Reviewing")
    failures = []
    for ticket in selected:
        number = ticket["number"]
        try:
            worker_review_request(db, run, actor, ticket, tasks, inventory)
        except UncertainReview as e:
            log("Needs you", {"issue": number, "reason": str(e)})
        except RouteError as e:
            request = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{run}/{issue_slug(ticket)}#{number}/{e}"))
            runtime("orchestration", "send", *actor, "--to", "run:" + run, "--type", "status",
                    "--subject", f"#{number}: reviewer route", "--body", str(e), "--retry-request", request)
            log("Needs you", {"issue": number, "reason": str(e)})
        except (OrcaError, OSError, KeyError, ValueError, subprocess.TimeoutExpired) as e:
            failures.append(f"#{number}: {e}")
    if failures:
        raise OrcaError("\n".join(failures))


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
            if not ticket["research"] and (source == "dot-agents" or ticket["repo"] == repo):
                yield ticket, source


def verify_closed(repo, number, item):
    response = json.loads(command("gh", "api", "graphql", "-f", "query=" + CLOSE_QUERY,
                                  "-f", f"repo={repo}", "-F", f"number={number}"))
    issue = response["data"]["repository"]["issue"]
    if not issue or issue["state"] != "CLOSED" or (item and not any(
            card["id"] == item for card in nodes(issue["projectItems"]))):
        raise OrcaError("ticket closure or Project card changed")
    return nodes(issue["closedByPullRequestsReferences"])


def merged_branches(repo, branches):
    # Batch only worktree branches with no matching closed issue.
    branches = sorted(branches)
    result = {}
    for start in range(0, len(branches), 50):
        group = branches[start:start + 50]
        fields = "\n".join(f"b{i}: pullRequests(first:1,states:MERGED,headRefName:{json.dumps(branch)},"
                           "orderBy:{field:CREATED_AT,direction:DESC}) "
                           "{ nodes { number headRefName headRefOid isCrossRepository } }"
                           for i, branch in enumerate(group))
        query = f'{{ repository(owner:"{OWNER}",name:"{repo}") {{ {fields} }} }}'
        data = json.loads(command("gh", "api", "graphql", "-f", "query=" + query))["data"]["repository"]
        for i, branch in enumerate(group):
            for pr in data[f"b{i}"]["nodes"]:
                if (not pr["isCrossRepository"] and pr["headRefName"] == branch
                        and github_poller.SHA.fullmatch(pr["headRefOid"] or "")):
                    result[branch] = pr
    return result


def close_workers(run, host):
    workers = fleet_workers(run, include_remote=False, on=None if host == "local" else host)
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
            or (worker["dispatchStatus"] in ("completed", "failed")
                and worker.get("terminalState") in ("reclaimable", "retained"))
            or (owner and owner != worker["dispatchId"])
            or (not worker.get("agentTerminalHandle") and worker["dispatchStatus"] in ("completed", "failed")))


def close_claim_sha(run, workers, issue_repo, number):
    tasks = runtime("orchestration", "task-list", "--run", run, "--full")["tasks"]
    ids = {worker["taskId"] for worker in workers}
    prefix = f"Claim: {OWNER}/{issue_repo} {fleet_seat.claim_ref(number)} "
    claims = {line.removeprefix(prefix) for task in tasks if task["id"] in ids
              for line in (task.get("spec") or "").splitlines() if line.startswith(prefix)}
    if len(claims) != 1:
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
        command("gh", "api", "-X", "POST", f"repos/{slug}/issues/{number}/comments", "-f", f"body={marker}")


def release_close_workers(workers, workspace, run, paths, *, proofs=None, host="local"):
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
            show = proof or watch_host_call(host, "orchestration", "worker-show", "--dispatch", dispatch, "--full")
            attempt, receipt = show["dispatch"], show.get("worker") or {}
            if (attempt["id"] != dispatch or (host == "local" and attempt["runId"] != run)
                    or attempt["taskId"] != worker["taskId"]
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
                stop = watch_host_call(host, "orchestration", "worker-stop", "--dispatch", dispatch, "--full")
                if stop.get("dispatchId") != dispatch:
                    raise OrcaError("Dispatch stop unconfirmed")
                releases.append((worker, terminal, {"state": "stopped"}))
                continue
            try:
                result = watch_host_call(host, "orchestration", "worker-release", "--dispatch", dispatch, "--full")
            except (OrcaError, OSError) as e:
                # The CLI exits 1 for release_unknown: a recorded handle that no longer resolves.
                if "release_unknown" not in str(e):
                    raise
                result = {"state": "release_unknown"}
            releases.append((worker, terminal, result))
        except (OrcaError, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as e:
            errors.append(f"{dispatch}: {e}")
    inventory = watch_host_call(host, "terminal", "list", "--limit", "10000")
    if inventory["truncated"]:
        raise OrcaError("incomplete terminal inventory after release")
    live = {t["handle"] for t in inventory["terminals"]}
    dropped = set()
    for worker, terminal, result in releases:
        state = result.get("state")
        settled = worker["dispatchStatus"] in ("completed", "failed")
        # A settled worker whose handle is gone is released once its worktree has no agent terminal (checked below).
        if terminal not in live and (state in (*RELEASED, "stopped") or (state == "release_unknown" and settled) or
                (state == "retained" and settled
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


def check_closed_tree(repo, git, workspace, tree, ref, sha, *, host):
    path = workspace.partition("::")[2]
    if not Path(path).is_absolute():
        raise OrcaError("invalid Orca worktree path")
    checkouts = [row.split("\0") for row in
                 git("worktree", "list", "--porcelain", "-z").split("\0\0") if row]
    matching = [row for row in checkouts if "branch " + ref in row or row[0] == "worktree " + path]
    if tree:
        if (tree["isMainWorktree"] or path != tree["path"] or path == str(repo) or
                len(matching) != 1 or matching[0][:3] != ["worktree " + path, "HEAD " + sha, "branch " + ref]
                or matching[0] == checkouts[0]):
            raise OrcaError("worktree does not match the verified task branch head")
        if checkout_git(host, path, "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none"):
            raise OrcaError("worktree contains local changes or untracked files")
    elif matching or (host == "local" and Path(path).exists()):
        raise OrcaError("worktree still exists outside the verified Orca inventory")
    return path


def remove_closed_tree(repo, workspace, tree, branch, sha, *, host, keep_refs=False):
    ref = "refs/heads/" + branch
    git = partial(checkout_git, host, repo)
    path = check_closed_tree(repo, git, workspace, tree, ref, sha, host=host)
    if not keep_refs:
        local_tips = git("for-each-ref", "--format=%(objectname) %(refname)", ref).splitlines()
        local = [line for line in local_tips if line.endswith(" " + ref)]
        if local and local != [sha + " " + ref]:
            raise OrcaError("local task branch differs from the verified head")
        remote = git("ls-remote", "--heads", "origin", ref).split()
        keep_refs = bool(remote and remote != [sha, ref])
    if tree:
        receipt = watch_host_call(host, "worktree", "rm", "--worktree", "id:" + workspace)
        if receipt.get("removed") is not True or (host == "local" and Path(path).exists()) or (
                f"worktree {path}\0" in git("worktree", "list", "--porcelain", "-z")):
            raise OrcaError("worktree removal not confirmed")
        log("removed worktree", {"host": host, "branch": branch, "head": sha})
    if keep_refs:
        return
    if remote:
        try:
            git("push", f"--force-with-lease={ref}:{sha}", "origin", ":" + ref)
        except (OrcaError, OSError):
            if git("ls-remote", "--heads", "origin", ref).strip():
                raise
    if local:
        if "branch " + ref + "\0" in git("worktree", "list", "--porcelain", "-z"):
            raise OrcaError("task branch was checked out during cleanup")
        git("update-ref", "-d", ref, sha)


def close_tick(args, db):
    repo = args.repo_path.resolve()
    repo_name = checkout_name("local", repo)
    candidates = list(close_cards(repo_name, args.issue))
    _, run = supervisor(args)
    failures = []
    hosts = fleet_seat.account_usage.load_config().get("hosts", {})
    for host in ("local", *(name for name, config in hosts.items() if "target_tickets" in config)):
        try:
            path = repo if host == "local" else Path(fleet_seat.account_usage.host_checkout(host, repo_name))
            close_host(args, db, run, host, path, repo_name, candidates)
        except (OrcaError, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as e:
            log("close deferred", {"host": host, "reason": str(e)})
            failures.append(f"{host}: {e}")
    if failures:
        raise OrcaError("; ".join(failures))


def close_host(args, db, run, host, repo, repo_name, candidates):
    trees = watch_host_call(host, "worktree", "list", "--repo", "path:" + str(repo), "--limit", "10000")
    if trees["truncated"]:
        raise OrcaError("incomplete Orca worktree inventory")
    by_branch = {}
    for tree in trees["worktrees"]:
        branch = (tree["branch"] or "").removeprefix("refs/heads/")
        if branch.startswith("task/") and not tree.get("isMainWorktree"):
            by_branch.setdefault(branch, []).append(tree)
    closed_branches = {ticket["branch"] for ticket, _ in candidates}
    closed = getattr(args, "closed_worktrees", {}).setdefault(host, set())
    closed.update(tree["id"] for branch in closed_branches for tree in by_branch.get(branch, ()))
    failures = []
    merged = {}
    if not args.issue:
        try:
            merged = merged_branches(repo_name, by_branch.keys() - closed_branches)
        except (OrcaError, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as e:
            failures.append(f"merged branch lookup: {e}")
    for branch, pr in merged.items():
        closed.update(tree["id"] for tree in by_branch[branch]
                      if tree.get("head") == pr["headRefOid"] or tree.get("linkedPR") == pr["number"])
    if not (candidates or merged or failures):
        return
    roster = {}
    # Watch can start a replacement after loading its inventory.
    for worker in close_workers(run, host):
        if workspace := worker_worktree(worker):
            roster.setdefault(workspace, []).append(worker)
    db.execute("CREATE TABLE IF NOT EXISTS sweep_cleanup (run TEXT, repo TEXT, issue INTEGER,"
               " workspace TEXT, claim TEXT, contained_head TEXT, keep_refs INTEGER NOT NULL DEFAULT 0,"
               " PRIMARY KEY(run,repo,issue))")
    columns = {row[1] for row in db.execute("PRAGMA table_info(sweep_cleanup)")}
    if "contained_head" not in columns:
        db.execute("ALTER TABLE sweep_cleanup ADD COLUMN contained_head TEXT")
    if "keep_refs" not in columns:
        db.execute("ALTER TABLE sweep_cleanup ADD COLUMN keep_refs INTEGER NOT NULL DEFAULT 0")
    git = partial(checkout_git, host, repo)
    project = None
    standalone = [(dict(number=None, branch=branch, item=None), None) for branch in merged]
    for ticket, issue_repo in [*candidates, *standalone]:
        number, branch, item = ticket["number"], ticket["branch"], ticket["item"]
        if not branch:
            continue
        key = (run if host == "local" else f"{run}@{host}", issue_repo, number)
        saved = db.execute("SELECT workspace,claim,contained_head,keep_refs FROM sweep_cleanup"
                           " WHERE run=? AND repo=? AND issue=?", key).fetchone() if issue_repo else None
        matching = by_branch.get(branch, ())
        tree = matching[0] if len(matching) == 1 else None
        if not (saved or tree):
            continue
        workspace = tree["id"] if tree else saved[0]
        if workspace not in closed and not saved:
            continue
        workers = roster.get(workspace, [])
        if tree and (not workers or not all(map(exited_close_worker, workers))):
            continue
        edit = None
        if item:
            if project is None:
                project, (_, (stage, _), (agent, _), *step_fields), (_, needs_you) = project_fields()
            edit = partial(project_card_editor(issue_repo), "gh", "project", "item-edit", "--project-id", project,
                           "--id", item, "--field-id")
        try:
            if len(matching) > 1 or (saved and workspace != saved[0]):
                raise OrcaError("no unique ticket worktree in this Run")
            if issue_repo:
                merged_prs = verify_closed(issue_repo, number, item)
                heads = {pr["headRefOid"] for pr in merged_prs
                         if pr["merged"] and not pr["isCrossRepository"] and pr["headRefName"] == branch
                         and pr["repository"]["nameWithOwner"] == f"{OWNER}/{repo_name}"}
            else:
                heads = {merged[branch]["headRefOid"]}
            contained_head = saved[2] if saved else None
            if len(heads) > 1 or (heads and not github_poller.SHA.fullmatch(next(iter(heads)) or "")):
                raise OrcaError("closed without a uniquely verified merged task PR")
            keep_refs = not issue_repo or bool(saved and saved[3])
            if tree:
                ref = "refs/heads/" + branch
                sha = git("rev-parse", "--verify", ref).strip()
                if not github_poller.SHA.fullmatch(sha) or contained_head not in (None, sha):
                    raise OrcaError("task branch changed before contained-branch cleanup")
                if not issue_repo and sha not in heads:
                    continue
                check_closed_tree(repo, git, workspace, tree, ref, sha, host=host)
                if sha not in heads:
                    remote = git("ls-remote", "--heads", "origin", ref).split()
                    if remote == [sha, ref]:
                        keep_refs = True
                    else:
                        base = "main" if repo_name == "dot-agents" else "development"
                        git("fetch", "--no-tags", "origin", f"refs/heads/{base}:refs/remotes/origin/{base}")
                        git("merge-base", "--is-ancestor", sha, "origin/" + base)
                    heads = set()
                    contained_head = sha
            sha = next(iter(heads), contained_head)
            if not sha or contained_head not in (None, sha):
                raise OrcaError("closed without a uniquely verified merged task PR or contained branch")
            claim_sha = saved[1] if saved else None
            if not saved and issue_repo:
                claim_sha = close_claim_sha(run, workers, issue_repo, number)
            if workers:
                proofs = {w["dispatchId"]: watch_host_call(host, "orchestration", "worker-show", "--dispatch",
                                                           w["dispatchId"], "--full") for w in workers
                          if (w["agentTerminalHandle"] or w["dispatchStatus"] == "dispatched")
                          and not released_worker(w)
                          and (w.get("resource") or {}).get("ownerDispatchId") in (None, w["dispatchId"])}
                if any(w["dispatchId"] in proofs and not worker_exited(proofs[w["dispatchId"]]) and not (
                        w["dispatchStatus"] in ("completed", "failed")
                        and w.get("terminalState") in ("reclaimable", "retained")) for w in workers):
                    continue
                release_close_workers(workers, workspace, run, {args.holds or fleet_seat.HOLDS}, proofs=proofs, host=host)
            if not issue_repo:
                remove_closed_tree(repo, workspace, tree, branch, sha, host=host, keep_refs=True)
                continue
            with db:
                db.execute("INSERT INTO sweep_cleanup VALUES (?,?,?,?,?,?,?)"
                           " ON CONFLICT(run,repo,issue) DO UPDATE SET contained_head=excluded.contained_head,"
                           " keep_refs=excluded.keep_refs", (*key, workspace, claim_sha, contained_head, keep_refs))
            remove_closed_tree(repo, workspace, tree, branch, sha, host=host, keep_refs=keep_refs)
            release_close_claim(args.repo_path.resolve(), issue_repo, number, claim_sha)
            note_swept_close(issue_repo, number)
            if edit:
                edit(agent, "--clear")
                edit(stage, "--clear")
                if step_fields and (ticket["agent"] or ticket["stage"]):
                    edit(step_fields[0][0], "--text", "Finished cleaning up after the ticket closed.")
            with db:
                db.execute("DELETE FROM sweep_cleanup WHERE run=? AND repo=? AND issue=?", key)
            log("closed", {"host": host, "issue": number, "branch": branch, "head": sha})
        except (OrcaError, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as e:
            log("Needs you", {"host": host, "issue": number, "branch": branch, "reason": str(e)})
            if edit and ticket["stage"] != "Needs you":
                edit(stage, "--single-select-option-id", needs_you)
            if edit and step_fields:
                edit(step_fields[0][0], "--text", "Waiting for the operator to resolve a cleanup problem.")
            failures.append(f"#{number}" if number else branch)
    if failures:
        raise OrcaError("cleanup incomplete for " + ", ".join(failures))


NEAR_LIMIT = re.compile(r"^\s*⚠\s*(?:heads up, you have less than [0-5]% of your 5h limit left"
                        r"|5h limit: only [0-5]% left\b)", re.I)
# Codex's status line under its input box: "GPT-6.1-Sol xhigh · ~/repo".
HANDOFF = ("Your account is at its usage handoff point ({why}). Finish the current step, run /handoff, then send "
           "worker_done --outcome failed with the handoff path. A fresh worker on another account continues from it.")
# A CI running worker's Step naming the open ticket it waits on; the roadmap shows it as waiting, not failed.
BLOCKER = re.compile(r"Waiting on #[1-9]\d*(?:[.:]|$)")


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


def task_role(task):
    title, spec = task.get("task_title") or task.get("title") or "", task.get("spec") or ""
    if role := re.search(r"(?m)^(?:Role: load the (worker|reviewer) skill\.?|(?:Role: \$|/)(worker|reviewer))[ \t]*\r?$",
                         spec):
        return "coder" if (role[1] or role[2]) == "worker" else "reviewer"
    if spec.startswith("/goal Implement "):
        return "coder"
    # Follow-up titles are message subjects. Only fleet title formats attest a role.
    if role := re.match(r"^#\d+ (coder|reviewer|research)(?: |$)", title, re.I):
        return role[1].lower()
    return "reviewer" if re.match(rf"^review {OWNER}/[\w-]+#\d+\b", title, re.I) else None


def task_identity(task):
    title, spec = task.get("task_title") or task.get("title") or "", task.get("spec") or ""
    identity = r"julianthant/(hr-relay|dot-agents)\s*#(\d+)"
    explicit = set(re.findall(
        r"(?mi)^(?:/goal Implement |Issue |Review |Research |Work as the \w+ for issue )" + identity, spec))
    explicit.update(re.findall(identity, title))
    explicit.update(re.findall(r"(?m)^Claim: julianthant/(hr-relay|dot-agents) refs/claims/(\d+) ", spec))
    if len(explicit) > 1:
        raise OrcaError("conflicting issue identifiers in Task title or brief")
    match = re.search(r"#(\d+)", title)
    if explicit:
        repo, number = explicit.pop()
        if match and match[1] != number:
            raise OrcaError("conflicting issue identifiers in Task title and brief")
        return int(number), repo
    return (int(match[1]), None) if match else (None, None)


def issue_slug(ticket):
    return f"{OWNER}/{ticket.get('issue_repo', 'hr-relay')}"


def agent_tickets():
    return [{**ticket, "repo": "dot-agents", "issue_repo": "dot-agents", "base": "origin/main"}
            for ticket in tickets(rows=github_state("agent-issues"))]


def checkout_name(host, path):
    git = ("git", "-C", str(path), "remote", "get-url", "origin")
    remote = command(*git) if host == "local" else fleet_seat.account_usage.remote_output(host, path, git)
    match = re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)julianthant/"
                         r"(hr-relay|dot-agents)(?:\.git)?", remote.strip())
    if not match:
        raise OrcaError("target checkout must belong to julianthant/hr-relay or julianthant/dot-agents")
    return match[1].lower()


def terminal_owner(show):
    resources = (show.get("terminalResource"), (show.get("projection") or {}).get("resource"))
    owners = {r["ownerDispatchId"] for r in resources if r and r.get("ownerDispatchId")}
    if len(owners) > 1:
        raise OrcaError("terminal and release state owners disagree")
    return next(iter(owners), None)


def watch_host_call(host, *args):
    return runtime(*args) if host == "local" else fleet_seat.account_usage.host_orca(host, *args)


WATCH_ERRORS = (OrcaError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError)


def watch_call(call, label, *args, retry=True):
    try:
        try:
            return call(*args)
        except (OrcaError, OSError) as e:
            if not retry or not re.search(r"\bruntime_unavailable\b", str(e)):
                raise
            time.sleep(0.25)
        return call(*args)
    except WATCH_ERRORS as e:
        raise OrcaError(f"{label}: {e}") from e


def watch_rpc(host, *args, retry=True):
    dispatch = " " + args[args.index("--dispatch") + 1] if "--dispatch" in args else ""
    return watch_call(watch_host_call, f"{host} {' '.join(args[:2])}{dispatch}", host, *args, retry=retry)


def watch_runtime(*args):
    return watch_rpc("local", *args)


def watch_inspect_worker(dispatch):
    return watch_runtime("orchestration", "worker-show", "--dispatch", dispatch, "--full")


def watch_terminal_handles(host):
    return watch_call(fleet_seat.live_handles, f"{host} terminal list", host)


def watch_inventory(run, inventory, hosts, actions, errors):
    try:
        return tuple(pass_workers(run, inventory, read=watch_runtime))
    except WATCH_ERRORS as e:
        if inventory is not None and inventory.run != run:
            raise
        actions.append({"worker-list fallback": str(e)})
    roster = []
    for host in ("local", *sorted(hosts - {"local"})):
        try:
            rows = tuple(fleet_workers(run, include_remote=False, on=None if host == "local" else host,
                                       read=watch_runtime))
        except WATCH_ERRORS as e:
            errors.append({"host": host, "error": str(e)})
            continue
        roster.extend({**row, "host": host} for row in rows)
    return roster


def missing_worktree(error):
    return re.search(r'''["']code["']:\s*["']selector_not_found["']''', str(error)) is not None


def require_unclaimed(claims, number, repo, reason):
    for source in (repo,) if repo else fleet_seat.REPOS:
        if source not in claims:
            claims[source] = fleet_seat.read_claims(
                lambda *args: command("git", *args), f"https://github.com/{OWNER}/{source}.git")
        if number in claims[source]:
            raise OrcaError(f"{reason} for claimed issue {OWNER}/{source}#{number}")


def watch_show(w, repo="hr-relay"):
    dispatch = w["dispatchId"]
    show = watch_inspect_worker(dispatch)
    home = show["dispatch"]
    if (home["id"], home["runId"], home["taskId"]) != (dispatch, w["runId"], w["taskId"]):
        raise OrcaError("Dispatch identity changed")
    host = worker_host(w)
    home_owner = terminal_owner(show)
    if host == "local":
        if (show.get("worker") or {}).get("stage") == "server_record":
            raise OrcaError("worker-show returned a server record without execution evidence")
        return show
    execution = watch_rpc(host, "orchestration", "worker-show", "--dispatch", dispatch, "--full")
    if (execution.get("worker") or {}).get("stage") == "server_record" or not execution.get("projection"):
        checkout = watch_call(fleet_seat.account_usage.host_checkout, f"{host} repo list {dispatch}", host, repo)
        execution = watch_call(execution_worker_show, f"{host} orchestration worker-show {dispatch}",
                               host, checkout, dispatch)
    attempt = execution["dispatch"]
    if ((attempt["id"], attempt["taskId"], attempt["status"]) != (dispatch, w["taskId"], home["status"])
            or (execution.get("worker") or {}).get("stage") == "server_record" or not execution.get("projection")):
        raise OrcaError("paired Dispatch differs from its Run record")
    # The execution host's report wins; a Run record it does not confirm may be a stale checkpoint.
    if home.get("lastFailure") not in (None, attempt.get("lastFailure")):
        raise OrcaError("paired Dispatch lastFailure differs from its Run record")
    execution_owner = terminal_owner(execution)
    if home_owner and execution_owner and home_owner != execution_owner:
        raise OrcaError("terminal owner differs between the Run and execution host")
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
    actor, run = supervisor(args, read=watch_runtime)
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
    tasks = {t["id"]: t for t in watch_runtime("orchestration", "task-list", "--run", run, "--full")["tasks"]}
    cards = {t["number"]: t for t in tickets()}
    native_cards = None

    def card_for(number, repo):
        nonlocal native_cards
        if repo == "hr-relay":
            return cards.get(number)
        if repo == "dot-agents":
            if native_cards is None:
                native_cards = {t["number"]: t for t in agent_tickets()}
            return native_cards.get(number)

    grok_starting = {t["id"] for t in tasks.values() if (m := re.fullmatch(r"#(\d+) coder", t.get("task_title") or ""))
                     and (c := cards.get(int(m[1]))) and not c["agent"] and (c["route"] or [None])[0] == "grok"}
    db.execute("CREATE TABLE IF NOT EXISTS watch (run TEXT, terminal TEXT, state TEXT, PRIMARY KEY(run,terminal))")
    saved = dict(db.execute("SELECT terminal,state FROM watch WHERE run=?", (run,)))
    db.execute("CREATE TABLE IF NOT EXISTS watch_restarts (run TEXT, host TEXT, worktree TEXT, role TEXT, head TEXT,"
               " dispatch TEXT, PRIMARY KEY(run,host,worktree,role,head))")

    def save(terminal, state):
        with db:
            if state is None:
                db.execute("DELETE FROM watch WHERE run=? AND terminal=?", (run, terminal))
                saved.pop(terminal, None)
            else:
                raw = json.dumps(state)
                db.execute("INSERT OR REPLACE INTO watch VALUES (?,?,?)", (run, terminal, raw))
                saved[terminal] = raw

    def escalate(number, subject, body):
        # From the Run's own pane Orca accepts only status mail to run:<id> (sender_not_assignee otherwise).
        watch_rpc("local", "orchestration", "send", *actor, "--to", "run:" + run, "--type", "status",
                  "--subject", f"#{number}: {subject}" if number else subject, "--body", body, retry=False)

    def held(ticket, state):
        return next((s for s in ((ticket or {}).get("step"), state.get("previous_step")) if BLOCKER.match(s or "")), None)

    def stage(ticket, name, agent=None, *, step, state=None):
        if name == "CI running":
            step = held(ticket, state or {}) or step
        if ticket and ticket.get("item") and (ticket["stage"] != name or agent or ticket.get("step") != step):
            review_card(ticket, name, agent or ticket["agent"] or "", step)
            ticket["stage"] = name
            ticket["step"] = step

    parked = set()

    def park(ticket, dispatch, reason):
        if dispatch not in parked:
            parked.add(dispatch)
            if reason != "Needs you":
                stage(ticket, ticket["stage"], step="Work is paused because the worker's role could not be verified.")
            elif not ticket.get("step"):
                stage(ticket, "Needs you", step="Waiting for the operator to resolve this ticket before work resumes.")
            actions.append({"issue": ticket["number"], "dispatch": dispatch, "parked": reason})

    def unverifiable_terminal_present(w, show):
        if watch_liveness(show) != "unverifiable":
            return None
        handle = watch_terminal(w, show)
        if handle and handle.startswith("term_"):
            return handle in watch_terminal_handles(worker_host(w))

    def task_read(task_id, host="local"):
        return watch_rpc(host, "orchestration", "dispatch-show", "--task", task_id, "--full").get("dispatch")

    def task_attempt(task_id, host):
        home = task_read(task_id)
        execution = home if host == "local" else task_read(task_id, host)
        if home and (not execution or (home["id"], home["status"]) != (execution["id"], execution["status"])):
            raise OrcaError("Task owner differs between the Run and execution host")
        return execution

    def live_successor(dispatch, host, workers=None):
        """A live Dispatch in a fresh worker list whose retry or follow-up lineage reaches this one."""
        rows = workers if workers is not None else fleet_workers(
            run, include_remote=False, on=host if host != "local" else None, read=watch_runtime)
        for row in rows:
            if row["runId"] != run or row["dispatchStatus"] != "dispatched" or row["dispatchId"] == dispatch:
                continue
            other = row["dispatchId"]
            # Dispatch lineage is durable even when another worker's execution inspection is unavailable.
            attempt = task_read(row["taskId"])
            if not attempt or (attempt["id"], attempt["run_id"], attempt["task_id"], attempt["status"]) != (
                    other, run, row["taskId"], "dispatched"):
                raise OrcaError(f"dispatch-show: current attempt changed for {other}")
            parent = attempt["retry_of_dispatch_id"] or attempt["follow_up_of_dispatch_id"]
            if in_coder_chain(parent, dispatch, run, read=watch_inspect_worker):
                return other
        return None

    def require_task_owner(w, statuses):
        attempt = task_attempt(w["taskId"], worker_host(w))
        if not attempt or attempt["id"] != w["dispatchId"] or attempt["status"] not in statuses:
            raise OrcaError("worker is no longer the current attempt of its Task")

    def current_watch(w, original, ticket, action="watch action"):
        fresh = watch_show(w, ticket["repo"])
        attempt, prior = fresh["dispatch"], original["dispatch"]
        if (any(attempt.get(key) != prior.get(key) for key in ("status", "lastFailure"))
                or watch_terminal(w, fresh) != watch_terminal(w, original)
                or (fresh.get("worker") or {}).get("worktreeId") != (original.get("worker") or {}).get("worktreeId")
                or terminal_owner(fresh) not in (None, w["dispatchId"])):
            raise OrcaError(f"Dispatch identity changed before {action}")
        require_task_owner(w, (attempt["status"],))
        return fresh

    def liveness_attention(w, show, ticket, terminal, state):
        since = state.get("unverifiable_since")
        if since is None:
            state["unverifiable_since"] = int(now)
            save(terminal, state)
            return
        if now - since <= 30 * 60 or state.get("liveness_attention"):
            return
        reason = "worker liveness unverifiable"
        fresh = current_watch(w, show, ticket)
        if unverifiable_terminal_present(w, fresh) is not True:
            return
        dispatch = w["dispatchId"]
        request = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{run}/{dispatch}/{reason}"))
        watch_runtime("orchestration", "send", *actor, "--to", "run:" + run, "--type", "status",
                      "--subject", f"#{ticket['number']}: {reason}",
                      "--body", f"Orca could not verify liveness for Dispatch {dispatch}.",
                      "--retry-request", request)
        stage(ticket, "Needs you", step="Waiting for the operator to check on the unresponsive worker.")
        state["liveness_attention"] = True
        save(terminal, state)
        actions.append({"issue": ticket["number"], "dispatch": dispatch, "reported": reason})

    trees, claims = {}, {}

    def dispatch_tree(worker, worktree, number, repo):
        reason = "cannot identify the Task repository without a worktree"
        if worktree:
            host = worker_host(worker)
            key = host, worktree
            if key not in trees:
                try:
                    tree = watch_rpc(host, "worktree", "show", "--worktree", "id:" + worktree)["worktree"]
                except (OrcaError, OSError) as e:
                    if not missing_worktree(e):
                        raise
                    tree = None
                if tree is not None and tree["id"] != worktree:
                    raise OrcaError("Dispatch worktree changed while identifying its repository")
                trees[key] = tree
            if trees[key] is not None:
                return trees[key]
            reason = "Task worktree lookup returned selector_not_found"
        require_unclaimed(claims, number, repo, reason)
        return None

    def issue_of(worker):
        task = tasks.get(worker["taskId"]) or {}
        number, repo = task_identity(task)
        if number is not None and repo is None:
            if (worker["dispatchStatus"] != "dispatched" and
                    not any(card_for(number, source) for source in fleet_seat.REPOS)):
                return task, number, None
            worktree = worker_worktree(worker)
            if not worktree:
                show = watch_inspect_worker(worker["dispatchId"])
                worktree = (show.get("worker") or {}).get("worktreeId")
            if tree := dispatch_tree(worker, worktree, number, repo):
                repo = checkout_name(worker_host(worker), Path(tree["path"]))
        return task, number, repo

    def phase(ticket, state, role):
        for name in (state.get("previous_stage"), ticket and ticket["stage"]):
            if name and name not in ("Handed off", "Needs you"):
                return name
        return "Reviewing" if role == "reviewer" else "Coding"

    def role_of(d):
        """Find the role named by this Task or its retry and follow-up ancestry."""
        for _ in range(10):
            if role := task_role(tasks.get(d.get("taskId"), {})):
                return role
            up = d.get("retryOfDispatchId") or d.get("followUpOf")
            if not up:
                return None
            d = watch_inspect_worker(up)["dispatch"]
            if d["id"] != up or d["runId"] != run:
                raise OrcaError("Dispatch ancestry changed")
        return None

    def replacement_for(w, show, number, repo, fresh_handoff, role):
        dispatch, task_id = w["dispatchId"], w["taskId"]
        worktree = show["worker"]["worktreeId"]
        created = tasks.get(task_id, {}).get("created_at")
        host = worker_host(w)
        for other in roster:
            found, other_task_id = other["dispatchId"], other["taskId"]
            same_host = worker_host(other) == host
            if found == dispatch or other_task_id == task_id:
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
            other_task = tasks.get(other_task_id, {})
            other_number, other_repo = task_identity(other_task)
            same_ticket = number is not None and other_number == number and (not other_repo or not repo or repo == other_repo)
            active_peer = (same_ticket and other["dispatchStatus"] == "dispatched"
                           and (projection.get("liveness") or {}).get("verdict") != "exited")
            if fresh_history or (role and (live_on_tree or active_peer or (newer and same_ticket))):
                other_role = task_role(other_task)
                if not other_role:
                    d = watch_inspect_worker(found)["dispatch"]
                    if d["id"] != found or d["runId"] != run or d["taskId"] != other_task_id:
                        raise OrcaError("Dispatch identity changed")
                    other_role = role_of(d)
                if other_role == role or (fresh_history and other_role is None):
                    return found
        return None

    def followup_route(show, ticket, role):
        """A follow-up Dispatch records no model: its original's route, or the Coder line once that proves a coder."""
        coder = ticket and ticket.get("route") and tuple(ticket["route"][:3])
        card = ((ticket or {}).get("agent") or "").split(" · ")[0]
        d = show["dispatch"]
        for _ in range(10):
            if not d.get("followUpOf"):
                break
            prev = watch_inspect_worker(d["followUpOf"])
            if prev["dispatch"]["id"] != d["followUpOf"] or prev["dispatch"]["runId"] != run:
                raise OrcaError("Dispatch ancestry changed")
            effective = (((prev.get("worker") or {}).get("startOptions") or {}).get("launch") or {}).get("effective") or {}
            route = fleet_seat.effective_route(effective)
            if None not in route:
                if coder and role_of(prev["dispatch"]) == "coder" and not card.startswith("coder " + fleet_seat.route_text(route) + " "):
                    return coder
                return route
            d = prev["dispatch"]
        if role == "coder" and coder:
            return coder
        raise OrcaError(f"no agent, model and effort recorded for Dispatch {show['dispatch']['id']} or its originals")

    def restart(w, show, state, why, crash, task, ticket, role, *, fresh_handoff=False, rotate_account=False):
        dispatch, terminal, task_id = w["dispatchId"], w["agentTerminalHandle"], show["dispatch"]["taskId"]
        host = worker_host(w)
        number = ticket["number"]
        repo = ticket.get("issue_repo", "hr-relay")
        pending = state.get("pending") or {}
        # A lost worker-start response may have launched the replacement already; never replay it.
        if pending.get("starting"):
            pending.setdefault("dispatch", dispatch)
            pending.setdefault("number", number)
            resume_start(terminal, state)
            return
        if show["dispatch"]["status"] != "dispatched":
            current = task_attempt(task_id, host)
            if current and current["id"] != dispatch:
                save(terminal, None)
                actions.append({"issue": number, "dispatch": dispatch, "superseded by": current["id"]})
                return
            if successor := live_successor(dispatch, host):
                save(terminal, None)
                actions.append({"issue": number, "dispatch": dispatch, "superseded by": successor})
                return
        usage = not crash and why.startswith(("usage limit (", "handed off at a usage limit ("))

        def restart_evidence():
            fresh = current_watch(w, show, ticket)
            missing = crash and unverifiable_terminal_present(w, fresh) is False
            if crash:
                if watch_liveness(fresh) != "exited" and not missing:
                    raise OrcaError("worker is no longer exited or missing")
            elif fresh["dispatch"]["status"] == "dispatched":
                if watch_liveness(fresh) != "live" and unverifiable_terminal_present(w, fresh) is not True:
                    raise OrcaError("worker terminal is no longer confirmed present")
                launch = (((fresh["worker"].get("startOptions") or {}).get("launch") or {}).get("effective") or {})
                tail = watch_rpc(host, "terminal", "read", "--terminal", terminal, "--screen")["terminal"]["tail"]
                if not usage or f"usage limit ({screen_limit(tail, launch)})" != why:
                    raise OrcaError("worker no longer has a confirmed usage limit")
            return fresh

        restart_evidence()
        if replacement := replacement_for(w, show, number, repo, fresh_handoff, role):
            save(terminal, None)
            actions.append({"issue": number, "dispatch": dispatch, "replaced by": replacement})
            return
        if rotate_account and not state.get("account"):
            if source := card_hold(ticket, show, host, role):
                state["account"] = source["account"]
            else:
                stage(ticket, "Needs you", step="Identify the previous account before restarting the worker.")
                actions.append({"issue": number, "dispatch": dispatch, "reported": "restart account unknown"})
                return
        if usage and state.get("account") and state.get("usage_handoff") != dispatch:
            fleet_seat.record_usage_handoff(cfg, host, state["account"], now, why)
            state["usage_handoff"] = dispatch
            save(terminal, state)
        report = failure_of(show)
        if usage and not state.get("account") and show["dispatch"]["status"] == "dispatched":
            if state.get("escalated") != "account":
                restart_evidence()
                escalate(number, "limit account unknown", f"Dispatch {dispatch} must restart ({why}), but no hold records its account.")
                stage(ticket, "Needs you", step="Waiting for the operator to identify the account before restarting the worker.")
                state["escalated"] = "account"
                save(terminal, state)
            return
        worktree = show["worker"]["worktreeId"]
        tree = watch_rpc(host, "worktree", "show", "--worktree", "id:" + worktree)["worktree"]
        branch = (tree["branch"] or "").removeprefix("refs/heads/")
        if (tree["id"] != worktree or (not branch and role != "research")
                or (ticket.get("branch") and ticket["branch"] != branch)):
            raise OrcaError("worker worktree or branch changed")
        if checkout_name(host, Path(tree["path"])) != ticket["repo"]:
            raise OrcaError("Task repository conflicts with the worker checkout")
        ref = "refs/heads/" + branch if branch else "HEAD"
        git = ("git", "-C", tree["path"], "rev-parse", "--verify", ref)
        head = (command(*git) if host == "local" else
                fleet_seat.account_usage.remote_output(host, Path(tree["path"]), git)).strip()
        if not github_poller.SHA.fullmatch(head):
            raise OrcaError("worker branch HEAD unavailable")
        confirmed_limit = usage and why.startswith("usage limit (")
        restart_key = None if confirmed_limit else (run, host, worktree, role, head)
        if restart_key and db.execute(
                "SELECT 1 FROM watch_restarts WHERE run=? AND host=? AND worktree=? AND role=? AND head=?",
                restart_key).fetchone():
            restart_evidence()
            slug = issue_slug(ticket)
            fleet_seat.comment_once(command, slug, number,
                                    f"Needs you. The {role} stopped again at branch HEAD `{head}`.",
                                    f"lease-restart/{slug}/{number}/{role}/{head}")
            require_task_owner(w, (show["dispatch"]["status"],))
            stage(ticket, "Needs you", step="Waiting for the operator after the worker stopped twice at the same commit.")
            actions.append({"issue": number, "dispatch": dispatch, "reported": "restart limit"})
            return
        state["pending"] = {"why": why, "crash": crash}
        if not crash:
            state.setdefault("previous_stage", phase(ticket, state, role))
            state.setdefault("previous_step", held(ticket, state))
            stage(ticket, "Handed off", step="Waiting for a new session to continue from the handoff.")
        save(terminal, state)
        launch = (((show["worker"].get("startOptions") or {}).get("launch") or {}).get("effective") or {})
        route = fleet_seat.effective_route(launch)
        if None in route:
            if role == "reviewer" and section(ticket.get("body", ""), "Reviewer"):
                route = review_route(ticket["body"])
            else:
                route = followup_route(show, ticket, role)
        current_route = route
        body = (ticket or {}).get("body", "")
        candidates = (route,)
        coder_models = []
        allow_named = False
        if role == "reviewer" and not rotate_account:
            named = review_route(body) if re.search(r"(?i)\bReviewer:", body) else None
            if named and (usage or named[:3] == route[:3]):
                route = named
            coder_models = coder_models_for_review(db, ticket)
            candidates, allow_named = review_seat(ticket, route, coder_models)
        elif not rotate_account:
            route = tuple(ticket.get("route") or route)
            candidates = fleet_seat.routes_for(role, route, section(body, "Tier"))
        source = state.get("account") if rotate_account or (usage and current_route[0] != "grok") else None
        seats = dict(cfg, account=[r for r in cfg["account"] if r["id"] != source])
        note = (f"You replace Dispatch {dispatch}, which stopped: {why}."
                + (f" Its handoff: {report['reportPath']}." if isinstance(report, dict) and report.get("reportPath") else "")
                + (f" Its last report:\n{report['body'][:1500]}\n" if isinstance(report, dict) and report.get("body") else " ")
                + (f"Read the newest handoff and .work/progress-{number}.md in this worktree. "
                   "Use the progress file and branch HEAD to continue where the predecessor stopped.")
                + (f"\n\nIts own resume note, never delivered:\n{state['note']['body']}" if state.get("note") else ""))
        if role == "coder":
            note += "\n\n" + fleet_seat.last_spec_line(task.get("spec"))
        # --retry-of names a failed Task's last attempt; after an Orca restart the Task can be ready again.
        retry = show["dispatch"]["status"] == "dispatched" or task.get("status") != "ready"
        fresh_task = (state.get("fresh_task") or not retry
                      or show["dispatch"]["status"] not in ("dispatched", "failed"))
        restart_title = f"#{number} {role} restart of {dispatch}"
        original_spec = (task.get("spec") or "").rstrip()
        brief, _, claim_line = original_spec.rpartition("\n")
        restart_spec = ((brief + "\n\n" + note) if role == "coder" and claim_line.startswith("Claim: ")
                        else original_spec + "\n\n" + note)

        def prepare(account, selected, reason):
            fresh = restart_evidence()
            attempt = fresh["dispatch"]
            original = show["dispatch"]
            owner = ((fresh.get("projection") or {}).get("resource") or {}).get("ownerDispatchId")
            if (any(attempt.get(key) != original.get(key) for key in
                    ("id", "runId", "taskId", "assigneeHandle", "status", "lastFailure"))
                    or attempt.get("assigneeHandle") not in (None, terminal)
                    or owner not in (None, dispatch)
                    or (fresh.get("worker") or {}).get("worktreeId") != show["worker"]["worktreeId"]):
                raise OrcaError("Dispatch identity changed before restart")
            if selected[:3] != current_route[:3] and (selected[0] == "codex" or len(selected) == 4 and selected[3]):
                worktree = show["worker"]["worktreeId"]
                checkout = tree or watch_rpc(host, "worktree", "show", "--worktree", "id:" + worktree)["worktree"]
                if checkout["id"] != worktree:
                    raise OrcaError("worker worktree changed")
                selected = selected if len(selected) == 4 else (*selected, None)
                if host == "local":
                    worker_settings(Path(checkout["path"]), selected)
                else:
                    remote_tree_settings(host, Path(checkout["path"]), checkout, selected)
                fresh = restart_evidence()
            abandon = attempt["status"] == "dispatched" and crash
            if not abandon and (successor := live_successor(dispatch, host)):
                raise OrcaError(f"restart deferred: live successor {successor}")
            if attempt["status"] == "dispatched":
                if abandon:
                    # An exited process can still have an unfenced Dispatch or a newly attached pane.
                    latest_rows = tuple(fleet_workers(run, include_remote=False, on=host if host != "local" else None,
                                                      read=watch_runtime))
                    if successor := live_successor(dispatch, host, latest_rows):
                        raise OrcaError(f"restart deferred: live successor {successor}")
                    current = next((row for row in latest_rows if row["dispatchId"] == dispatch), None)
                    if (not current or (current["runId"], current["taskId"], current["dispatchStatus"]) !=
                            (run, task_id, "dispatched")
                            or (current.get("resource") or {}).get("ownerDispatchId") not in (None, dispatch)):
                        raise OrcaError("Dispatch inventory changed before crash fence")
                    latest = {**current, "host": host}
                    evidence = current_watch(latest, fresh, ticket, "crash fence")
                    handle = watch_terminal(latest, evidence)
                    if (handle != watch_terminal(w, fresh) or not handle or not handle.startswith("term_")
                            or watch_liveness(evidence) not in ("exited", "unverifiable")
                            or handle in watch_terminal_handles(host)):
                        raise OrcaError("worker terminal is present or changed before crash fence")
                verb = "worker-abandon" if abandon else "worker-stop"
                stop = watch_rpc(host if abandon else "local", "orchestration", verb, "--dispatch", dispatch, "--full",
                                 retry=False)
                expected_state = "abandoned" if abandon else "stopped"
                if (stop.get("dispatchId") != dispatch or stop.get("state") != expected_state
                        or stop.get("alreadySettled") is not False
                        or stop.get("stale", None if abandon else False) is not False):
                    raise OrcaError("worker Dispatch was not fenced by this watch attempt")
                require_task_owner(w, ("failed",))
                if successor := live_successor(dispatch, host):
                    raise OrcaError(f"restart deferred: live successor {successor}")
                actions.append({"issue": number, "stopped": dispatch, "process": stop.get("processAction")})
            state["pending"].update(starting=True, dispatch=dispatch, task=task_id, number=number,
                                    worktree=show["worker"]["worktreeId"], route=selected, account=account["id"],
                                    label=account["label"], note=note, retry=retry and not fresh_task, role=role,
                                    host=host, repo=repo, checkout=ticket["repo"], leased=True,
                                    fallback=fleet_seat.fallback_note(route, selected, reason))
            if fresh_task:
                state["pending"].update(fresh_title=restart_title, fresh_spec=restart_spec)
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
                                   prefer=(current_route, state["account"]) if state.get("account") and not (usage or rotate_account) else None,
                                   worker_args=(*actor, *start_args, "--worktree", "id:" + worktree))
        except fleet_seat.NoSeat as e:
            actions.append({"issue": number, "dispatch": dispatch, "waiting for seat": e.reasons})
            if rotate_account:
                restart_evidence()
                stage(ticket, "Needs you", step="No other account is available on the worker's route.")
            elif usage:
                restart_evidence()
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
                if retry and not fresh_task and re.search(r"retry|not.startable|Task .*ready", str(e), re.I):
                    state["fresh_task"] = True
                save(terminal, state)
            raise OrcaError(f"restart of {dispatch} not applied: {e}") from e
        if error := started.get("restore_error"):
            errors.append({"seat restore pending": error})
        adopt(terminal, state, started["dispatch"], started["terminal"])

    def resume_start(terminal, state):
        """Adopt the retry Orca started for a lost worker-start response; otherwise ask the Run once."""
        p = state["pending"]
        task_id = p.get("task")
        if p.get("fresh_title"):
            latest = watch_runtime("orchestration", "task-list", "--run", run, "--full")["tasks"]
            matches = [task for task in latest if task.get("task_title") == p["fresh_title"]]
            if len(matches) > 1:
                raise OrcaError(f"{len(matches)} Tasks match the pending restart of {p['dispatch']}")
            task = next(iter(matches), None)
            if task and task.get("spec") != p["fresh_spec"]:
                raise OrcaError("pending restart Task brief changed")
            task_id = task["id"] if task else None
        if task_id:
            host = p.get("host", "local")
            new = (task_attempt(task_id, host) or {}).get("id")
            if new and new != p["dispatch"]:
                candidate = {"dispatchId": new, "host": host, "runId": run, "taskId": task_id}
                show = watch_show(candidate, p.get("checkout") or p.get("repo") or "hr-relay")
                d, worker = show["dispatch"], show.get("worker") or {}
                lineage = p["dispatch"] if p.get("retry", True) else None
                require_task_owner(candidate, (d["status"],))
                tree = worker.get("worktreeId")
                action = {"issue": p["number"], "cleared pending restart": p["dispatch"], "current attempt": new}
                if d.get("retryOfDispatchId") == lineage and tree in (None, p["worktree"]):
                    started, handle = start_identity(worker)
                    if started == new and not tree:
                        raise OrcaError("restart worker receipt disagrees with the current Task attempt")
                    if started == new:
                        adopt(terminal, state, started, handle)
                        return
                    action["receipt attempt"] = started
                save(terminal, None)
                actions.append(action)
                return
        if state.get("escalated") != "start":
            if p.get("task"):
                original = {"dispatchId": p["dispatch"], "host": p.get("host", "local"), "runId": run, "taskId": p["task"]}
                observed = watch_show(original, p.get("checkout") or p.get("repo") or "hr-relay")
                require_task_owner(original, (observed["dispatch"]["status"],))
            escalate(p["number"], "restart unconfirmed",
                     f"Inspect the restart of Dispatch {p['dispatch']} in Run {run}, then clear its watch row.")
            stage(card_for(p["number"], p.get("repo")), "Needs you", step="Waiting for the operator to confirm the worker restarted.")
            state["escalated"] = "start"
            save(terminal, state)
            actions.append({"issue": p["number"], "dispatch": p["dispatch"], "reported": "start"})

    def adopt(terminal, state, new, handle):
        p = state["pending"]
        number, route, ticket = p["number"], p["route"], card_for(p["number"], p.get("repo"))
        with fleet_seat.edit_holds(holds_path) as edit:
            edit.pop(terminal, None)
            edit.setdefault(handle, dict(account=p["account"], label=p["label"], agent=route[0], model=route[1],
                                         effort=route[2], host=p.get("host", "local"), at=int(now)))
        host = p.get("host", "local")
        if route[0] == "grok" and not grok_turn_observed(new, host):
            grok_starting.add(p["task"])
            if state.get("escalated") == "turn":
                return
            attempt = watch_inspect_worker(new)["dispatch"]
            successor = {"dispatchId": new, "host": host, "runId": run, "taskId": attempt["taskId"]}
            observed = watch_show(successor, p.get("checkout") or p.get("repo") or "hr-relay")
            require_task_owner(successor, (observed["dispatch"]["status"],))
            # A turn that arrived after the first transcript read confirms the start.
            observed = grok_turn_observed(new, host)
            if observed is None:
                raise OrcaError(f"Grok turn evidence for Dispatch {new} is unavailable")
            if not observed:
                escalate(number, "Grok restart unconfirmed", f"Orca has no observed turn for Dispatch {new}.")
                stage(ticket, "Needs you", step="Waiting for the operator to confirm the new worker session is responding.")
                state["escalated"] = "turn"
                save(terminal, state)
                return
            grok_starting.discard(p["task"])
        row = {"account": p["account"]}
        if not p.get("fresh_title"):
            row["note"] = {"to": new, "subject": f"#{number}: resume", "body": p["note"], "leased": True}
        role = p["role"]
        if "note" in row and role == "coder" and fleet_seat.last_spec_line(p["note"]).startswith("Claim: "):
            row["note"]["claim_issue"] = number
        if ticket:
            activity = {"reviewer": "review", "research": "research"}.get(role, "coding")
            row["card"] = {"number": number, "stage": phase(ticket, state, role),
                           "agent": card_agent(ticket["agent"], role == "reviewer", p["label"], route if p.get("fallback") else None),
                           "step": (phase(ticket, state, role) == "CI running" and held(ticket, state))
                           or f"A new {activity} session is continuing after the previous session stopped.",
                           "role": role, "fallback": p.get("fallback"), "dispatch": new, "repo": p["repo"]}
        with db:
            db.execute("DELETE FROM watch WHERE run=? AND terminal=?", (run, terminal))
            db.execute("INSERT OR REPLACE INTO watch VALUES (?,?,?)", (run, handle, json.dumps(row)))
        saved.pop(terminal, None)
        saved[handle] = json.dumps(row)
        actions.append({"issue": number, "restarted": p["dispatch"], "as": new, "why": p["why"], "account": p["label"]})
        send_note(handle, row)

    def sent_followup(note):
        """The follow-up Orca started for an earlier send of this note, as its receipt; None if there is none."""
        for task in tasks.values():
            if task.get("task_title") != note["subject"] or task.get("spec") != note["body"]:
                continue
            new = (task_read(task["id"]) or {}).get("id")
            if not new:
                continue
            attempt = watch_inspect_worker(new)["dispatch"]
            # The Task's current attempt may be a retry of the follow-up; its lineage must still reach the note's target.
            if (attempt["id"] == new and attempt["runId"] == run and attempt["taskId"] == task["id"] and new != note["to"]
                    and in_coder_chain(attempt.get("retryOfDispatchId") or attempt.get("followUpOf"), note["to"], run,
                                       read=watch_inspect_worker)):
                return {"delivery": "follow_up", "followUpOf": note["to"], "dispatchId": new}
        return None

    def send_note(handle, row):
        """Retry a lost resume or card receipt without duplicating a worker."""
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
                receipt = watch_runtime("orchestration", "send", *actor, "--to", "dispatch:" + note["to"],
                                        *(("--type", "question") if note.get("leased") else ()),
                                        "--subject", note["subject"], "--body", note["body"],
                                        "--retry-request", note["request"])
            row.pop("note")
            found = re.match(r"#(\d+):", note["subject"])
            number = int(found[1]) if found else None
            if receipt.get("delivery") in ("follow_up", "reopened", "started_fresh"):
                new = followup_dispatch(receipt, note["to"], run)
                resend_brief(actor, receipt, new, note["subject"], note["body"])
                show = watch_inspect_worker(new)
                if (show["dispatch"]["id"] != new or show["dispatch"]["runId"] != run
                        or start_identity(show.get("worker") or {})[0] != new):
                    raise OrcaError(f"unverified follow-up {new} of {note['to']}")
                terminal = start_identity(show["worker"])[1]
                actions.append({"issue": number, "followed up": note["to"], "as": new})
            moved = None
            if receipt.get("delivery") in ("follow_up", "reopened", "started_fresh") and terminal != handle:
                moved = terminal
                with fleet_seat.edit_holds(holds_path) as edit:
                    if handle in edit:
                        edit[moved] = edit.pop(handle)
                if handle in holds:
                    holds[moved] = holds.pop(handle)
            with db:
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
            stage(ticket, card["stage"], card["agent"], step=card.get("step", "A new session is continuing the work."))
            if ticket and card.get("role"):
                repo = issue_slug(ticket)
                if note := card.get("fallback"):
                    fleet_seat.comment_once(command, repo, card["number"], note, card["dispatch"])
                fleet_seat.clear_wait(repo, card["number"], card["role"])
            row.pop("card")
            save(handle, row)

    def card_hold(ticket, show, host, role):
        """The hold a live worker lost with its old pane (the picker prunes dead handles), from the seat its card names."""
        parts = ((ticket or {}).get("agent") or "").split(" · ")
        reviewer = role == "reviewer"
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
            route = followup_route(show, ticket, role) if None in route else route
        except OrcaError:
            return None
        row = next((r for r in rows if r.get("agent") == route[0]), None)
        return row and dict(account=row["id"], label=row["label"], agent=route[0], model=route[1], effort=route[2],
                            host=host, at=int(now))

    hosts.update(cfg.get("hosts", {}))
    hosts.update(row.get("host", "local") for row in cfg.get("account", ()))
    roster = []
    for w in watch_inventory(run, getattr(args, "workers", None), hosts, actions, errors):
        if w["runId"] != run:
            if worker_host(w) == "local":
                errors.append({"dispatch": w["dispatchId"], "error": "worker-list returned a different Run"})
            continue
        if worker_host(w) == "local" and not (((w.get("projection") or {}).get("host") or {}).get("kind")):
            errors.append({"dispatch": w["dispatchId"], "error": "worker-list row has no projected host"})
            continue
        roster.append(w)
    worker_order = {w["dispatchId"]: pos for pos, w in enumerate(roster)}
    task_of = {w["dispatchId"]: w["taskId"] for w in roster}
    due = {}
    for host in sorted({"local", *(worker_host(w) for w in roster)}):
        try:
            handoffs = watch_call(fleet_seat.due, f"{host} terminal list and handoff check", cfg, host, now)
            due.update(((host, handle), why) for _, handle, why in handoffs)
        except WATCH_ERRORS as error:
            errors.append({"host": host, "handoff check": str(error)})

    # The retry of a lost start is listed first and hides the old row from the loop below.
    for terminal, raw in list(saved.items()):
        try:
            state = json.loads(raw)
            pending = state.get("pending") or {}
            card = state.get("card") or {}
            work = pending if pending.get("starting") else card
            if not work and (note := state.get("note")):
                number, repo = task_identity({"title": note["subject"], "spec": note["body"]})
                if not repo and (worker := next((w for w in roster if w["dispatchId"] == note["to"]), None)):
                    _, number, repo = issue_of(worker)
                if not repo:
                    actions.append({"dispatch": note["to"], "resume deferred": "ticket identity unavailable"})
                    continue
                work = {"number": number, "repo": repo, "dispatch": note["to"]}
            ticket = card_for(work.get("number"), work.get("repo"))
            if ticket and ticket["stage"] == "Needs you":
                park(ticket, work.get("dispatch") or terminal, ticket["stage"])
            elif work.get("repo") and not ticket:
                save(terminal, None)
            elif pending.get("starting"):
                resume_start(terminal, state)
            elif state.get("note") or card:
                send_note(terminal, state)
        except WATCH_ERRORS as e:
            errors.append({"terminal": terminal, "error": str(e)})

    seen_terminals, seen_tasks = set(), set()
    candidates = []
    live_reads = {}
    for w in roster:
        terminal, dispatch, task_id = w["agentTerminalHandle"], w["dispatchId"], w["taskId"]
        host = worker_host(w)
        if task_id in grok_starting or released_worker(w) and w["dispatchStatus"] == "completed":
            continue
        owner = (w.get("resource") or {}).get("ownerDispatchId")
        # worker-list is newest first: act only on the current attempt of each pane and Task.
        if owner and owner != dispatch:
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
        if history:
            continue
        state = json.loads(saved.get(terminal) or "null")
        live = w["dispatchStatus"] == "dispatched"
        if not live and not state and w["dispatchStatus"] not in ("completed", "failed"):
            continue
        try:
            task, number, repo = issue_of(w)
            ticket = card_for(number, repo)
        except (OrcaError, OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as e:
            errors.append({"dispatch": dispatch, "error": str(e)})
            continue
        if not ticket:
            if repo and state:
                save(terminal, None)
            continue
        if not ticket.get("item"):
            continue
        if not (ticket["stage"] in ACTIVE or ticket["stage"] in ("Merging", "Needs you")):
            continue
        if not live and not state and w["dispatchStatus"] == "completed" and ticket["stage"] != "Handed off":
            continue
        if ticket["stage"] == "Needs you":
            park(ticket, dispatch, ticket["stage"])
            continue
        candidates.append((w, task, ticket, state))
        if live:
            live_reads[dispatch] = reads.submit(watch_show, w, ticket["repo"])

    for w, task, ticket, state in candidates:
        number = ticket["number"]
        terminal, dispatch = w["agentTerminalHandle"], w["dispatchId"]
        host = worker_host(w)
        live = dispatch in live_reads
        unwatched = state is None
        state = state or {}
        try:
            show = live_reads[dispatch].result() if live else watch_show(w, ticket["repo"])
            attempt = show["dispatch"]
            if (attempt["id"], attempt["runId"], attempt["taskId"]) != (dispatch, run, w["taskId"]):
                raise OrcaError("Dispatch identity changed")
            if attempt["status"] != w["dispatchStatus"]:
                continue  # The inventory crossed a transition. Let the next pass classify the new state.
            actual_terminal = watch_terminal(w, show)
            if terminal_owner(show) not in (None, dispatch):
                if live:
                    raise OrcaError("live Dispatch no longer owns its terminal")
                continue
            if terminal and actual_terminal and terminal != actual_terminal:
                continue
            if not terminal:
                terminal = actual_terminal or dispatch
                w = {**w, "agentTerminalHandle": terminal}
                state = json.loads(saved.get(terminal) or "{}")
                unwatched = not state
            worktree = (show.get("worker") or {}).get("worktreeId") or ""
            if not dispatch_tree(w, worktree or worker_worktree(w), number, ticket.get("issue_repo", "hr-relay")):
                if not unwatched:
                    save(terminal, None)
                continue
            role = role_of(attempt)
            if not role:
                park(ticket, dispatch, "cannot identify the Task worker role")
                continue
            if unwatched:
                save(terminal, state)
            if live:
                if terminal not in holds and (rebuilt := card_hold(ticket, show, host, role)):
                    with fleet_seat.edit_holds(holds_path) as edit:
                        holds[terminal] = edit.setdefault(terminal, rebuilt)
                    actions.append({"issue": number, "dispatch": dispatch, "hold restored": rebuilt["label"]})
            hold = (holds.get(terminal) or {}).get("account")
            if hold and state.get("account") != hold:
                state["account"] = hold
                save(terminal, state)
            report = failure_of(show)
            reported = isinstance(report, dict) and report.get("provenance") == "worker_report"
            verdict = watch_liveness(show)
            if verdict != "unverifiable" and state.pop("unverifiable_since", None) is not None:
                state.pop("liveness_attention", None)
                save(terminal, state)
            exited = verdict == "exited"
            pending = state.get("pending")
            if ticket["stage"] == "Needs you":
                continue
            if pending and not pending.get("starting") and pending["crash"]:
                # The attempt can recover while the picker waits for a seat.
                state.pop("pending")
                if not (exited or unverifiable_terminal_present(w, show) is False):
                    state.pop("fresh_task", None)
                save(terminal, state)
                pending = None
            if pending and pending.get("starting"):
                continue  # The pending start was checked before processing the inventory.
            if not live:
                failed_report = reported and report.get("outcome") == "failed"
                detail = " ".join(report.get(key) or "" for key in ("subject", "body")) if reported else ""
                limit = USAGE_REPORT.search(detail)
                checkpoint = failed_report and report.get("reportPath")
                inferred_handoff = bool(failed_report and not checkpoint and (limit or CONTEXT_HANDOFF_REPORT.search(detail)))
                if failed_report and not (checkpoint or inferred_handoff):
                    current_watch(w, show, ticket, "reporting worker failure")
                    if not live_successor(dispatch, host) and not replacement_for(w, show, number, repo, unwatched, role):
                        message = (report.get("body") or "").strip() or (report.get("subject") or "").strip()
                        step = message.splitlines()[0] if message else "The worker reported failure."
                        stage(ticket, "Needs you", step=step)
                        actions.append({"issue": number, "dispatch": dispatch, "reported": "worker failure"})
                    save(terminal, None)
                    continue
                if checkpoint or inferred_handoff or (reported and state.get("handoff")) or ticket["stage"] == "Handed off":
                    reason = state.get("handoff_reason") or (limit[0] if limit else None)
                    why = "reported a context handoff" if inferred_handoff else CHECKPOINT_HANDOFF
                    # This pending reason was saved after rechecking the live screen.
                    if pending and pending["why"].startswith("usage limit ("):
                        why = pending["why"]
                    elif state.get("handoff") or limit:
                        why = f"handed off at a usage limit ({reason or 'window unknown'})"
                    restart(w, show, state, why, False, task, ticket, role,
                            fresh_handoff=unwatched, rotate_account=inferred_handoff)
                    continue
                if w["dispatchStatus"] != "failed" or reported:
                    save(terminal, None)
                    continue
            if exited or verdict == "unverifiable":
                present = unverifiable_terminal_present(w, show)
                if exited or present is False:
                    restart(w, show, state, "its agent exited" if exited else "its terminal is missing",
                            True, task, ticket, role)
                    continue
                if not live or not present:
                    if present:
                        liveness_attention(w, show, ticket, terminal, state)
                    continue
            elif not live or verdict != "live":
                continue
            launch = (((show.get("worker") or {}).get("startOptions") or {}).get("launch") or {}).get("effective") or {}
            tail = []
            if terminal.startswith("term_"):
                try:
                    tail = watch_rpc(host, "terminal", "read", "--terminal", terminal, "--screen")["terminal"]["tail"]
                except WATCH_ERRORS as error:
                    if verdict == "live":
                        errors.append({"dispatch": dispatch, "screen unavailable": str(error)})
                    else:
                        actions.append({"issue": number, "dispatch": dispatch, "screen unavailable": str(error)})
            hit = screen_limit(tail, launch)
            if verdict == "unverifiable" and not hit:
                liveness_attention(w, show, ticket, terminal, state)
                continue
            if pending and not hit:
                stage(ticket, phase(ticket, state, role), step="The worker is responding again and continuing the work.", state=state)
                for key in ("pending", "previous_stage", "previous_step"):
                    state.pop(key, None)
                save(terminal, state)
                actions.append({"issue": number, "dispatch": dispatch, "recovered": pending["why"]})
            if hit:
                actions.append({"issue": number, "dispatch": dispatch, "limit": hit})
                restart(w, show, state, f"usage limit ({hit})", False, task, ticket, role)
            elif (near := next((line.strip() for line in tail if NEAR_LIMIT.match(line)), None) or due.get((host, terminal))):
                if not state.get("handoff"):
                    request = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{run}/{dispatch}/usage-handoff"))
                    if watch_liveness(current_watch(w, show, ticket)) != "live":
                        continue
                    near = state.setdefault("handoff_reason", near)
                    save(terminal, state)
                    watch_runtime("orchestration", "send", *actor, "--to", "dispatch:" + dispatch,
                                  "--type", "question", "--retry-request", request,
                                  "--subject", f"#{number}: hand off now" if number else "hand off now",
                                  "--body", HANDOFF.format(why=near))
                    state.update(handoff=int(now), handoff_reason=near, previous_stage=phase(ticket, state, role),
                                 previous_step=held(ticket, state))
                    stage(ticket, "Handed off", step="The worker is preparing a handoff for a new session.")
                    save(terminal, state)
                    actions.append({"issue": number, "dispatch": dispatch, "handoff": near})
        except WATCH_ERRORS as e:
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


FULL_RUN_REPO = "julianthant/hr-relay"
FULL_RUN_WORKFLOW = "full.yml"
FULL_RUN_BRANCH = "development"
FULL_RUN_SECONDS = 20 * 60
FULL_RUN_RECENT_SECONDS = 6 * 60 * 60
FULL_RUN_EVENTS = ("schedule", "workflow_dispatch")
FULL_RUN_STAMP = SNAPSHOT.with_name("full-run.json")


def full_run_tick(now=None):
    """Dispatch the development full run at most every 20 minutes when eligible."""
    now = time.time() if now is None else now
    last = read_stamp().get("at", 0)
    if now - last < FULL_RUN_SECONDS:
        log("full-run", "skipped: dispatched within 20 minutes")
        return
    try:
        admission = github_state("full-run-admission")
        reason = admission["reason"]
        if not reason and github_state("heads").get("hr-relay", {}).get(FULL_RUN_BRANCH) != admission["head"]:
            reason = "development moved during the admission check"
    except OrcaError as error:
        reason = str(error)
    if reason:
        log("full-run", f"skipped: {reason}")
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
    spec = (f"/goal Group the failures of red full run {run_id} attempt 1 in {FULL_RUN_REPO} into one Bug per root cause.\n"
            f"{fleet_seat.role_prompt(route[0], 'signal')}\n"
            f"Use run {run_id} attempt 1 in {FULL_RUN_REPO} ({url}). "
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
    spec = (f"/goal Post the retro proposals issue for the week ending {date}.\n"
            f"{fleet_seat.role_prompt(route[0], 'retro')}\n"
            "Follow the retro skill. "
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


AUDIT_SECONDS = 3 * 24 * 3600
AUDIT_STAMP = SNAPSHOT.with_name("deepening.json")
CLEANUP_AREA = "Simplify the core"


def audit_tick(opts, checkouts, now=None):
    """Every three days while the cleanup Area has open issues, start one read-only deepening audit of hr-relay."""
    now = time.time() if now is None else now
    try:
        saved = json.loads(AUDIT_STAMP.read_text())
    except (OSError, ValueError):
        saved = {}
    saved = saved if isinstance(saved, dict) else {}
    last = saved.get("at", 0)

    def stamp(state):
        tmp = AUDIT_STAMP.with_suffix(".tmp")
        tmp.write_text(json.dumps(state))
        tmp.replace(AUDIT_STAMP)

    if path := saved.get("worktree"):
        dispatch = saved.get("dispatch")
        if not dispatch:
            # A lost start reply still has a Task in the Run if Orca accepted it.
            tasks = runtime("orchestration", "task-list", "--run", saved["run"], "--full")
            matches = [task for task in tasks["tasks"] if task.get("task_title") == saved["title"]]
            if not tasks.get("truncated") and len(matches) == 1:
                attempt = runtime("orchestration", "dispatch-show", "--task", matches[0]["id"], "--full")
                dispatch = (attempt.get("dispatch") or {}).get("id")
            if not dispatch:
                log("audit", "skipped: previous start unconfirmed")
                return
        show = inspect_worker(dispatch)
        attempt = show["dispatch"]
        resource = (show.get("projection") or {}).get("resource") or {}
        if attempt["id"] != dispatch or attempt["runId"] != saved["run"]:
            raise OrcaError("audit Dispatch identity changed")
        if (attempt["status"] not in ("completed", "failed")
                or (watch_liveness(show) != "exited" and "released" not in
                    (resource.get("releaseState"), resource.get("terminalState")))):
            log("audit", "skipped: previous worker has not exited")
            return
        if Path(path).exists():
            checkout_git("local", saved["checkout"], "worktree", "remove", path)
        stamp({"at": last})

    if now - last < AUDIT_SECONDS:
        log("audit", "skipped: started within 3 days")
        return
    if not any(t["area"] == CLEANUP_AREA for t in tickets()):
        log("audit", f"skipped: no open issue in {CLEANUP_AREA}")
        return
    def origin(path):
        try:
            return command("git", "-C", str(path), "remote", "get-url", "origin").strip()
        except OrcaError:
            return ""
    checkout = next((c for c in checkouts if re.search(r"julianthant/hr-relay(?:\.git)?$", origin(c))), None)
    if not checkout:
        raise OrcaError("audit needs an hr-relay checkout")
    command("git", "-C", str(checkout), "fetch", "--no-tags", "origin",
            "refs/heads/development:refs/remotes/origin/development")
    sha = checkout_git("local", checkout, "rev-parse", "--verify", "origin/development").strip()
    areas = [a.removeprefix("src/") for a in command(
        "git", "-C", str(checkout), "ls-tree", "-d", "--name-only", sha, "src/").split()]
    if not areas:
        raise OrcaError("audit found no directory under src/ on origin/development")
    date = time.strftime("%Y-%m-%d", time.gmtime(now))
    out = AUDIT_STAMP.with_name("deepening") / date
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    route = tuple(fleet_seat.LIM["chains"]["loop_worker"][0].split("/"))
    try:
        cfg = fleet_seat.account_usage.load_config()
    except (Exception, SystemExit) as e:  # load_config exits on a bad account row; keep any failure inside this phase
        raise OrcaError(f"audit account config: {e}") from None
    spec = (f"/goal Write deepening candidates for each area of hr-relay from the checked-out commit {sha} "
            "of origin/development. Load the codebase-design "
            "skill and use its vocabulary (module, interface, depth, seam, adapter). For each area below, read src/<area> and "
            f"write {out}/<area>.md, listing deepening candidates, largest files "
            f"first, each with its file and line count and the interface you would propose. Areas: {', '.join(areas)}. "
            "Change no repository files and open no issues or tickets: the operator picks from the files. "
            "Finish with worker_done naming the files you wrote.")
    actor, run = supervisor(opts)
    path = tempfile.mkdtemp(prefix="checkout-", dir=out)
    title = f"deepening audit {date} {Path(path).name}"
    state = dict(at=now, checkout=str(checkout), worktree=path, run=run, title=title)
    attempting = False

    def prepare(*_):
        nonlocal attempting
        stamp(state)
        attempting = True

    try:
        checkout_git("local", checkout, "worktree", "add", "--detach", path, sha)
        receipt = fleet_seat.start(
            cfg, "research", None, "local", route, runtime=runtime,
            candidates=fleet_seat.routes_for("loop_worker", route), before_start=prepare,
            worker_args=[*actor, "--task-title", title, "--spec", spec, "--worktree", "path:" + path])
    except Exception as e:
        if not attempting or isinstance(e, (StartNotApplied, RunSenderFenced)):
            if (Path(path) / ".git").is_file():
                checkout_git("local", checkout, "worktree", "remove", path)
            else:
                Path(path).rmdir()
            if attempting:
                stamp({"at": last})
        raise
    stamp(dict(state, dispatch=receipt["dispatch"]))
    log("audit", {"dispatch": receipt["dispatch"], "route": receipt["route"], "areas": areas})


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


def scheduled_sweep(args):
    import fcntl

    state = SNAPSHOT.parent
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (state / "fill.lock").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("scheduled", "another sweep is active")
            return 0

        started = datetime.datetime.now(datetime.timezone.utc).isoformat()
        status = {"lastRun": started, "errors": []}
        log("sweep start", started)

        def step(phase, action, *params):
            log("phase start", phase)
            scope = SCHEDULED_RUN.set(args.run)
            try:
                action(*params)
            except Exception as e:
                # CLI diagnostics can name accounts, panes and local paths. Keep them in the local log.
                status["errors"].append({"phase": phase, "error": type(e).__name__})
                log("sweep error", {"phase": phase, "reason": str(e)})
                return False
            finally:
                SCHEDULED_RUN.reset(scope)
            return True

        opts = argparse.Namespace(anchor=args.anchor, run=args.run, issue=None, holds=None, scheduled=True,
                                  dry_run=False, repo_path=None, workers=WorkerInventory(args.run, read=watch_runtime),
                                  closed_worktrees={})
        # The existing Run and state contain the dispatches, holds and card reservations to adopt.
        if step("adopt", scheduled_supervisor, opts, state / "anchor.json", args.repo_paths[0]):
            def advance():
                with closing(sqlite3.connect(state / "starts.sqlite")) as db, db:
                    step("watch", watch_tick, opts, db)
                    step("review", review_tick, opts, db)
                    for repo in args.repo_paths:
                        opts.repo_path = repo
                        step("close", close_tick, opts, db)
                for repo in args.repo_paths:
                    opts.repo_path = repo
                    step("fill", fill_tick, opts)
            step("state", advance)
            step("signal", signal_tick, opts, args.repo_paths[0])
            step("full-run", full_run_tick)
            step("retro", retro_tick, opts, args.repo_paths[0])
            step("audit", audit_tick, opts, args.repo_paths)

        path = state / SCHEDULE_STATUS
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(status))
        tmp.replace(path)
        log("sweep end", {**status, "finishedAt": datetime.datetime.now(datetime.timezone.utc).isoformat()})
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
    args = ap.parse_args(argv)
    if args.cmd == "scheduled":
        return scheduled_sweep(args)
    if args.cmd == "bind-run":
        try:
            bind_run(args.run)
        except (OrcaError, OSError, ValueError, subprocess.TimeoutExpired) as e:
            ap.exit(1, f"bind-run: {e}\n")
        return 0


if __name__ == "__main__":
    sys.exit(main())
