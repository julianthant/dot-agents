"""Select and start Orca workers under a lock for the target host.

  seat.py start --role coder --issue N --host local --route codex/gpt-6.2-sol/high --spec-file PATH
  seat.py due [--host H]

`due` lists live workers on accounts past their handoff point and exits 0 only when there is one,
so an Orca automation can use it as its --precheck and wake the coordinator only then.

`start` applies limits.toml and reports the chosen account and worker identity as JSON.
"""

from contextlib import contextmanager
import argparse
import fcntl
import os
import re
import tempfile
import json
import subprocess
import sys
import time
import tomllib
from functools import partial
from pathlib import Path

import account_usage

HERE = Path(__file__).resolve().parent
LIMITS = HERE.parent / "limits.toml"
HOLDS = account_usage.ACCOUNTS.with_name("holds.json")
STATE = Path.home() / ".local/state/dev-auto"
SLOT_AGENTS = ("grok", "cursor")
ROLES = ("coder", "reviewer", "research")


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
    if not row:
        return
    plan = LIM.get(row["agent"], {}).get(row.get("plan"), {})
    readings = window_readings(row, now)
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


def claude_reason(plan, model, held, five, week):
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
    if len(held) >= total:
        return f"{len(held)} of {total} sessions"
    if count >= cap:
        return f"{want} {count} of {cap}"
    return None


def codex_reason(plan_name, plan, route, held, five, week):
    if plan_name == "prolite":  # operator 2026-12-01: one Astra reviewer at a time, no coders
        if not route.startswith("gpt-6.2-astra:"):
            return f"{route}: gpt-6.2-astra reviewers only"
        if held:
            return f"{len(held)} held: one gpt-6.2-astra reviewer at a time"
        return None
    weights = plan["weights"]
    if route not in weights:
        return f"no weight for {route} in limits.toml"
    if week >= 100:
        return f"weekly {week:.0f}%: limit reached"
    if five >= plan["handoff_5h"]:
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


def low_quota(plan, five, week):
    if "handoff_5h" in plan and 100 - five < MIN_LEFT_5H:  # Pro Lite has no 5-hour limit
        return f"5-hour {five:.0f}%: under {MIN_LEFT_5H}% left"
    # Codex runs until its weekly hits 100% (operator 2026-11-28); codex_reason keeps it to one worker past one_ticket.
    if 100 - week < MIN_LEFT_WEEKLY and plan not in LIM.get("codex", {}).values():
        return f"weekly {week:.0f}%: under {MIN_LEFT_WEEKLY}% left"
    return None


def pick(cfg, agent, model, effort, host, now, holds=None):
    if agent in SLOT_AGENTS and not mac_host(host):
        return None, [f"{agent}: requires the local Mac"]
    if holds is None:
        holds = live_holds(host)
    route = f"{model}:{effort}"
    why = []
    # A plan's prefer_models go there first; every other model tries that plan's accounts last.
    def rank(row):
        prefer = LIM.get(agent, {}).get(row.get("plan"), {}).get("prefer_models")
        return 0 if prefer and model in prefer else 2 if prefer else 1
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
        if agent == "claude" and "fable" in model and row["plan"] != "max":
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
            reason = claude_reason(plan, model, [h["model"] for h in mine], five, week)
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


def recover_local_selection(runtime):
    try:
        with host_lock("local", blocking=False) as lock:
            restore_selection(lock, runtime)
    except BlockingIOError:
        pass


def start_identity(receipt):
    terminals = [effect["id"] for effect in receipt.get("effects", [])
                 if effect.get("kind") == "terminal" and effect.get("role") == "agent" and effect.get("id")]
    if not receipt.get("dispatchId") or len(terminals) != 1:
        raise ValueError("incomplete worker start receipt")
    return receipt["dispatchId"], terminals[0]


def record_hold(rec):
    agent, model, effort = rec["route"][:3]
    with edit_holds(Path(rec["holds"])) as holds:
        return holds.setdefault(rec["terminal"], dict(account=rec["account"], label=rec["label"], agent=agent,
                                model=model, effort=effort, host=rec.get("host", "local"), at=rec["time"]))


def start(cfg, role, issue, host, route, *, runtime, worker_args, holds_path=None, reserved=(),
          before_start=None, retry_request=None):
    """Pick and start under the host lock. Prepare durable caller state with the chosen row before Orca starts."""
    if role not in ROLES or (issue is not None and issue < 1):
        raise ValueError("start needs a worker role and positive issue number")
    agent, model, effort = route[:3]
    path = holds_path or HOLDS
    requests_path = path.with_name("seat-requests.json")
    account = runtime if host == "local" else lambda _, *args: account_usage.remote_account(host, *args)
    launch = ("orchestration", "worker-start", *(("--on", host) if host != "local" else ()),
              *worker_args, "--agent", agent, "--model", model, "--effort", effort, "--full")
    with host_lock(host) as lock:
        restore_selection(lock, account)
        if retry_request:
            # Orca replays the earlier receipt. Its worker used the earlier account.
            result = runtime(*launch, "--retry-request", retry_request)
            dispatch, terminal = start_identity(result)
            with edit_holds(requests_path) as requests:
                held = (account_usage.load_json(path) or {}).get(terminal)
                if not held and (pending := requests.get(retry_request)):
                    if pending["host"] == host and tuple(pending["route"][:3]) == route[:3]:
                        held = record_hold(dict(pending, terminal=terminal, holds=path))
                if not held or held["host"] != host or (held["agent"], held["model"], held["effort"]) != route[:3]:
                    raise ValueError(f"Orca replayed {dispatch}, but its account for this host and route is unknown")
                requests.pop(retry_request, None)
            return dict(account=held["account"], label=held["label"], route=route, dispatch=dispatch,
                        terminal=terminal, turn_observed=result.get("turnStart") == "observed")
        held = live_holds(host, path, reserved)
        row, reasons = pick(cfg, agent, model, effort, host, time.time(), holds=held)
        if row is None:
            raise NoSeat(reasons)
        if agent not in SLOT_AGENTS:
            prior = account("account", "list")[agent]["activeAccountId"]
            if not prior:
                raise ValueError(f"could not read the active {agent} account on {host}")
            if prior != row["id"]:
                lock.write(json.dumps([agent, prior]))
                lock.flush()
                os.fsync(lock.fileno())
        receipt = None
        try:
            if agent not in SLOT_AGENTS and prior != row["id"]:
                select_account(account, agent, row["id"])
            if before_start:
                before_start(row)
            hold = dict(account=row["id"], label=row["label"], route=route, host=host, time=int(time.time()))
            try:
                result = runtime(*launch)
            except RuntimeError as exc:
                if request_id := getattr(exc, "request_id", None):
                    with edit_holds(requests_path) as requests:
                        requests[request_id] = hold
                raise
            dispatch, terminal = start_identity(result)
            recorded = record_hold(dict(hold, terminal=terminal, holds=path))
            receipt = dict(account=recorded["account"], label=recorded["label"], route=route,
                           dispatch=dispatch, terminal=terminal, turn_observed=result.get("turnStart") == "observed")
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


LIM = tomllib.loads(LIMITS.read_text())


def main(argv=None):
    p = argparse.ArgumentParser()
    cmds = p.add_subparsers(dest="command", required=True)
    for name in ("due", "fill"):
        cmds.add_parser(name).add_argument("--host", default="local")
    launch = cmds.add_parser("start")
    launch.add_argument("--role", required=True, choices=ROLES)
    launch.add_argument("--issue", required=True, type=int)
    launch.add_argument("--host", required=True)
    launch.add_argument("--route", required=True)
    brief = launch.add_mutually_exclusive_group()
    brief.add_argument("--task")
    brief.add_argument("--spec-file")
    for flag in ("worktree", "retry-request", "retry-of", "from", "run"):
        launch.add_argument("--" + flag)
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
    route = tuple(args.route.split("/"))
    if len(route) != 3 or not all(route) or route[0] not in ("codex", "claude", *SLOT_AGENTS):
        launch.error("--route needs agent/model/effort")
    if args.issue < 1:
        launch.error("--issue needs a positive issue number")
    if args.abandon_previous and (not args.retry_of or args.retry_request):
        launch.error("--abandon-previous needs --retry-of for a new attempt")
    worker_args = []
    for flag in ("task", "spec-file", "worktree", "retry-of", "from", "run"):
        if value := getattr(args, flag.replace("-", "_")):
            worker_args.extend(("--" + flag, value))
    if not args.task:
        worker_args.extend(("--task-title", f"#{args.issue} {args.role}"))
        if not args.spec_file:
            worker_args.extend(("--spec", f"Work as the {args.role} for issue #{args.issue}. Read the issue and follow its brief."))
    if args.keep_open:
        worker_args.append("--keep-open")
    from tick import OrcaError, runtime
    run = partial(runtime, pin_local=False)

    def abandon(_):
        try:
            run("orchestration", "worker-abandon", "--dispatch", args.retry_of)
        except OrcaError:
            previous = run("orchestration", "worker-show", "--dispatch", args.retry_of, "--full")["dispatch"]
            if previous["status"] not in ("completed", "failed"):
                raise

    try:
        receipt = start(cfg, args.role, args.issue, args.host, route, runtime=run, worker_args=worker_args,
                        before_start=abandon if args.abandon_previous else None, retry_request=args.retry_request)
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
        for reason in getattr(exc, "reasons", [str(exc), *getattr(exc, "__notes__", ())]):
            print(reason, file=sys.stderr)
        return 1
    if error := receipt.get("restore_error"):
        print(error, file=sys.stderr)
    print(json.dumps({k: receipt[k] for k in ("label", "route", "dispatch", "terminal")}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
