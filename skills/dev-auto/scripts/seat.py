"""Select and start Orca workers under a lock for the target host.

  seat.py claim --issue N [--repo dot-agents] [--checkout PATH]
  seat.py start --role coder --issue N --claim SHA --host local --route codex/gpt-6.2-sol/high --spec-file PATH
  seat.py start --role reviewer --issue N --claim SHA --review-sha HEAD --coder-dispatch ID --from HANDLE
  seat.py due [--host H]

`claim` publishes the ticket's claim ref and prints its admitted SHA after confirming the issue is open.
`start --role coder` starts only on an admitted claim, named by --claim, read from --checkout's origin.

`due` lists live workers on accounts past their handoff point and exits 0 only when there is one,
so an Orca automation can use it as its --precheck and wake the coordinator only then.

`start` applies limits.toml and reports the chosen account and worker identity as JSON.
"""

from contextlib import closing, contextmanager
import argparse
import fcntl
import hashlib
import os
import re
import sqlite3
import tempfile
import json
import subprocess
import sys
import time
import tomllib
import uuid
from functools import cache, partial
from pathlib import Path

import account_usage
import github_poller

HERE = Path(__file__).resolve().parent
LIMITS = HERE.parent / "limits.toml"
HOLDS = account_usage.ACCOUNTS.with_name("holds.json")
STATE = Path.home() / ".local/state/dev-auto"
SLOT_AGENTS = ("grok", "cursor")
ROLES = ("coder", "reviewer", "research", "loop_worker")
ANTIGRAVITY = dict(agent="antigravity", id="antigravity", label="agy")


def mac_host(host):
    return host == "local" and sys.platform == "darwin"


def live_handles(host):
    args = [account_usage.ORCA, "terminal", "list", "--limit", "10000", "--json", "--environment", host]
    out = subprocess.run(args, check=False, capture_output=True, text=True, timeout=30)
    if out.returncode != 0:
        raise OSError(f"orca terminal list failed on {host}: {out.stderr.strip()}")
    result = json.loads(out.stdout)["result"]
    if result.get("truncated"):
        raise OSError(f"incomplete Orca terminal list on {host}")
    return {t["handle"] for t in result["terminals"]}


@contextmanager
def edit_holds(path):
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        old = json.loads(path.read_text()) if path.exists() else {}
        holds = old.copy()
        yield holds
        if holds != old:
            with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
                json.dump(holds, f, indent=1)
                f.flush()
                os.fsync(f.fileno())
            os.replace(f.name, path)


def live_holds(host, path=None, reserved=()):
    with edit_holds(path or HOLDS) as holds:
        alive = live_handles(host)
        for handle in list(holds):
            if holds[handle]["host"] == host and handle not in alive:
                del holds[handle]
        return [r for r in holds.values() if r["host"] == host] + [
            dict(account=r["account"], model=r["route"][1], effort=r["route"][2])
            for r in reserved if r.get("terminal") not in holds]


def windows(cfg, row, now):
    """(five_hour %, weekly %), each window from the newest reading that has it, Orca's or the CLI
    file's; a window whose reset has passed reads 0. (None, None) when the account was never read.
    Codex homes share one sessions folder whose newest row names no account: Codex reads only Orca's."""
    found = window_readings(row, now)
    if not found:
        return None, None
    out = {w: (0.0 if r and r <= now else p) for w, (p, r) in found.items()}
    return out.get("five_hour", 0.0), out.get("weekly", None if row["agent"] == "grok" else 0.0)


def window_readings(row, now, since=None):
    """Each window's (used %, reset) from the newest reading that has it; `since` keeps only later readings."""
    readings = account_usage.orca_usage(now, row["host"])
    key = account_usage.orca_key(row, now)
    shared = row["agent"] == "codex" or row["host"] != "local"
    found = [r for r in (readings.get(key), None if shared else account_usage.file_usage(row))
             if r and (since is None or float(r[0]) > since)]
    out = {}
    for _at, read in sorted(found, key=lambda r: float(r[0])):
        out.update({w: (float(p), float(r) if r else None) for p, r, w in read})
    return out


def usage_handoffs(host):
    return (account_usage.load_json(HOLDS.with_name("usage-handoffs.json")) or {}).get(host, {})


def usage_handoff(row, host, now):
    """The account's unexpired limit record, or None. A reading taken after the record that shows
    its window open again contradicts it: the record is dropped. Records without `at` only expire."""
    record = usage_handoffs(host).get(row["id"])
    if not record or now >= record["until"]:
        return None
    if "at" in record:
        window, least = ("weekly", MIN_LEFT_WEEKLY) if record["window"] == "weekly" else ("five_hour", MIN_LEFT_5H)
        fresh = window_readings(row, now, since=record["at"]).get(window)
        if fresh and (100 - fresh[0] >= least or (fresh[1] and fresh[1] <= now)):
            with edit_holds(HOLDS.with_name("usage-handoffs.json")) as records:
                if records.get(host, {}).get(row["id"]) == record:
                    # A new dict: edit_holds compares against a shallow copy and saves only a changed one.
                    records[host] = {a: r for a, r in records[host].items() if a != row["id"]}
            return None
    return record


def record_usage_handoff(cfg, host, account, now, why):
    row = next((row for row in cfg["account"] if row["host"] == host and row["id"] == account), None)
    if not row and account != ANTIGRAVITY["id"]:
        return
    plan = LIM.get(row["agent"], {}).get(row.get("plan"), {}) if row else {"handoff_5h": True}
    readings = window_readings(row, now) if row else {}
    five, _ = readings.get("five_hour", (0, None))
    week, weekly_reset = readings.get("weekly", (0, None))
    # Generic limit messages usually mean the session window. The reading can still identify
    # a weekly limit, and a plan without a session window always uses the weekly reset.
    why = why.lower()
    session_hint = any(w in why for w in ("5-hour", "5h", "session"))
    weekly_hint = "weekly" in why
    weekly = ("handoff_5h" not in plan
              or (weekly_hint and not session_hint)
              or (weekly_hint == session_hint and 100 - week < MIN_LEFT_WEEKLY
                  and 100 - five >= MIN_LEFT_5H and (not weekly_reset or weekly_reset > now)))
    window, seconds = ("weekly", 7 * 86400) if weekly else ("five_hour", 5 * 3600)
    _, reset = readings.get(window, (0, None))
    until = reset if reset and reset > now else now + seconds
    with edit_holds(HOLDS.with_name("usage-handoffs.json")) as records:
        active = {a: r for a, r in records.get(host, {}).items() if r["until"] > now}
        record = {"until": until, "window": "weekly" if weekly else "5-hour"}
        if account in active and active[account]["until"] >= until:
            record = active[account]
        # `at` dates the limit hit, so only a later usage reading can contradict the record.
        active[account] = {**record, "at": now}
        records[host] = active


def claude_reason(plan, model, held, five, week, row=None):
    want = "sonnet" if account_usage.family(model) == "sonnet" else "opus"  # Fable counts as Opus
    if five >= plan["handoff_5h"]:
        return f"5-hour {five:.0f}% at handoff {plan['handoff_5h']}%"
    reduced = five > plan["reduced_above_5h"]
    opus = plan["reduced_opus" if reduced else "opus"]
    if "sessions" in plan:
        total = plan["reduced_sessions" if reduced else "sessions"]
        sonnet = total
    else:
        sonnet = plan["reduced_sonnet" if reduced else "sonnet"]
        total = opus + sonnet
    if week >= LIM["weekly"]["claude_sonnet_only"] and want != "sonnet":
        return f"weekly {week:.0f}%: Sonnet only"
    if week >= LIM["weekly"]["one_ticket"]:
        total = min(total, 2)
    count = sum((account_usage.family(m) == "sonnet") == (want == "sonnet") for m in held)
    cap = sonnet if want == "sonnet" else opus
    if row and want in row:  # a row's own cap only lowers its plan's; 0 allows none
        cap = min(cap, row[want])
    if len(held) >= total:
        return f"{len(held)} of {total} sessions"
    if count >= cap:
        return f"{want} {count} of {cap}"
    return None


def codex_reason(plan_name, plan, route, held, five, week):
    weights = plan["weights"]
    if route not in weights:
        return f"no weight for {route} in limits.toml"
    if week >= 100:
        return f"weekly {week:.0f}%: limit reached"
    # The Codex CLI silently swaps gpt-6.2-sol for GPT-6-Luna this close to empty, and the worker stalls (#89).
    if route.startswith("gpt-6.2-sol:") and 100 - week <= SOL_MIN_LEFT_WEEKLY:
        return f"weekly {week:.0f}%: gpt-6.2-sol drops to GPT-6-Luna at {SOL_MIN_LEFT_WEEKLY}% left"
    if "handoff_5h" in plan and five >= plan["handoff_5h"]:  # Pro Lite has no 5-hour limit
        return f"5-hour {five:.0f}% at handoff {plan['handoff_5h']}%"
    if week >= LIM["weekly"]["codex_sol_medium_only"] and route != "gpt-6.2-sol:medium":
        return f"weekly {week:.0f}%: gpt-6.2-sol medium only"
    if week >= LIM["weekly"]["one_ticket"] and len(held) >= 1:
        return f"weekly {week:.0f}%: one worker until the weekly limit"
    # shortcut: an unknown held route weighs 2, until its plan defines a weight
    used = sum(weights.get(r, 2) for r in held)
    if used + weights[route] > plan["capacity"]:
        return f"capacity {used} + {weights[route]} over {plan['capacity']}"
    return None


# A worker started this close to empty hands off within minutes, so starts and restarts skip the account.
MIN_LEFT_5H = 10
MIN_LEFT_WEEKLY = 5
SOL_MIN_LEFT_WEEKLY = 10


def low_quota(plan, five, week):
    if "handoff_5h" in plan and 100 - five < MIN_LEFT_5H:  # Pro Lite has no 5-hour limit
        return f"5-hour {five:.0f}%: under {MIN_LEFT_5H}% left"
    # Codex runs until its weekly hits 100% (operator 2026-11-28); codex_reason keeps it to one worker past one_ticket.
    if 100 - week < MIN_LEFT_WEEKLY and plan not in LIM.get("codex", {}).values():
        return f"weekly {week:.0f}%: under {MIN_LEFT_WEEKLY}% left"
    return None


def seated(row, route):
    """The route a row runs: a Claude row with `opus_as` runs that model/effort for an Opus route."""
    if row.get("opus_as") and route[0] == "claude" and model_name(route[1]).startswith("claude-opus-"):
        return (route[0], *row["opus_as"].split("/"), *route[3:])
    return route


def pick(cfg, agent, model, effort, host, now, holds=None, preferred=None, avoid=()):
    if agent in SLOT_AGENTS and not mac_host(host):
        return None, [f"{agent}: requires the local Mac"]
    if holds is None:
        holds = live_holds(host)
    if agent == "antigravity":
        used = sum(h["account"] == ANTIGRAVITY["id"] for h in holds)
        cap = LIM["antigravity"]["sessions"]
        if (handoff := usage_handoffs(host).get(ANTIGRAVITY["id"])) and handoff["until"] > now:
            return None, [f"waiting for {handoff['window']} reset after usage handoff"]
        if used >= cap:
            return None, [f"{used} of {cap} sessions"]
        if not account_usage.antigravity_available(host, model, now):
            return None, ["model unavailable in the current agy login"]
        return {**ANTIGRAVITY, "host": host}, []
    route = f"{model}:{effort}"
    why = []
    # A plan's prefer_models go there first; every other model tries that plan's accounts last.
    def rank(row):
        prefer = LIM.get(agent, {}).get(row.get("plan"), {}).get("prefer_models")
        return row["id"] != preferred, 0 if prefer and model in prefer else 2 if prefer else 1
    for row in sorted(cfg["account"], key=rank):
        if row["agent"] != agent or row["host"] != host or not row["enabled"]:
            continue
        name = row["label"]
        handoff = agent != "cursor" and usage_handoff(row, host, now)
        if handoff:
            why.append(f"{name}: waiting for {handoff['window']} reset after usage handoff")
            continue
        if agent in SLOT_AGENTS:
            if agent == "grok":
                _, week = windows(cfg, row, now)
                if week is None:
                    why.append(f"{name}: weekly usage never read by Orca")
                    continue
                if reason := past_handoff(row, None, week):
                    why.append(f"{name}: {reason}")
                    continue
            used = sum(h["account"] == row["id"] for h in holds)
            if used >= row["slots"]:
                why.append(f"{name}: {used} of {row['slots']} sessions")
                continue
            return row, why
        plan = LIM.get(agent, {}).get(row.get("plan"))
        if plan is None:
            why.append(f"{name}: no {agent}.{row.get('plan')} plan in limits.toml")
            continue
        runs = seated(row, (agent, model, effort))[1]
        if model_name(runs) in avoid:
            why.append(f"{name}: runs {runs}, the coder's model")
            continue
        if agent == "claude" and "fable" in runs and row["plan"] != "max" and not row.get("opus_as"):
            why.append(f"{name}: Fable runs only on Max")
            continue
        five, week = windows(cfg, row, now)
        if five is None:
            why.append(f"{name}: usage never read; run it once by hand to read it")
            continue
        if max(five, week) >= 100:
            why.append(f"{name}: limit reached (5-hour {five:.0f}%, weekly {week:.0f}%)")
            continue
        low = low_quota(plan, five, week)
        if low:
            why.append(f"{name}: {low}")
            continue
        mine = [h for h in holds if h["account"] == row["id"]]
        if agent == "claude":
            reason = claude_reason(plan, model, [h["model"] for h in mine], five, week, row)
        else:
            held = [f"{h['model']}:{h['effort']}" for h in mine]
            reason = codex_reason(row["plan"], plan, route, held, five, week)
        if reason:
            why.append(f"{name}: {reason}")
            continue
        return row, why
    return None, why


def past_handoff(row, five, week):
    """Why this account must stop taking work now, or None."""
    if row["agent"] == "cursor":
        return None
    if row["agent"] == "grok":
        if week is not None and week >= LIM["grok"]["weekly_stop"]:
            return f"weekly {week:.0f}%"
        return None
    plan = LIM.get(row["agent"], {}).get(row.get("plan")) or {}
    if max(five or 0, week or 0) >= 100:
        return f"limit reached (5-hour {five or 0:.0f}%, weekly {week or 0:.0f}%)"
    if "handoff_5h" in plan and (five or 0) >= plan["handoff_5h"]:
        return f"5-hour {five:.0f}%"
    if "weekly_handoff" in plan and (week or 0) >= plan["weekly_handoff"]:
        return f"weekly {week:.0f}%"
    return None


ROADMAP = Path.home() / ".orca/bots/subaru-2/roadmap/data.json"


def ready_tickets(data):
    """Open Tasks with no open blocker that no agent works on and nobody parked for later."""
    return [i for i in data["issues"] if i["open"] and i["kids"] == 0 and i.get("type") != "Feature"
            and not i["blockers"] and not i["later"] and i.get("ms") != "Later"
            and i.get("status") != "In Progress" and not i.get("agent")]


def fill(cfg, host, now, data):
    """Ready tickets and whether any worker seat is free."""
    ready = ready_tickets(data)
    routes = (("claude", "claude-sonnet-5-5", "medium"), ("codex", "gpt-6.2-sol", "medium"),
              ("grok", "grok-4.7", "high"), ("cursor", "grok-4.7-high", "high"))
    seat = any(pick(cfg, *route, host, now)[0] for route in routes)
    return ready, seat


def due(cfg, host, now):
    """Live holds whose account is past its handoff point, as (label, terminal, why)."""
    holds = json.loads(HOLDS.read_text()) if HOLDS.exists() else {}
    alive = {h for h in live_handles(host)} if holds else set()
    rows = {r["id"]: r for r in cfg["account"] if r["host"] == host}
    found = []
    for handle, rec in holds.items():
        row = rows.get(rec["account"])
        if rec["host"] != host or handle not in alive or row is None:
            continue
        if row["agent"] == "cursor" or (row["agent"] == "grok" and not mac_host(host)):
            continue
        why = past_handoff(row, *windows(cfg, row, now))
        if why:
            found.append((row["label"], handle, why))
    return found


class NoSeat(RuntimeError):
    def __init__(self, reasons):
        self.reasons = reasons or ["no configured seat for this route and host"]
        super().__init__(", ".join(self.reasons))


def route_text(route):
    return "/".join(route[:3])


def effective_route(launch):
    agent = launch.get("agent")
    return agent, launch.get("model"), "-" if agent == "antigravity" else launch.get("effort")


def model_name(model):
    return re.sub(r"-(?:low|medium|high|xhigh|max|ultra)$", "", model or "")


def sonnet_only(models):
    return bool(models) and all(model_name(model).startswith("claude-sonnet-") for model in models)


def routes_for(role, named, tier=""):
    ui, hard = (re.search(rf"\b{word}\b", tier, re.I) for word in ("ui", "hard"))
    chain = {"coder": "ui_coder" if ui else "backend_coder",
             "reviewer": "hard_reviewer" if hard else "reviewer", "loop_worker": "loop_worker"}.get(role)
    routes = [named]
    for entry in LIM["chains"].get(chain, ()):
        if entry == "wait":
            break
        route = tuple(entry.split("/"))
        if len(named) == 4:
            route += (None,)
        if all(previous[:3] != route[:3] for previous in routes):
            routes.append(route)
    return routes


def choose(cfg, routes, host, now, *, holds=None, prefer=None, avoid=()):
    reasons = []
    labels = [r["label"] + ": " for r in cfg.get("account", ()) if r.get("label")]
    for route in routes:
        options = {"holds": holds} if holds is not None else {}
        if avoid:
            options["avoid"] = avoid
        if prefer and route[:3] == prefer[0][:3]:
            options["preferred"] = prefer[1]
        row, why = pick(cfg, *route[:3], host, now, **options)
        if row:
            return row, seated(row, route), reasons
        # Account labels belong in internal diagnostics, not public issue comments.
        public = [next((r.removeprefix(label) for label in labels if r.startswith(label)), r) for r in why]
        reasons.append(f"{route_text(route)}: " + ", ".join(dict.fromkeys(public or ["no configured seat"])))
    return None, None, reasons


def fallback_note(named, route, reason):
    return f"Route: {route_text(route)} (fallback from {route_text(named)}: {reason})" if reason else None


def comment_once(command, repo, issue, note, receipt):
    marker = "<!-- dev-auto-seat-" + hashlib.sha256(receipt.encode()).hexdigest() + " -->"
    comments = command("gh", "api", "--paginate", f"repos/{repo}/issues/{issue}/comments",
                       "--jq", f'.[] | select(.body | contains("{marker}")) | .id')
    if not comments.strip():
        command("gh", "api", "-X", "POST", f"repos/{repo}/issues/{issue}/comments", "-f", f"body={note}\n\n{marker}")


def wait_for_seat(command, repo, issue, role, reasons, now, notify):
    path = STATE / "seat-waits.json"
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    key = f"{repo}#{issue}/{role}"
    with edit_holds(path) as waits:
        waits.setdefault(key, {"since": now, "request": str(uuid.uuid4())})
    with edit_holds(path) as waits:
        entry = waits.get(key)
        if entry is None:
            return
        note = "Waiting: no seat (" + "; ".join(reasons) + ")"
        if not entry.get("commented"):
            comment_once(command, repo, issue, note, entry["request"])
            entry = waits[key] = {**entry, "commented": True}
        if not entry.get("mailed") and now - entry["since"] >= 3600:
            notify(note, entry["request"])
            waits[key] = {**entry, "mailed": True}


def clear_wait(repo, issue, role):
    path = STATE / "seat-waits.json"
    if path.exists():
        with edit_holds(path) as waits:
            waits.pop(f"{repo}#{issue}/{role}", None)


@contextmanager
def host_lock(host, *, blocking=True):
    if not re.fullmatch(r"[\w.-]+", host):
        raise ValueError("use the configured host name for --host")
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (STATE / f"seat-{host}.lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield lock


def select_account(account_command, agent, target):
    account_command("account", "select", "--agent", agent, "--account", target)
    if account_command("account", "list")[agent]["activeAccountId"] != target:
        raise ValueError(f"{agent} account selection changed")


def restore_selection(lock, account_command):
    # The lock file keeps the previous selection across a process exit or failed restore.
    lock.seek(0)
    if saved := lock.read():
        select_account(account_command, *json.loads(saved))
        lock.truncate(0)
        lock.flush()
        os.fsync(lock.fileno())


def restore(host, agent, prior, runtime):
    """Settle account restores persisted in tick state before seat.py owned the selection."""
    with host_lock(host) as lock:
        restore_selection(lock, runtime)
        select_account(runtime, agent, prior)


def account_command(host, runtime):
    return runtime if host == "local" else lambda _, *args: account_usage.remote_account(host, *args)


def recover_selection(host, runtime):
    try:
        with host_lock(host, blocking=False) as lock:
            restore_selection(lock, account_command(host, runtime))
    except BlockingIOError:
        pass


def recover_local_selection(runtime):
    recover_selection("local", runtime)


def start_identity(receipt):
    terminals = [effect["id"] for effect in receipt.get("effects", [])
                 if effect.get("kind") == "terminal" and effect.get("role") == "agent" and effect.get("id")]
    if not receipt.get("dispatchId") or len(terminals) != 1:
        raise ValueError("incomplete worker start receipt")
    return receipt["dispatchId"], terminals[0]


class ClaimTaken(RuntimeError):
    pass


class ClaimRefused(ClaimTaken):
    """Admission refused because the ticket is no longer open."""


REPOS = ("hr-relay", "dot-agents")
PROVISIONAL_CLAIM_TTL = 10 * 60


def claim_ref(issue):
    return f"refs/claims/{issue}"


def claim_line(repo, issue, sha):
    """The brief's last line; the worker reads the claim back from julianthant/<repo> before it starts."""
    return f"Claim: julianthant/{repo} {claim_ref(issue)} {sha}"


def repo_git(path):
    def git(*args):
        return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, text=True,
                              timeout=90).stdout
    return git


def checkout_git(checkout, repo):
    git = repo_git(checkout)
    if not re.search(rf"[:/]julianthant/{repo}(\.git)?$", git("remote", "get-url", "origin").strip()):
        raise ValueError(f"{checkout} is not a checkout of julianthant/{repo}")
    return git


def claim_remote(git, repo):
    """Claims live on the issue's repository: the checkout's origin URL with that repository's name."""
    url = git("remote", "get-url", "origin").strip()
    swapped, found = re.subn(r"(julianthant/)(?:hr-relay|dot-agents)((?:\.git)?/?)$", rf"\g<1>{repo}\g<2>", url)
    if not found:
        raise ValueError(f"origin {url} is not julianthant/hr-relay or julianthant/dot-agents")
    return swapped


def read_claims(git, remote="origin"):
    """Every claim on the remote as {issue: sha}."""
    return {int(ref.rpartition("/")[2]): sha for sha, ref in
            (line.split() for line in git("ls-remote", remote, "refs/claims/*").splitlines())
            if ref.rpartition("/")[2].isdigit()}


def claim_fields(git, sha):
    headers, _, message = git("cat-file", "commit", sha).partition("\n\n")
    try:
        fields = json.loads(message.partition("\n\n")[2])
    except ValueError:
        fields = None
    fields = fields if isinstance(fields, dict) else {}
    if fields.get("admitted") is True:
        fields["admitted"] = sum(line.startswith("parent ") for line in headers.splitlines()) == 1
    return dict(fields, sha=sha)


def read_claim(git, issue, remote="origin"):
    """The claim on the remote as its message fields plus `sha`, or None when the ticket is unclaimed."""
    listed = git("ls-remote", remote, claim_ref(issue)).split()
    if not listed:
        return None
    git("fetch", "--no-tags", remote, claim_ref(issue))
    return claim_fields(git, listed[0])


def list_open_issues(repo):
    endpoint = f"repos/julianthant/{repo}/issues?state=open&per_page=100"
    found = subprocess.run(["gh", "api", "--paginate", "--slurp", endpoint],
                           check=True, capture_output=True, text=True, timeout=90).stdout
    return {i["number"] for page in json.loads(found) for i in page if "pull_request" not in i}


def claim(git, repo, issue, *, open_issues=None, **fields):
    """Publish a provisional claim, then advance its ref after confirming the issue is open."""
    remote = claim_remote(git, repo)
    body = dict(fields, repo=repo, issue=issue, time=int(time.time()), nonce=uuid.uuid4().hex, admitted=False,
                request=str(uuid.uuid4()))
    tree = git("hash-object", "-t", "tree", "-w", "/dev/null").strip()

    def commit(fields, *parent):
        return git("-c", "user.name=dev-auto", "-c", "user.email=dev-auto@localhost", "commit-tree", tree,
                   *parent, "-m", f"claim #{issue}", "-m", json.dumps(fields, sort_keys=True)).strip()

    ref = claim_ref(issue)
    sha = commit(body)
    push_error = None
    try:
        git("push", "--quiet", remote, f"{sha}:{ref}")
    except (OSError, RuntimeError, subprocess.SubprocessError) as e:
        push_error = e  # The read-back decides whether the push took effect.

    cleanup = True
    # All starts use one controller. Keep validation, admission and refusal cleanup under the same lock.
    with host_lock("claim-admission"):
        try:
            held = read_claim(git, issue, remote)
            if not held:
                details = (getattr(push_error, "stderr", None) or str(push_error)).strip() if push_error else ""
                raise RuntimeError(f"#{issue}: claim push failed" + (f": {details}" if details else "")) from push_error
            if held["sha"] != sha:
                cleanup = False
                raise ClaimTaken(f"#{issue} is already claimed by {held['sha']}")
            if issue not in (open_issues or list_open_issues)(repo):
                raise ClaimRefused(f"#{issue}: published claim is no longer live")
            record = dict(body, admitted=True)
            accepted = commit(record, "-p", sha)
            try:
                git("push", "--quiet", f"--force-with-lease={ref}:{sha}", remote, f"{accepted}:{ref}")
            except (OSError, RuntimeError, subprocess.SubprocessError):
                if git("ls-remote", remote, ref).split() != [accepted, ref]:
                    raise
            return dict(record, sha=accepted)
        except Exception as exc:
            if cleanup:
                try:
                    release_claim(git, issue, sha, remote)
                except (OSError, RuntimeError, subprocess.SubprocessError) as release_error:
                    exc.add_note(f"release {ref} {sha} pending: {release_error}")
            raise


def owned_claim(git, issue, sha, remote="origin", *, repo=None):
    held = read_claim(git, issue, remote)
    if (not sha or not held or held["sha"] != sha or held.get("issue") != issue or not held.get("request")
            or (repo is not None and held.get("repo") != repo)):
        raise ClaimTaken(f"#{issue}: {claim_ref(issue)} is not the claim {sha or '(none)'}")
    if held.get("admitted") is not True:
        raise ClaimTaken(f"#{issue}: claim {sha} was not admitted")
    return held


def release_claim(git, issue, sha, remote="origin"):
    git("push", "--quiet", f"--force-with-lease={claim_ref(issue)}:{sha}", remote, ":" + claim_ref(issue))


def last_spec_line(spec):
    return (spec or "").rstrip("\r\n").rsplit("\n", 1)[-1]


def start_claim(issue, spec, admission=None):
    line = last_spec_line(spec)
    if admission is None:
        match = re.fullmatch(rf"Claim: julianthant/(hr-relay|dot-agents) {claim_ref(issue)} ([0-9a-f]{{40}})", line)
        if not match:
            raise ClaimTaken(f"#{issue}: coder brief must end with its exact Claim line")
        repo, sha = match.groups()
        git, remote = repo_git(HERE), f"https://github.com/julianthant/{repo}.git"
    else:
        git, repo, remote, sha = admission
        expected = claim_line(repo, issue, sha)
        if line != expected:
            raise ClaimTaken(f"#{issue}: coder brief does not name {expected}")
    return owned_claim(git, issue, sha, remote, repo=repo)


def attempt_request(claim, retry_of):
    return str(uuid.uuid5(uuid.UUID(claim["request"]), "retry:" + retry_of)) if retry_of else claim["request"]


def record_hold(rec):
    agent, model, effort = rec["route"][:3]
    with edit_holds(Path(rec["holds"])) as holds:
        return holds.setdefault(rec["terminal"], dict(account=rec["account"], label=rec["label"], agent=agent,
                                model=model, effort=effort, host=rec.get("host", "local"), at=rec["time"]))


def start(cfg, role, issue, host, route, *, runtime, worker_args, holds_path=None, reserved=(),
          before_start=None, retry_request=None, tier="", coder_models=(), allow_named=False, candidates=None, prefer=None,
          request=None, admission=None, task_spec=None, replaces=None):
    """Pick and start under the host lock. Prepare durable caller state with the chosen row before Orca starts.
    A claim's `request` goes to Orca as --retry-request; a repeat call starts on the account and route its first
    attempt recorded, so Orca replays that attempt instead of starting a second worker."""
    if role not in ROLES or (issue is not None and issue < 1):
        raise ValueError("start needs a worker role and positive issue number")
    path = holds_path or HOLDS
    requests_path = path.with_name("seat-requests.json")
    account = account_command(host, runtime)

    def launch(selected):
        agent, model, effort = selected[:3]
        args = worker_args(selected) if callable(worker_args) else worker_args
        return ("orchestration", "worker-start", *(("--on", host) if host != "local" else ()),
                *args, "--agent", agent, "--model", model,
                *(("--effort", effort) if agent != "antigravity" else ()), "--full")

    with host_lock(host) as lock:
        if role == "coder":
            def option(flag):
                return worker_args[worker_args.index(flag) + 1] if flag in worker_args else None

            held_claim = start_claim(issue, task_spec if "--task" in worker_args else option("--spec"), admission)
            retry_of = option("--retry-of")
            if retry_of and retry_request:
                raise ValueError("a replacement needs --retry-of without --retry-request")
            if request is not None or retry_request is not None:
                expected_request = attempt_request(held_claim, retry_of or replaces)
                if any(key is not None and key != expected_request for key in (request, retry_request)):
                    raise ValueError("worker request does not match its admitted claim and attempt")
        restore_selection(lock, account)
        if retry_request:
            # Orca replays the earlier receipt. Its worker used the earlier account.
            result = runtime(*launch(route), "--retry-request", retry_request)
            dispatch, terminal = start_identity(result)
            with edit_holds(requests_path) as requests:
                pending = requests.get(retry_request)
                held = (account_usage.load_json(path) or {}).get(terminal)
                if not held and pending:
                    if pending["host"] == host and tuple(pending["route"][:3]) == route[:3]:
                        held = record_hold(dict(pending, terminal=terminal, holds=path))
                if not held or held["host"] != host or (held["agent"], held["model"], held["effort"]) != route[:3]:
                    raise ValueError(f"Orca replayed {dispatch}, but its account for this host and route is unknown")
                receipt = dict(account=held["account"], label=held["label"], route=route, dispatch=dispatch,
                               terminal=terminal, turn_observed=result.get("turnStart") == "observed")
                if role == "coder":
                    receipt["route"] = tuple(pending["route"]) if pending else (*route[:3], None)
                    receipt["fallback"] = pending.get("fallback") if pending else None
                    requests[retry_request] = dict(pending or held, **receipt)
                else:
                    requests.pop(retry_request, None)
            return receipt
        # The host lock also covers the later reservation of this attempt.
        earlier = None
        if request:
            with edit_holds(requests_path) as requests:
                recorded = requests.copy()
            request = request(recorded) if callable(request) else request
            earlier = recorded.get(request)
        if earlier and earlier.get("dispatch"):
            return dict(earlier, route=tuple(earlier["route"]))
        named = route
        used = {model_name(model) for model in coder_models} if role == "reviewer" else set()
        if earlier:
            if earlier["host"] != host:
                raise ValueError(f"request {request} started on {earlier['host']}")
            row, route, fallback = dict(id=earlier["account"], label=earlier["label"]), tuple(earlier["route"]), \
                earlier["fallback"]
            if model_name(route[1]) in used:
                raise ValueError("the pending reviewer uses a model that has coded this issue")
        else:
            held = live_holds(host, path, reserved)
            if candidates is None:
                candidates = routes_for(role, named, tier)
            pairing = allow_named and named[1] == "claude-sonnet-5-5" and sonnet_only(used)
            candidates = [candidate for candidate in candidates
                          if model_name(candidate[1]) not in used or (pairing and candidate == named)]
            row, route, reasons = choose(cfg, candidates, host, time.time(), holds=held, prefer=prefer, avoid=used)
            if row is None:
                raise NoSeat(reasons)
            fallback = None
        agent = route[0]
        if route != seated(row, named) and not earlier:
            first = route_text(named) + ": "
            fallback = next((reason.removeprefix(first) for reason in reasons if reason.startswith(first)),
                            "reviewer model already used by the coder"
                            if model_name(named[1]) in used else "named route unavailable")
        managed = agent not in (*SLOT_AGENTS, "antigravity")
        if managed:
            prior = account("account", "list")[agent]["activeAccountId"]
            if not prior:
                raise ValueError(f"could not read the active {agent} account on {host}")
            if prior != row["id"]:
                lock.write(json.dumps([agent, prior]))
                lock.flush()
                os.fsync(lock.fileno())
        receipt = None
        try:
            if managed and prior != row["id"]:
                select_account(account, agent, row["id"])
            if before_start:
                before_start(row, route, fallback)
            hold = dict(account=row["id"], label=row["label"], route=route, host=host, time=int(time.time()),
                        fallback=fallback)
            if request:
                with edit_holds(requests_path) as requests:
                    requests.setdefault(request, hold)
            try:
                result = runtime(*launch(route), *(("--retry-request", request) if request else ()))
            except RuntimeError as exc:
                if request_id := getattr(exc, "request_id", None):
                    with edit_holds(requests_path) as requests:
                        requests[request_id] = hold
                raise
            dispatch, terminal = start_identity(result)
            recorded = record_hold(dict(hold, terminal=terminal, holds=path))
            receipt = dict(account=recorded["account"], label=recorded["label"], route=route,
                           dispatch=dispatch, terminal=terminal, fallback=fallback,
                           turn_observed=result.get("turnStart") == "observed")
            if request:
                with edit_holds(requests_path) as requests:
                    requests[request] = dict(hold, **receipt)
        finally:
            failure = sys.exc_info()[1]
            try:
                restore_selection(lock, account)
            except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
                details = f"account restore pending on {host}: {exc}"
                if failure is not None:
                    failure.add_note(details)
                elif receipt is not None:
                    receipt["restore_error"] = details
                else:
                    raise
        return receipt


def reviewer_base(repo, number, branch, body, sha):
    from sweep import OWNER, command, section

    branch_line = section(body, "Branch")
    if expected := re.search(r"\btask/[\w-]+/[\w-]+", branch_line):
        if expected[0] != branch:
            raise ValueError(f"#{number}: checkout must be on {expected[0]}")
    if repo == "dot-agents" or "dot-agents" in branch_line:
        return "origin/main"
    if target := re.search(r"\bPR into\s+`?(?:origin/)?([\w./-]+)", branch_line, re.I):
        return "origin/" + target[1].rstrip(".")
    if "development" in branch_line and "feature/" not in branch_line:
        return "origin/development"
    if not branch_line:
        slug = f"{OWNER}/{repo}"
        pages = json.loads(command("gh", "api", "--method", "GET", "--paginate", "--slurp",
                                   f"repos/{slug}/pulls", "-f", "state=open", "-f", f"head={OWNER}:{branch}"))
        bases = {pr["base"]["ref"] for page in pages for pr in page
                 if pr["head"]["sha"] == sha and (pr["head"]["repo"] or {}).get("full_name") == slug}
        if len(bases) > 1:
            raise ValueError(f"#{number}: multiple PR bases for {sha}")
        if bases:
            return "origin/" + bases.pop()
    return "origin/feature/" + branch.split("/")[1]


def review_request(repo, issue, branch, sha):
    from sweep import github_state

    workflow, event = github_poller.task_workflow(repo)
    runs = github_state("runs", repo=repo, sha=sha, event=event, workflow=workflow, waiting="1")
    run = max((run for run in runs if (run["head_sha"], run["head_branch"], run["event"]) == (sha, branch, event)
               and github_poller.workflow_matches(run, workflow)), key=github_poller.run_order, default=None)
    if not run or (run["status"], run["conclusion"]) != ("completed", "success"):
        raise ValueError(f"Task CI is not green for {sha}")

    def roadmap_comments():
        page = 1
        while True:
            comments = github_state("comments", repo=repo, number=issue, page=page)
            yield from comments
            if len(comments) < 100:
                break
            page += 1

    require_review_comment(roadmap_comments(), sha)


def require_review_comment(comments, sha):
    from sweep import REVIEW_REQUEST, REVIEW_VERDICT

    latest = None
    for entry in comments:
        if entry["author_association"] not in ("OWNER", "MEMBER", "COLLABORATOR"):
            continue
        body = entry["body"].strip()
        if match := REVIEW_REQUEST.fullmatch(body):
            if latest is None or entry["id"] > latest[0]:
                latest = entry["id"], match[1]
        if (verdict := REVIEW_VERDICT.fullmatch(body.split("\n", 1)[0].rstrip("\r"))) and verdict[2] == sha:
            raise ValueError(f"{sha} already has a review verdict")
    if not latest or latest[1] != sha:
        raise ValueError(f"no current trusted review request for {sha}")


def reviewer_start(cfg, args, body, run):
    from sweep import (OWNER, command, fleet_workers, recorded_coder_models, remember_coder_models,
                       review_route, section, task_identity, task_role, worker_settings)

    sha, sender, coder = args.review_sha, getattr(args, "from"), args.coder_dispatch
    checkout = args.checkout.resolve()
    git = checkout_git(checkout, args.repo)
    held = owned_claim(git, args.issue, args.claim, repo=args.repo)
    show = run("orchestration", "worker-show", "--dispatch", coder, "--full")
    dispatch = show["dispatch"]
    if (os.environ.get("ORCA_TERMINAL_HANDLE", sender) != sender or
            (dispatch["id"], dispatch["assigneeHandle"], dispatch["status"]) != (coder, sender, "dispatched")):
        raise ValueError("review start must come from the live coder Dispatch")
    run_id = dispatch["runId"]
    tasks = run("orchestration", "task-list", "--run", run_id, "--full")["tasks"]
    task = next((task for task in tasks if task["id"] == dispatch["taskId"]), {})
    if task_role(task) != "coder" or last_spec_line(task.get("spec")) != claim_line(args.repo, args.issue, held["sha"]):
        raise ClaimTaken("coder Dispatch does not own this issue's claim")
    options = (show.get("worker") or {}).get("startOptions") or {}
    model = (((options.get("launch") or {}).get("effective")) or {}).get("model")
    if not model:
        raise ValueError("coder Dispatch has no confirmed model")

    branch = git("branch", "--show-current").strip()
    if not re.fullmatch(r"task/[\w-]+/[\w-]+", branch):
        raise ValueError("review requires the ticket's task branch")
    base = reviewer_base(args.repo, args.issue, branch, body, sha)
    ref = "refs/heads/" + branch
    if git("rev-parse", "HEAD").strip() != sha or git("ls-remote", "origin", ref).split() != [sha, ref]:
        raise ValueError(f"{sha} is not the current local and published head of {branch}")
    review_request(args.repo, args.issue, branch, sha)
    if not (route := review_route(body)):
        raise ValueError("issue has no reviewer route")
    repo = f"{OWNER}/{args.repo}"
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    with closing(sqlite3.connect(STATE / "starts.sqlite")) as db, db:
        remember_coder_models(db, repo, args.issue, model)
        models = recorded_coder_models(db, repo, args.issue)

    def prepare(_row, selected, _reason):
        current = run("orchestration", "task-list", "--run", run_id, "--full")["tasks"]
        matching = {task["id"] for task in current if task_role(task) == "reviewer"
                    and task_identity(task) == (args.issue, args.repo)
                    and re.search(rf"\b{sha}\b", task.get("spec") or "")}
        if matching and any(worker["runId"] == run_id and worker["taskId"] in matching
                            and worker["dispatchStatus"] == "dispatched"
                            for worker in fleet_workers(run_id, read=run)):
            raise ValueError(f"a reviewer is already dispatched for {sha}")
        owned_claim(git, args.issue, args.claim, repo=args.repo)
        worker_settings(checkout, selected)

    def worker_args(selected):
        spec = (f"/goal Review {sha} and return its verdict.\n"
                f"{role_prompt(selected[0], 'reviewer')}\n"
                f"Review {repo}#{args.issue} at SHA {sha} against base {base}.\n"
                f"Send worker_done without a recipient to settle your task and notify your coordinator, "
                f"coder Dispatch {coder}; the issue comment is the durable verdict.")
        return ("--from", sender, "--run", run_id, "--worktree", "path:" + str(checkout),
                "--task-title", f"#{args.issue} reviewer {sha}", "--spec", spec)

    def review_attempt(recorded):
        issue_path = f"https://github.com/{repo}/issues/{args.issue}"
        first = request = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{issue_path}/review/{sha}"))
        while previous := recorded.get(request, {}).get("dispatch"):
            prior = run("orchestration", "worker-show", "--dispatch", previous, "--full")["dispatch"]
            if prior["id"] != previous:
                raise ValueError(f"reviewer Dispatch identity mismatch for {previous}")
            if prior["status"] not in ("completed", "failed", "abandoned", "lost"):
                raise ValueError(f"reviewer already started: {previous}")
            request = str(uuid.uuid5(uuid.UUID(request), "replace:" + previous))
        if request != first:
            # The roadmap sample may predate a verdict written just before the reviewer settled.
            pages = json.loads(command("gh", "api", "--paginate", "--slurp",
                                       f"repos/{repo}/issues/{args.issue}/comments?per_page=100"))
            require_review_comment((comment for page in pages for comment in page), sha)
        return request

    receipt = start(cfg, "reviewer", args.issue, args.host, route, runtime=run, worker_args=worker_args,
                    before_start=prepare, request=review_attempt, tier=section(body, "Tier"), coder_models=models)
    return route, receipt


LIM = tomllib.loads(LIMITS.read_text())


def role_prompt(agent, skill):
    # Orca can reuse a Task's spec when a start falls back to another provider.
    slash, dollar = f"/{skill}", f"Role: ${skill}"
    if agent == "claude":
        return f"{slash}\n{dollar}"
    if agent in ("codex", "cursor"):
        return f"{dollar}\n{slash}"
    return f"Role: load the {skill} skill.\n{dollar}\n{slash}"


def main(argv=None):
    p = argparse.ArgumentParser()
    cmds = p.add_subparsers(dest="command", required=True)
    for name in ("due", "fill"):
        cmds.add_parser(name).add_argument("--host", default="local")
    take = cmds.add_parser("claim")
    launch = cmds.add_parser("start")
    launch.add_argument("--role", required=True, choices=ROLES)
    launch.add_argument("--claim", help="the claim commit the coder owns")
    launch.add_argument("--review-sha", help="the green exact head to review")
    launch.add_argument("--coder-dispatch", help="the requesting coder Dispatch")
    for sub in (take, launch):
        sub.add_argument("--issue", required=True, type=int)
        sub.add_argument("--repo", choices=("hr-relay", "dot-agents"), default="hr-relay")
        sub.add_argument("--checkout", type=Path, default=Path("."), help="a checkout of --repo whose origin holds claims")
    launch.add_argument("--host", default="local")
    launch.add_argument("--route")
    brief = launch.add_mutually_exclusive_group()
    brief.add_argument("--task")
    brief.add_argument("--spec-file")
    for flag in ("worktree", "retry-request", "retry-of", "from", "run"):
        launch.add_argument("--" + flag)
    launch.add_argument("--replaces", metavar="DISPATCH",
                        help="a coder's settled Dispatch this new Task replaces, such as a completed one in a FIX round")
    launch.add_argument("--keep-open", action="store_true")
    launch.add_argument("--abandon-previous", action="store_true")
    args = p.parse_args(argv)
    cfg = account_usage.load_config()
    if args.command == "due":
        found = due(cfg, args.host, time.time())
        for label, handle, why in found:
            print(f"{label} {handle} {why}")
        return 0 if found else 1
    if args.command == "fill":
        ready, seat = fill(cfg, args.host, time.time(), json.loads(ROADMAP.read_text()))
        if ready and seat:
            print(f"{len(ready)} ready tickets and a free seat: " + ", ".join(f"#{i['n']}" for i in ready[:10]))
        return 0 if ready and seat else 1
    if args.issue < 1:
        p.error("--issue needs a positive issue number")
    from sweep import OWNER, PROJECT, OrcaError, card_agent, command, github_state, project_meta, runtime, section
    run = partial(runtime, pin_local=False)
    repo = f"{OWNER}/{args.repo}"
    actor = ("--from", getattr(args, "from")) if getattr(args, "from", None) else ()

    @cache
    def agent_card():
        meta = project_meta()
        rows = github_state("agent-issues") if args.repo == "dot-agents" else github_state("issues")["open"]
        issue = next((i for i in rows if i["number"] == args.issue), None)
        cards = issue["projectItems"]["nodes"] if issue else []
        card = next((c for c in cards if c["project"]["number"] == PROJECT and c["project"]["owner"]["login"] == OWNER), {})
        return meta, card, (card.get("agent") or {}).get("text")

    if args.command == "claim" or args.role == "coder":
        try:
            git = checkout_git(args.checkout, args.repo)
            if args.command == "claim":
                held = claim(git, args.repo, args.issue, starter="hand")
            else:
                held = owned_claim(git, args.issue, args.claim, repo=args.repo)
                if args.retry_of and args.retry_request:
                    raise ValueError("a replacement needs --retry-of without --retry-request")
                if args.replaces and (args.retry_of or args.retry_request):
                    raise ValueError("--replaces starts a new Task: drop --retry-of and --retry-request")
                if args.retry_request and args.retry_request != held["request"]:
                    raise ValueError(f"--retry-request {args.retry_request} is not claim {held['sha']}'s request")
                # A replacement is a new attempt on the same claim: its own key, so the first attempt's receipt is not reused.
                request = attempt_request(held, args.retry_of or args.replaces)
        except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
            for reason in (str(exc), *getattr(exc, "__notes__", ())):
                print(reason, file=sys.stderr)
            return 1
        if args.command == "claim":
            print(json.dumps({"ref": claim_ref(args.issue), "sha": held["sha"], "request": held["request"]}))
            return 0
        line = claim_line(args.repo, args.issue, held["sha"])
    if args.role == "reviewer":
        if not args.claim or not args.coder_dispatch or not actor or not re.fullmatch(r"[0-9a-f]{40}", args.review_sha or ""):
            launch.error("reviewer requires --claim, --coder-dispatch, --from and a full lowercase --review-sha")
        if args.host != "local":
            launch.error("start the reviewer from the ticket worktree on its own execution host")
        if any((args.route, args.task, args.spec_file, args.worktree, args.retry_of, args.retry_request, args.run,
                args.replaces, args.keep_open, args.abandon_previous)):
            launch.error("reviewer route, Run, worktree, brief and launch request come from the coder's review request")
        route = None
    else:
        route = tuple((args.route or "").split("/"))
        if len(route) != 3 or not all(route) or route[0] not in ("codex", "claude", "antigravity", *SLOT_AGENTS):
            launch.error("--route needs agent/model/effort")
    if args.abandon_previous and (not args.retry_of or args.retry_request):
        launch.error("--abandon-previous needs --retry-of for a new attempt")
    if route and route[0] == "antigravity":
        route = (*route[:2], "-")
    worker_args = []
    for flag in ("task", "spec-file", "worktree", "retry-of", "from", "run"):
        if value := getattr(args, flag.replace("-", "_")):
            worker_args.extend(("--" + flag, value))
    if not args.task and args.role != "reviewer":
        worker_args.extend(("--task-title", f"#{args.issue} {args.role}"))
        spec = f"Work as the {args.role} for issue {repo}#{args.issue}. Read the issue and follow its brief."
        if args.role == "coder":
            if args.spec_file:
                at = worker_args.index("--spec-file")
                del worker_args[at:at + 2]
                spec = sys.stdin.read() if args.spec_file == "-" else Path(args.spec_file).read_text()
            goal, skill = f"/goal Implement {repo}#{args.issue}.", "worker"
            spec = spec.rstrip("\n") + f"\n\n{line}\n"
            role = None
            # A spec file's own leading lines win, in either order.
            for _ in range(2):
                head, _, rest = spec.partition("\n")
                if head.startswith("/goal "):
                    goal, spec = head, rest.lstrip("\n")
                elif role is None and (head.startswith("Role: ") or head.rstrip(" \t\r") == f"/{skill}"):
                    role, spec = head, rest.lstrip("\n")
                else:
                    break
            spec = f"{goal}\n{role or role_prompt(route[0], skill)}\n{spec}"
            worker_args.extend(("--spec", spec))
        elif not args.spec_file:
            worker_args.extend(("--spec", spec))
    if args.keep_open:
        worker_args.append("--keep-open")
    @cache
    def bound_run():
        if args.role == "reviewer":
            return run("orchestration", "worker-show", "--dispatch", args.coder_dispatch, "--full")["dispatch"]["runId"]
        return args.run or run("orchestration", "run-current", *actor).get("runId")

    def notify(note, request):
        run_id = bound_run()
        if not run_id:
            raise ValueError("seat wait notification needs a bound Run")
        run("orchestration", "send", *actor, "--to", "run:" + run_id, "--type", "status",
            "--subject", f"#{args.issue}: waiting for a {args.role} seat", "--body", note, "--retry-request", request)

    def abandon(*_):
        try:
            run("orchestration", "worker-abandon", "--dispatch", args.retry_of)
        except OrcaError:
            previous = run("orchestration", "worker-show", "--dispatch", args.retry_of, "--full")["dispatch"]
            if previous["status"] not in ("completed", "failed"):
                raise

    task_spec = None
    try:
        if args.role == "coder" and args.task:
            # The worker checks the claim its brief names, so an existing Task must already name this one.
            tasks = run("orchestration", "task-list", *(("--run", args.run) if args.run else actor), "--full")["tasks"]
            task_spec = next((t.get("spec") for t in tasks if t["id"] == args.task), None)
            if last_spec_line(task_spec) != line:
                raise ValueError(f"Task {args.task}'s brief does not name {line}")
        body = ""
        if args.role != "research" and not args.retry_request:
            body = command("gh", "api", f"repos/{repo}/issues/{args.issue}", "--jq", ".body // \"\"")
        if args.role == "reviewer":
            route, receipt = reviewer_start(cfg, args, body, run)
        else:
            receipt = start(cfg, args.role, args.issue, args.host, route, runtime=run, worker_args=worker_args,
                            before_start=abandon if args.abandon_previous else None, retry_request=args.retry_request,
                            request=request if args.role == "coder" else None, replaces=args.replaces,
                            admission=(git, args.repo, "origin", held["sha"]) if args.role == "coder" else None,
                            task_spec=task_spec, tier=section(body, "Tier"))
    except NoSeat as exc:
        if args.role != "research":
            try:
                wait_for_seat(command, repo, args.issue, args.role, exc.reasons, time.time(), notify)
            except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as notice_error:
                print(f"seat wait notification pending: {notice_error}", file=sys.stderr)
        print(exc, file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, RuntimeError, sqlite3.Error, subprocess.SubprocessError) as exc:
        for reason in getattr(exc, "reasons", [str(exc), *getattr(exc, "__notes__", ())]):
            print(reason, file=sys.stderr)
        return 1
    if error := receipt.get("restore_error"):
        print(error, file=sys.stderr)
    print(json.dumps({k: receipt[k] for k in ("label", "route", "dispatch", "terminal")}))
    if args.role != "research":
        try:
            note = fallback_note(route, receipt["route"], receipt.get("fallback"))
            if note or args.role == "reviewer":
                meta, item, text = agent_card()
                if item:
                    agent = card_agent(text, args.role == "reviewer", receipt["label"], receipt["route"])
                    command("gh", "project", "item-edit", "--project-id", meta["id"], "--id", item["id"],
                            "--field-id", meta["fields"]["Agent"]["id"], "--text", agent)
            if note:
                comment_once(command, repo, args.issue, note, receipt["dispatch"])
            clear_wait(repo, args.issue, args.role)
        except (OSError, ValueError, KeyError, RuntimeError, sqlite3.Error, subprocess.SubprocessError) as exc:
            print(f"worker started but route publication failed: {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
