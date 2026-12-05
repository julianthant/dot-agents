import io
import json
import uuid
import os
import shlex
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import seat as pick

assert pick.role_prompt("antigravity", "reviewer").splitlines() == [
    "Role: load the reviewer skill.", "Role: $reviewer", "/reviewer",
]

pro, mx = pick.LIM["claude"]["pro"], pick.LIM["claude"]["max"]
plus, lite = pick.LIM["codex"]["plus"], pick.LIM["codex"]["prolite"]
S, O = "claude-sonnet-5-5", "claude-opus-5-5"
c = pick.claude_reason

# Pro: 2 Opus + 2 Sonnet; above 60% 5-hour 1 + 1; hands off at 95%.
assert c(pro, S, [O, O, S], 10, 0) is None
assert c(pro, O, [O, O], 10, 0) == "opus 2 of 2"
assert c(pro, S, [S], 61, 0) == "sonnet 1 of 1"
assert c(pro, O, [], 95, 0).startswith("5-hour 95%")
# Max: 8 sessions, 6 Opus; above 90% half; hands off at 97%.
assert c(mx, O, [O] * 5, 50, 0) is None
assert c(mx, O, [O] * 6, 50, 0) == "opus 6 of 6"
assert c(mx, S, [O] * 4, 91, 0) == "4 of 4 sessions"
assert c(mx, S, [], 97, 0).startswith("5-hour 97%")
# Weekly: 90% one ticket (2 sessions), 97% Sonnet only.
assert c(mx, S, [S, S], 10, 90) == "2 of 2 sessions"
assert c(pro, O, [], 10, 97) == "weekly 97%: Sonnet only"
assert c(pro, S, [], 10, 97) is None

x = pick.codex_reason
M, H = "gpt-6.2-sol:medium", "gpt-6.2-sol:high"
assert x("plus", plus, M, [M, M, M], 0, 0) is None
assert x("plus", plus, H, [M, M, M], 0, 0) == "capacity 3 + 2 over 4"
assert x("plus", plus, M, [], 95, 0).startswith("5-hour 95%")
# Operator 2026-11-28: Codex runs any effort until 100% weekly, one worker per account from one_ticket on.
assert x("plus", plus, H, [], 0, 89) is None
assert x("plus", plus, H, [], 0, 100) == "weekly 100%: limit reached"
# A review goes through the same account picker as a coder start, under the claim of its sender.
def test_coder_review_start():
    sha = "a" * 40
    claim_sha = "b" * 40
    branch = "task/dev-auto/coder-starts-reviewer"
    repo = "julianthant/dot-agents"
    issue = 165
    claim = pick.claim_line("dot-agents", issue, claim_sha)
    body = (f"Branch: {branch}. PR into main.\n"
            "Coder: codex / gpt-6.2-sol / high\n"
            "Reviewer: codex / gpt-6.2-sol / xhigh")
    coder = {"id": "coder-task", "spec": f"Role: $worker\n\n{claim}"}
    reviewer = {"id": "review-task", "task_title": f"#165 reviewer {sha} 1",
                "spec": f"Role: $reviewer\nReview {repo}#165 at SHA {sha} against base origin/main."}
    dispatch = {"id": "coder-dispatch", "runId": "run", "taskId": coder["id"],
                "status": "dispatched", "assigneeHandle": "coder-pane"}
    worker = {"startOptions": {"launch": {"effective": {"model": "gpt-6.2-sol"}}}}
    for scenario in ("wrong-issue", "missing-claim", "wrong-sender", "red-ci", "live-reviewer", "launch"):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            starts = []
            args = ["start", "--role", "reviewer", "--repo", "dot-agents", "--issue", str(issue),
                    "--claim", claim_sha, "--checkout", str(root), "--host", "local",
                    "--from", "other-pane" if scenario == "wrong-sender" else "coder-pane",
                    "--coder-dispatch", "coder-dispatch", "--review-sha", sha]
            tasks = [{**coder, "spec": coder["spec"].replace("165", "166")} if scenario == "wrong-issue" else coder]
            if scenario == "live-reviewer":
                tasks.append(reviewer)

            def runtime(*argv, **kwargs):
                match argv[:2]:
                    case "orchestration", "worker-show":
                        return {"dispatch": dispatch, "worker": worker}
                    case "orchestration", "task-list":
                        return {"tasks": tasks}
                    case "orchestration", "worker-list":
                        return {"workers": [{"runId": "run", "taskId": reviewer["id"], "dispatchStatus": "dispatched"}],
                                "page": {"hasMore": False}}
                    case "account", "list":
                        return {"claude": {"activeAccountId": "seat"}}
                    case "orchestration", "worker-start":
                        starts.append(argv)
                        return {"dispatchId": "review-dispatch",
                                "effects": [{"kind": "terminal", "role": "agent", "id": "review-pane"}]}
                raise AssertionError(argv)

            def roadmap(source, **kwargs):
                if source == "runs":
                    assert kwargs["sha"] == sha
                    return [{"head_sha": sha, "head_branch": branch, "event": "pull_request",
                             "path": ".github/workflows/tests.yml", "status": "completed",
                             "conclusion": "failure" if scenario == "red-ci" else "success", "id": 2}]
                assert source == "comments", source
                return [{"body": f"Review request: {sha}", "author_association": "OWNER", "id": 1}]

            git = Mock(side_effect=lambda *argv: {
                ("rev-parse", "HEAD"): sha, ("branch", "--show-current"): branch,
                ("ls-remote", "origin", f"refs/heads/{branch}"): f"{sha}\trefs/heads/{branch}\n",
            }[argv])

            with (patch.object(pick, "STATE", root), patch.object(pick, "HOLDS", root / "holds.json"),
                  patch.object(pick, "live_handles", return_value=set()),
                  patch.object(pick, "checkout_git", return_value=git),
                  patch.object(pick, "owned_claim", return_value={"sha": claim_sha, "request": R1},
                               side_effect=pick.ClaimTaken("claim missing") if scenario == "missing-claim" else None),
                  patch.object(pick.account_usage, "load_config", return_value={}),
                  patch.object(pick, "pick", return_value=({"id": "seat", "label": "seat"}, [])),
                  patch.object(sweep, "runtime", side_effect=runtime),
                  patch.object(sweep, "github_state", side_effect=roadmap),
                  patch.object(sweep, "command", return_value=body),
                  patch.object(sweep, "worker_settings"), patch.object(sweep, "project_meta"),
                  redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as errors):
                code = pick.main(args)
                if scenario == "launch":
                    assert code == 0, errors.getvalue()
                    assert pick.main(args) == 1, "a second launch of the same SHA must be refused"
                else:
                    assert code == 1, errors.getvalue()
            if scenario == "launch":
                assert len(starts) == 1
                argv = starts[0]
                assert argv[argv.index("--agent") + 1] == "claude"
                assert argv[argv.index("--worktree") + 1] == "path:" + str(root.resolve())
                assert "--retry-request" in argv
                spec = argv[argv.index("--spec") + 1]
                assert f"Review {repo}#165 at SHA {sha} against base origin/main." in spec
                assert "Dispatch coder-dispatch" in spec
            else:
                assert starts == [], scenario

test_coder_review_start()

# #89: at 10% weekly left or under, the Codex CLI swaps gpt-6.2-sol for GPT-6-Luna and the worker stalls.
assert x("plus", plus, H, [], 0, 90) == "weekly 90%: gpt-6.2-sol drops to GPT-6-Luna at 10% left"
assert x("plus", plus, M, [M], 0, 98) == "weekly 98%: gpt-6.2-sol drops to GPT-6-Luna at 10% left"
assert x("plus", plus, "gpt-6.2-luna:low", [], 0, 0).startswith("no weight")
# Pro Lite runs coders and gpt-6.2-astra reviewers under the Plus capacity, with no 5-hour limit (operator 2026-12-02).
A = "gpt-6.2-astra:medium"
assert x("prolite", lite, A, [], 99, 0) is None
assert x("prolite", lite, M, [A, A], 99, 0) is None
assert x("prolite", lite, H, [A, A, M], 0, 0) == "capacity 3 + 2 over 4"
# Exercise the CLI against an isolated account, hold file and read-only Orca fixture.
with TemporaryDirectory() as temp:
    root = Path(temp)
    config = root / "accounts.toml"
    config.write_text(f'[[account]]\nid = "fixture"\nlabel = "Fixture"\nagent = "claude"\n'
                      f'plan = "pro"\nhome = {json.dumps(temp)}\n')
    account = {"activeAccountId": "fixture"}
    limits = {"updatedAt": 1000, "session": {"usedPercent": 96}}
    caller = {"ORCA_TERMINAL_HANDLE": "caller-pane", "ORCA_RUNTIME_SOURCE_ID": "caller-source",
              "ORCA_RUNTIME_SOURCE_INCARNATION": "caller-incarnation", "ORCA_ENVIRONMENT": "caller-home"}
    starts = []

    def fake_orca(args, **kwargs):
        if args[:3] == ("gh", "api", "repos/julianthant/hr-relay/issues/42"):
            return subprocess.CompletedProcess(args, 0, "Tier: backend")
        if args[0] == "gh":
            return subprocess.CompletedProcess(args, 1, "", "API rate limit exceeded (GraphQL remaining: 0)")
        if tuple(args[1:3]) == ("orchestration", "worker-start"):
            env = kwargs.get("env")
            if env is None:
                env = os.environ
            assert {key: env.get(key) for key in caller} == caller
            assert {"--environment", "--from", "--run"}.isdisjoint(args)
            starts.append(args)
            result = {"dispatchId": "fixture-dispatch", "effects": [
                {"kind": "terminal", "role": "agent", "id": "worker"}]}
            return subprocess.CompletedProcess(args, 0, json.dumps({"ok": True, "result": result}))
        replies = {
            ("orca", "account", "list", "--json"): {"claude": account, "rateLimits": {"claude": limits}},
            ("orca", "terminal", "list", "--limit", "10000", "--json", "--environment", "local"): {
                "terminals": [{"handle": "worker"}]},
        }
        return pick.subprocess.CompletedProcess(args, 0, json.dumps({"ok": True, "result": replies[tuple(args)]}))

    loader = pick.account_usage.load_config
    with (patch.object(pick, "HOLDS", root / "holds.json"),
          patch.object(pick, "STATE", root),
          patch.object(pick.account_usage, "ORCA", "orca"),
          patch.object(pick.account_usage, "load_config", side_effect=lambda: loader(config)),
          patch.object(pick.time, "time", side_effect=[10, 11, 12, 13]),
          patch.object(pick.subprocess, "run", side_effect=fake_orca),
          patch("sweep.github_state", return_value={"open": []}),
          patch("sweep.project_meta", return_value={"id": "project"}),
          patch("sweep.ORCA", "orca"), patch.dict(os.environ, caller),
          redirect_stdout(io.StringIO()) as output):
        rate_file = root / "rate-limits.json"
        rate_file.write_text(json.dumps({"saved_at": 2, "rate_limits": {"five_hour": {"used_percentage": 5}}}))
        assert pick.main(["start", "--role", "reviewer", "--issue", "42", "--host", "local",
                                "--route", f"claude/{S}/medium", "--task", "fixture-task"]) == 0
        assert len(starts) == 1 and starts[0][3:5] == ("--task", "fixture-task")
        assert json.loads(output.getvalue()) == {"label": "Fixture", "route": ["claude", S, "medium"],
                                                "dispatch": "fixture-dispatch", "terminal": "worker"}
        assert json.loads(pick.HOLDS.read_text())["worker"]["account"] == "fixture"
        assert pick.main(["due"]) == 1
        limits["updatedAt"] = 3000
        assert pick.main(["due"]) == 0
        assert output.getvalue().splitlines()[-1] == "Fixture worker 5-hour 96%"


# Bug 2: starts and restarts skip an account nearly out (under 10% of 5 hours or 5% of the week left).
accounts = {"account": [dict(id=i, label=i, agent="codex", plan=p, host="local", enabled=True)
                        for i, p in (("ais", "plus"), ("lite", "prolite"), ("free", "plus"))]}
use = {"ais": (91, 10), "lite": (0, 100), "free": (20, 20)}
seat = lambda model: pick.pick(accounts, "codex", model, "medium", "local", 0, holds=[])
with patch.object(pick, "windows", lambda cfg, row, now: use[row["id"]]):
    chosen, why = seat("gpt-6.2-astra")
    assert chosen is None and why == ["lite: limit reached (5-hour 0%, weekly 100%)", "ais: 5-hour 91%: under 10% left", "free: no weight for gpt-6.2-astra:medium in limits.toml"], why
    use["lite"] = (99, 50)  # Pro Lite has no 5-hour window to run out of
    # Operator 2026-12-02: Pro Lite takes Astra and Sol first, before any Plus seat.
    assert seat("gpt-6.2-astra")[0]["id"] == "lite"
    assert seat("gpt-6.2-sol")[0]["id"] == "lite"
    use["free"] = (95, 20)
    assert seat("gpt-6.2-sol")[0]["id"] == "lite"  # Pro Lite takes Sol coders once every Plus seat is full (operator 2026-12-02)

# A failed handoff survives hold cleanup and overrides lagging usage until the affected window resets.
with TemporaryDirectory() as temp, patch.object(pick, "HOLDS", Path(temp) / "holds.json"):
    fleet = {"account": [dict(row, home="") for row in accounts["account"] if row["id"] != "lite"]}  # Plus-only: Pro Lite would take Sol first
    cfg_row = fleet["account"][0]
    route = ("codex", "gpt-6.2-sol", "medium", "local")
    readings = {("codex", "ais"): (990, [(10, 1200, "five_hour"), (20, 8000, "weekly")]),
                ("codex", "free"): (990, [(50, 1200, "five_hour")])}
    with patch.object(pick.account_usage, "orca_usage", return_value=readings), \
            patch.object(pick.account_usage, "orca_key", side_effect=lambda row, now: (row["agent"], row["id"])), \
            patch.object(pick, "live_holds", return_value=[]):
        assert pick.pick(fleet, *route, 1000, holds=[])[0]["id"] == "ais"
        pick.record_usage_handoff(fleet, "local", "ais", 1000, "5-hour limit")
        chosen, why = pick.pick(fleet, *route, 1199, holds=[])
        assert chosen["id"] == "free" and why == ["ais: waiting for 5-hour reset after usage handoff"]
        assert pick.pick(fleet, *route, 1200, holds=[])[0]["id"] == "ais"
        pick.record_usage_handoff(fleet, "local", "ais", 1300, "weekly limit")
        assert pick.pick(fleet, *route, 7999, holds=[])[0]["id"] == "free"
        assert pick.pick(fleet, *route, 8000, holds=[])[0]["id"] == "ais"
        paired = {"account": [dict(cfg_row, host="other")]}
        assert pick.pick(paired, *route[:3], "other", 1400, holds=[])[0]["id"] == "ais"

        # A reading taken after the limit hit that shows the window open again clears the record;
        # an older reading, or a newer one still at the limit, does not.
        saved = lambda: json.loads((Path(temp) / "usage-handoffs.json").read_text())["local"]
        pick.record_usage_handoff(fleet, "local", "ais", 2000, "weekly limit")
        assert saved()["ais"] == {"until": 8000, "window": "weekly", "at": 2000}
        assert pick.pick(fleet, *route, 2100, holds=[])[0]["id"] == "free"  # the reading is from 990
        readings["codex", "ais"] = (2050, [(10, 1200, "five_hour"), (97, 8000, "weekly")])
        assert pick.pick(fleet, *route, 2100, holds=[])[0]["id"] == "free" and "ais" in saved()
        readings["codex", "ais"] = (2050, [(10, 1200, "five_hour"), (0, 8000, "weekly")])
        assert pick.pick(fleet, *route, 2100, holds=[])[0]["id"] == "ais" and "ais" not in saved()
        # A second hit on a recorded account moves `at`, so the reading between the two hits is stale again.
        pick.record_usage_handoff(fleet, "local", "ais", 2200, "weekly limit")
        readings["codex", "ais"] = (2250, [(10, 2500, "five_hour"), (0, 8000, "weekly")])
        pick.record_usage_handoff(fleet, "local", "ais", 2300, "5-hour limit")
        assert saved()["ais"] == {"until": 8000, "window": "weekly", "at": 2300}
        assert pick.pick(fleet, *route, 2400, holds=[])[0]["id"] == "free"
        # Records written before `at` existed keep blocking until their window resets.
        (Path(temp) / "usage-handoffs.json").write_text(json.dumps({"local": {"ais": {"until": 8000, "window": "weekly"}}}))
        readings["codex", "ais"] = (2500, [(0, 1200, "five_hour"), (0, 8000, "weekly")])
        assert pick.pick(fleet, *route, 2600, holds=[])[0]["id"] == "free"

row = {"id": "a", "label": "a", "agent": "codex", "plan": "plus"}
assert pick.past_handoff(row, 10, 100).startswith("limit reached")

# Fill: ready = open leaf Task, no open blocker, nobody on it, not parked.
mk = lambda **k: {"open": True, "kids": 0, "type": "Task", "blockers": [], "later": False, "ms": "Staging cut", "status": "Todo", "agent": None, **k}
data = {"issues": [mk(n=1), mk(n=2, blockers=[1]), mk(n=3, agent="Coding"), mk(n=4, later=True), mk(n=5, kids=3), mk(n=6, open=False)]}
assert [i["n"] for i in pick.ready_tickets(data)] == [1]
with patch.object(pick, "pick", return_value=(None, [])):
    assert pick.fill({}, "local", 0, data)[1] is False

# A partial terminal inventory must never prune another fleet worker's hold.
with TemporaryDirectory() as temp, patch.object(pick, "HOLDS", Path(temp) / "holds.json"):
    original = '{"worker": {"host": "local"}}'
    pick.HOLDS.write_text(original)
    with patch.object(pick.subprocess, "run", return_value=pick.subprocess.CompletedProcess(
            [], 0, '{"result":{"terminals":[],"truncated":true}}')):
        with TestCase().assertRaisesRegex(OSError, "incomplete Orca terminal list"):
            pick.live_holds("local")
    assert pick.HOLDS.read_text() == original

# A prune and a hold on the same ledger use the same lock, including fill's writer.
import fcntl
import threading
from concurrent.futures import ThreadPoolExecutor
import sweep

with TemporaryDirectory() as temp, patch.object(pick, "HOLDS", Path(temp) / "holds.json"):
    pick.HOLDS.write_text('{"dead":{"host":"local"},"remote":{"host":"other"}}')
    pruning, resume = threading.Event(), threading.Event()
    def inventory(host):
        pruning.set()
        assert resume.wait(5)
        return set()
    with patch.object(pick, "live_handles", inventory), ThreadPoolExecutor(3) as pool:
        prune = pool.submit(pick.live_holds, "local")
        assert pruning.wait(5)
        try:
            with pick.HOLDS.with_suffix(".lock").open("a") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    raise AssertionError("pruning must hold the ledger lock during inventory")
                except BlockingIOError:
                    pass
            fleet = pool.submit(pick.record_hold, dict(terminal="fleet", account="a", label="a",
                                route=("codex", M, "medium"), time=0, holds=pick.HOLDS))
            fill = pool.submit(sweep.record_hold, dict(terminal="fill", account="a", label="a",
                               route=("codex", M, "medium", None), time=0, holds=str(pick.HOLDS)))
        finally:
            resume.set()
        for job in (prune, fleet, fill):
            job.result()
    assert set(json.loads(pick.HOLDS.read_text())) == {"fleet", "fill", "remote"}

# Codex homes share one sessions folder whose newest row names no writer: Codex reads only Orca's per-account
# reading, even as the active account; each window comes from the newest reading that has it.
now = 1_000_000
row = {"agent": "codex", "id": "seat", "host": "local", "home": "/h"}
orca = {("codex", "seat"): (now - 600, [(100, now + 3600, "five_hour"), (40, now + 86400, "weekly")])}
shared = (now - 60, [(23, now + 3600, "five_hour"), (94, now + 86400, "weekly")])
with patch.object(pick.account_usage, "orca_usage", return_value=orca), \
        patch.object(pick.account_usage, "orca_key", return_value=("codex", "seat")), \
        patch.object(pick.account_usage, "file_usage", return_value=shared):
    assert pick.windows({}, row, now) == (100.0, 40.0)  # another account wrote the file
    assert pick.windows({}, dict(row, agent="claude"), now) == (23.0, 94.0)
    orca[("active", "codex")] = "seat"
    # A newer reading another account wrote does not override this seat's 97% weekly.
    orca[("codex", "seat")] = (now - 600, [(10, now + 3600, "five_hour"), (97, now + 86400, "weekly")])
    assert pick.windows({}, row, now) == (10.0, 97.0)
    del orca[("active", "codex")]
    orca[("codex", "seat")] = (now - 600, [(100, now + 3600, "five_hour"), (40, now + 86400, "weekly")])
with patch.object(pick.account_usage, "orca_usage", return_value={}), \
        patch.object(pick.account_usage, "orca_key", return_value=("codex", "seat")), \
        patch.object(pick.account_usage, "file_usage", return_value=shared):
    assert pick.windows({}, row, now) == (None, None)  # never read: the shared file is not this account's
# A newer reading without the weekly window keeps the older weekly use instead of reading 0.
weekly_only = (now - 30, [(10, now + 3600, "five_hour")])
with patch.object(pick.account_usage, "orca_usage", return_value=orca), \
        patch.object(pick.account_usage, "orca_key", return_value=("codex", "seat")), \
        patch.object(pick.account_usage, "file_usage", return_value=weekly_only):
    assert pick.windows({}, dict(row, agent="claude"), now) == (10.0, 40.0)

# The same Orca id may exist on two hosts. Remote usage, including inactive
# accounts, must never pick up the local reading or a local CLI file.
remote = {"agent": "codex", "host": "Juzzark-WSL", "id": "seat", "home": "", "plan": "plus"}
remote_result = {"codex": {"activeAccountId": "other"}, "rateLimits": {"inactiveCodexAccounts": [
    {"accountId": "seat", "rateLimits": {"updatedAt": 2000, "session": {"usedPercent": 36}}}]}}
with patch.object(pick.account_usage, "remote_account", return_value=remote_result) as read:
    pick.account_usage.ORCA_USAGE.clear()
    assert pick.windows({}, remote, 3) == (36, 0)
    assert pick.windows({}, remote, 3) == (36, 0)
    read.assert_called_once_with("Juzzark-WSL", "list")

# When inventory works but the WSL usage read fails, reject that seat with the usual reason.
with patch.object(pick.account_usage, "remote_account", side_effect=TimeoutError("offline")) as read:
    row = dict(remote, enabled=True, label="WSL seat")
    seat, reasons = pick.pick({"account": [row]}, "codex", "gpt-6.2-sol", "medium", row["host"], 4, holds=[])
    assert seat is None and reasons == ["WSL seat: usage never read; run it once by hand to read it"]
    read.assert_called_once()

# Run the actual receipt writer in a fake terminal, then read its tail through the host boundary.
for case in ("success", "digest mismatch", "nonzero exit"):
    output = bytes(range(32, 127)).decode()
    argv = [sys.executable, "-c", "import sys; sys.stdout.write(sys.argv[1]); sys.exit(int(sys.argv[2]))",
            output, "7" if case == "nonzero exit" else "0"]
    tail = []
    def terminal(host, group, verb, *args):
        assert host == "Juzzark-WSL" and group == "terminal"
        if verb == "create":
            command = args[args.index("--command") + 1]
            lines = subprocess.check_output(shlex.split(command), text=True).splitlines()
            if case == "digest mismatch":
                lines[-1] = lines[-1].rsplit(" ", 1)[0] + " " + "0" * 64
            tail.extend([command, "stale-tag END 7 stale-digest", *lines])
            return {"terminal": {"handle": "fixture"}}
        assert args[:2] == ("--terminal", "fixture")
        if verb == "read":
            return {"terminal": {"tail": tail}}
        assert verb == "close"
        return {}

    with patch.object(pick.account_usage, "host_orca", side_effect=terminal) as rpc:
        if case == "success":
            assert pick.account_usage.remote_output("Juzzark-WSL", "/checkout", argv) == output
        else:
            error, message = (ValueError, "incomplete command output") if case == "digest mismatch" else (OSError, "exited 7")
            with TestCase().assertRaisesRegex(error, message):
                pick.account_usage.remote_output("Juzzark-WSL", "/checkout", argv)
        assert [call.args[2] for call in rpc.call_args_list] == ["create", "read", "close"]

# Grok needs its weekly reading below 85%. Cursor only needs a free configured slot.
with TemporaryDirectory() as temp, patch.object(pick, "HOLDS", Path(temp) / "holds.json"):
    grok = dict(agent="grok", id="grok-seat", label="Grok", host="local", enabled=True, home="", slots=1)
    cursor = dict(grok, agent="cursor", id="cursor-seat", label="Cursor", slots=2)
    cfg = {"account": [grok, cursor, dict(grok, host="Juzzark-WSL"), dict(cursor, host="Juzzark-WSL")]}
    readings = {("grok", None): (1, [(84.9, 100, "weekly")])}
    with (patch.object(pick.sys, "platform", "darwin"),
          patch.object(pick.account_usage, "orca_usage", return_value=readings)):
        assert pick.pick(cfg, "grok", "grok-4.7", "high", "local", 2, holds=[])[0] == grok
        assert pick.pick(cfg, "grok", "grok-4.7", "high", "local", 2, holds=[{"account": grok["id"]}])[0] is None
        readings["grok", None] = (1, [(85, 100, "weekly")])
        assert pick.pick(cfg, "grok", "grok-4.7", "xhigh", "local", 2, holds=[])[0] is None
        with patch.object(pick, "live_handles", return_value={"live"}):
            pick.record_hold(dict(terminal="live", account=grok["id"], label=grok["label"],
                                        route=("grok", "grok-4.7", "high"), time=2, holds=pick.HOLDS))
            assert pick.due(cfg, "local", 2) == [("Grok", "live", "weekly 85%")]
            assert pick.due(cfg, "local", 100) == []
        readings["grok", None] = (1, [(20, 100, "five_hour")])
        assert pick.pick(cfg, "grok", "grok-4.7", "xhigh", "local", 2, holds=[])[0] is None
        held = [{"account": cursor["id"]}]
        assert pick.pick(cfg, "cursor", "grok-4.7-xhigh", "xhigh", "local", 2, holds=held)[0] == cursor
        assert pick.pick(cfg, "cursor", "grok-4.7-high", "high", "local", 2, holds=held * 2)[0] is None
        for agent, model in (("grok", "grok-4.7"), ("cursor", "grok-4.7-high")):
            assert pick.pick(cfg, agent, model, "high", "Juzzark-WSL", 2, holds=[])[0] is None
            with patch.object(pick.sys, "platform", "linux"):
                assert pick.pick(cfg, agent, model, "high", "local", 2, holds=[])[0] is None

        with (patch.object(pick.account_usage, "load_config", return_value=cfg),
              patch.object(pick, "STATE", Path(temp)),
              patch.object(pick, "live_handles", return_value=set()),
              patch("sweep.runtime", return_value={"dispatchId": "ctx", "effects": [
                  {"kind": "terminal", "role": "agent", "id": "cursor-worker"}]}) as orca,
              redirect_stdout(io.StringIO()) as out):
            assert pick.main(["start", "--role", "research", "--issue", "42", "--host", "local",
                                    "--route", "cursor/grok-4.7-high/high", "--spec-file", "brief.txt"]) == 0
            assert json.loads(out.getvalue())["label"] == "Cursor"
            assert orca.call_count == 1 and orca.call_args.args[:2] == ("orchestration", "worker-start")
            assert orca.call_args.args[2:4] == ("--spec-file", "brief.txt")

# Keep a real concurrent caller out until the first start has recorded its hold and restored the account.
with TemporaryDirectory() as temp, patch.object(pick, "STATE", Path(temp)), \
        patch.object(pick, "HOLDS", Path(temp) / "holds.json"), \
        patch.object(pick, "windows", return_value=(0, 0)), \
        patch.dict(pick.LIM["codex"]["prolite"], capacity=1):  # one per account, so the second start needs the other
    host = "test-wsl"
    model = "gpt-6.2-astra"
    route = ("codex", model, "medium")
    cfg = {"account": [dict(agent="codex", model=model, host=host, enabled=True, id=name,
                            label=name, plan="prolite") for name in ("first", "second")]}
    events, active, alive = [], "before", set()
    starting, release, competing = threading.Event(), threading.Event(), threading.Event()

    def account(target, verb, *args):
        global active
        assert target == host
        if verb == "list":
            return {"codex": {"activeAccountId": active}}
        assert verb == "select"
        active = args[-1]
        if active == "before":
            events.append(("hold", sorted(json.loads(pick.HOLDS.read_text()))))
        events.append(("select", active))

    def worker(*args):
        assert args[:2] == ("orchestration", "worker-start") and args[args.index("--on") + 1] == host
        name = active
        events.append(("start", name))
        if name == "first":
            starting.set()
            assert release.wait(5)
        active_terminal = "term-" + name
        alive.add(active_terminal)
        return {"dispatchId": "ctx-" + name, "effects": [{"kind": "terminal", "role": "agent", "id": active_terminal}]}

    def second():
        competing.set()
        return pick.start(cfg, "coder", 2, host, route, runtime=worker, worker_args=("--task", "second"))

    with (patch.object(pick, "start_claim", return_value={"request": "unused"}),
          patch.object(pick.account_usage, "remote_account", side_effect=account),
          patch.object(pick, "live_handles", side_effect=lambda _: set(alive)),
          ThreadPoolExecutor(2) as pool):
        first = pool.submit(pick.start, cfg, "coder", 1, host, route, runtime=worker, worker_args=("--task", "first"))
        try:
            assert starting.wait(5)
            with (Path(temp) / f"seat-{host}.lock").open("a") as lock, TestCase().assertRaises(BlockingIOError):
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            other = pool.submit(second)
            assert competing.wait(5)
        finally:
            release.set()
        assert (first.result()["dispatch"], other.result()["dispatch"]) == ("ctx-first", "ctx-second")
    assert events == [("select", "first"), ("start", "first"), ("hold", ["term-first"]), ("select", "before"),
                      ("select", "second"), ("start", "second"), ("hold", ["term-first", "term-second"]),
                      ("select", "before")], events

# A remote start frees its own dead seat and leaves holds from hosts it did not inspect alone.
with TemporaryDirectory() as temp, patch.object(pick, "STATE", Path(temp)), \
        patch.object(pick, "HOLDS", Path(temp) / "holds.json"), \
        patch.object(pick, "windows", return_value=(0, 0)), \
        patch.object(pick, "live_handles", return_value=set()) as handles:
    pick.HOLDS.write_text(json.dumps({"dead": dict(cfg["account"][0], account="first", effort="medium"),
                                    "local": {"host": "local"}}))
    def start_remote(*args):
        assert args[:2] == ("orchestration", "worker-start") and args[args.index("--on") + 1] == host
        return {"dispatchId": "ctx-remote", "effects": [{"kind": "terminal", "role": "agent", "id": "term-remote"}]}

    with patch.object(pick.account_usage, "remote_account", return_value={
            "codex": {"activeAccountId": "first"}}) as remote_account:
        started = pick.start({"account": cfg["account"][:1]}, "reviewer", 3, host, route,
                                   runtime=start_remote, worker_args=("--task", "remote"))
    assert started["terminal"] == "term-remote"
    remote_account.assert_called_once_with(host, "list")
    handles.assert_called_once_with(host)
    assert set(json.loads(pick.HOLDS.read_text())) == {"term-remote", "local"}

# An Orca request replay preserves the original seat even when there are no eligible seats now.
with TemporaryDirectory() as temp, patch.object(pick, "STATE", Path(temp)), \
        patch.object(pick, "HOLDS", Path(temp) / "holds.json"), \
        patch.object(pick, "windows", return_value=(0, 0)), \
        patch.object(pick, "live_handles", return_value=set()):
    route = ("codex", "gpt-6.2-astra", "medium")
    selected = "previous"
    calls = []
    lost = sweep.OrcaError("start receipt lost")
    lost.request_id = "request"

    def replay_runtime(*args):
        global selected
        calls.append(args[:2])
        if args[:2] == ("account", "list"):
            return {"codex": {"activeAccountId": selected}}
        if args[0] == "account":
            selected = args[-1]
            return {}
        if args[-2:] != ("--retry-request", "request"):
            assert selected == "first"
            raise lost
        assert selected == "previous"
        return {"dispatchId": "ctx", "effects": [{"kind": "terminal", "role": "agent", "id": "term"}]}

    worker_args = ("--task", "retry-task")
    with TestCase().assertRaisesRegex(sweep.OrcaError, "start receipt lost"):
        pick.start({"account": [dict(cfg["account"][0], host="local")]}, "reviewer", 3, "local", route,
                         runtime=replay_runtime, worker_args=worker_args)
    calls.clear()
    receipt = pick.start({"account": []}, "reviewer", 3, "local", route, runtime=replay_runtime,
                               worker_args=worker_args, retry_request="request")
    assert calls == [("orchestration", "worker-start")]
    assert receipt["label"] == "first" and json.loads(pick.HOLDS.read_text())["term"]["account"] == "first"

R1 = "00000001-0000-4000-8000-000000000000"
CLAIMED = lambda issue, task: {"tasks": [{"id": task, "spec": f"brief\n\n{pick.claim_line('hr-relay', issue, 'c1')}\n"}]}

# A manual restart can retry a settled Dispatch after Orca refuses to abandon it again.
for status in ("failed", "dispatched"):
    with TemporaryDirectory() as temp:
        root = Path(temp)
        cfg = {"account": [dict(agent="codex", id="fixture", label="Fixture", host="local", enabled=True, plan="plus")]}
        requests = []

        def restart_orca(args, **kwargs):
            if args[:3] == ("gh", "api", "repos/julianthant/hr-relay/issues/56"):
                return subprocess.CompletedProcess(args, 0, "Tier: backend")
            request = args[1:3]
            if request == ("account", "list"):
                result = {"codex": {"activeAccountId": "fixture"}}
            elif request == ("orchestration", "task-list"):
                result = CLAIMED(56, "task")
            else:
                requests.append(request[1])
                if request == ("orchestration", "worker-abandon"):
                    assert args[3:5] == ("--dispatch", "old")
                    return subprocess.CompletedProcess(args, 1, '{"ok":false,"error":"abandon refused"}')
                if request == ("orchestration", "worker-show"):
                    assert args[3:5] == ("--dispatch", "old")
                    result = {"dispatch": {"id": "old", "status": status}}
                else:
                    assert request == ("orchestration", "worker-start") and args[3:7] == ("--task", "task", "--retry-of", "old")
                    assert args[args.index("--retry-request") + 1] == str(uuid.uuid5(uuid.UUID(R1), "retry:old"))
                    result = {"dispatchId": "new", "effects": [{"kind": "terminal", "role": "agent", "id": "worker"}]}
            return subprocess.CompletedProcess(args, 0, json.dumps({"ok": True, "result": result}))

        with (patch.object(pick, "STATE", root), patch.object(pick, "HOLDS", root / "holds.json"),
              patch.object(pick, "live_handles", return_value=set()), patch.object(pick, "windows", return_value=(0, 0)),
              patch.object(pick.account_usage, "load_config", return_value=cfg),
              patch("sweep.project_meta", return_value={"id": "project"}),
              patch.object(pick.subprocess, "run", side_effect=restart_orca), patch.object(pick, "checkout_git"),
              patch.object(pick, "owned_claim", return_value={"sha": "c1", "request": R1}),
              redirect_stdout(io.StringIO()) as output):
            restart = ["start", "--role", "coder", "--issue", "56", "--claim", "c1", "--host", "local",
                       "--route", "codex/gpt-6.2-sol/high", "--task", "task", "--retry-of", "old"]
            with redirect_stderr(io.StringIO()):
                assert pick.main([*restart, "--retry-request", R1]) == 1
            assert requests == []
            code = pick.main([*restart, "--abandon-previous"])
        if status == "failed":
            assert code == 0, "a settled Dispatch must allow its replacement to start"
            assert json.loads(output.getvalue())["dispatch"] == "new"
            assert requests == ["worker-abandon", "worker-show", "worker-start"]
        else:
            assert code == 1 and requests == ["worker-abandon", "worker-show"]

# The named Gemini seat uses agy's login and embeds effort in the model ID. A full seat falls
# through to Sol xhigh, or Sonnet when Sol coded the change.
GEMINI = ("antigravity", "gemini-4-neon-high", "-")
REVIEW_SOL = ("codex", "gpt-6.2-sol", "xhigh")
REVIEW_SONNET = ("claude", "claude-sonnet-5-5", "medium")
for live, coder, expected in ((0, "other", GEMINI), (3, "other", REVIEW_SOL),
                              (3, "gpt-6.2-sol", REVIEW_SONNET)):
    with TemporaryDirectory() as temp:
        root = Path(temp)
        accounts = {"account": [
            dict(agent=agent, id=agent, label=agent, host="local", enabled=True, plan=plan)
            for agent, plan in (("codex", "plus"), ("claude", "pro"))
        ]}
        handles = {f"agy-{i}" for i in range(live)}
        holds = root / "holds.json"
        holds.write_text(json.dumps({h: dict(account="antigravity", agent="antigravity", host="local")
                                     for h in handles}))
        launches = []

        def start_gemini(*args):
            if args[:2] == ("account", "list"):
                return {agent: {"activeAccountId": agent} for agent in ("codex", "claude")}
            launches.append(args)
            return {"dispatchId": "review", "effects": [{"kind": "terminal", "role": "agent", "id": "new"}]}

        with (patch.object(pick, "STATE", root), patch.object(pick, "HOLDS", holds),
              patch.object(pick, "live_handles", return_value=handles),
              patch.object(pick.account_usage, "antigravity_available", return_value=True, create=True),
              patch.object(pick, "windows", return_value=(0, 0))):
            receipt = pick.start(accounts, "reviewer", 57, "local", GEMINI, runtime=start_gemini,
                                 worker_args=("--task", "review"), coder_models=[coder])
        assert receipt["route"][:3] == expected, receipt
        assert len(launches) == 1 and launches[0][launches[0].index("--model") + 1] == expected[1], launches
        assert ("--effort" in launches[0]) == (expected[0] != "antigravity"), launches
        assert json.loads(holds.read_text())["new"]["model"] == expected[1]
        if live:
            assert "3 of 3 sessions" in receipt["fallback"], receipt

# #89: only a model observed at a green review request is excluded by a manual reviewer start.
import sqlite3
for recorded in (False, True):
    with TemporaryDirectory() as temp:
        root = Path(temp)
        body = "Coder: claude / claude-opus-5-5 / medium\nReviewer: claude / claude-opus-5-5 / medium\nTier: hard"
        item = {"id": "card", "project": {"number": 5, "owner": {"login": "julianthant"}},
                "agent": {"text": "coder claude/claude-opus-5-5/medium @seat"}}
        snapshot = {"open": [{"number": 57, "projectItems": {"nodes": [item]}}]}
        with sqlite3.connect(root / "starts.sqlite") as db:
            if recorded:
                sweep.remember_coder_models(db, "julianthant/hr-relay", 57, "claude-opus-5-5")
        expected = ("codex", "gpt-6.2-astra", "medium") if recorded else ("claude", "claude-opus-5-5", "medium")
        edits = []
        def gh(*args):
            if args[:3] == ("gh", "api", "repos/julianthant/hr-relay/issues/57"):
                return body
            edits.append(args)
            return ""

        def launch(*args, **kwargs):
            if args[:2] == ("account", "list"):
                return {"codex": {"activeAccountId": "seat"}, "claude": {"activeAccountId": "seat"}}
            if args[:2] == ("orchestration", "run-current"):
                return {"runId": "run"}
            if args[:2] == ("orchestration", "task-list"):
                return CLAIMED(57, "coder")
            task = args[args.index("--task") + 1]
            assert args[args.index("--model") + 1] == ("claude-opus-5-5" if task == "coder" else expected[1]), args
            return {"dispatchId": task, "effects": [{"kind": "terminal", "role": "agent", "id": "term-" + task}]}

        with (patch.object(pick, "STATE", root), patch.object(pick, "HOLDS", root / "holds.json"),
              patch.object(pick, "live_handles", return_value=set()), patch("sweep.runtime", side_effect=launch),
              patch("sweep.command", side_effect=gh), patch("sweep.github_state", return_value=snapshot),
              patch("sweep.project_meta", return_value={"id": "project", "fields": {"Agent": {"id": "a"}}}),
              patch.object(pick.account_usage, "load_config", return_value={}),
              patch.object(pick, "pick", return_value=({"id": "seat", "label": "seat"}, [])),
              patch.object(pick, "checkout_git"), patch.object(pick, "owned_claim", return_value={"sha": "c1", "request": R1}),
              redirect_stdout(io.StringIO()) as output):
            assert pick.main(["start", "--role", "coder", "--issue", "57", "--claim", "c1", "--host", "local",
                              "--route", "claude/claude-opus-5-5/medium", "--task", "coder"]) == 0
            assert pick.main(["start", "--role", "reviewer", "--issue", "57", "--host", "local",
                              "--route", "claude/claude-opus-5-5/medium", "--task", "review"]) == 0
        assert json.loads(output.getvalue().splitlines()[-1])["route"] == list(expected)
        assert bool(edits) == recorded, edits
        if recorded:
            assert edits[-1][-1].splitlines()[0].endswith("reviewer model already used by the coder)")

# A configured wait stops at that point even if a later entry would have capacity.
with TemporaryDirectory() as temp:
    root = Path(temp)
    worker = Mock()
    with (patch.object(pick, "STATE", root), patch.object(pick, "live_handles", return_value=set()),
          patch.dict(pick.LIM["chains"], reviewer=["wait", "codex/gpt-6.2-sol/xhigh"]),
          patch.object(pick, "pick", return_value=(None, ["quota exhausted"])) as picker):
        with TestCase().assertRaisesRegex(pick.NoSeat, "gemini-4-neon-high/-: quota exhausted"):
            pick.start({}, "reviewer", 57, "local", GEMINI, runtime=worker, worker_args=(), holds_path=root / "holds.json")
        picker.assert_called_once()
        worker.assert_not_called()

# Claims: a parentless commit pushed to refs/claims/<issue> on the issue's repository without force. Two starters
# racing for one issue against a real origin: exactly one push lands, the other is told the ticket is taken.
def claim_origin(root, *names, repo="hr-relay"):
    git = lambda *a, cwd=root: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout
    for name in pick.REPOS:
        if not (root / f"julianthant/{name}.git").exists():
            git("init", "--quiet", "--bare", f"julianthant/{name}.git")
    for name in names:
        git("clone", "--quiet", f"julianthant/{repo}.git", name)
    return [pick.repo_git(root / name) for name in names]


with patch.object(pick.subprocess, "run", return_value=subprocess.CompletedProcess(
        [], 0, json.dumps([[{"number": 5, "pull_request": {}}, {"number": 6}], [{"number": 205}]]))) as rest:
    assert pick.list_open_issues("dot-agents") == {6, 205}
    rest.assert_called_once_with(["gh", "api", "--paginate", "--slurp",
                                  "repos/julianthant/dot-agents/issues?state=open&per_page=100"],
                                 check=True, capture_output=True, text=True, timeout=90)


OPEN = lambda repo: set(range(1, 100))
take = lambda git, issue, repo="hr-relay", open_issues=OPEN, **kw: pick.claim(
    git, repo, issue, open_issues=open_issues, **kw)

with TemporaryDirectory() as temp:
    first, second = claim_origin(Path(temp), "a", "b")
    with ThreadPoolExecutor(2) as pool:
        racing = [pool.submit(take, git, 62, starter="tick") for git in (first, second)]
    won = [r.result() for r in racing if not r.exception()]
    lost = [r.exception() for r in racing if r.exception()]
    assert len(won) == 1 and len(lost) == 1 and isinstance(lost[0], pick.ClaimTaken), lost
    held = won[0]
    assert held["issue"] == 62 and held["starter"] == "tick" and held["nonce"] and held["time"] and held["request"]
    assert held["repo"] == "hr-relay" and "area" not in held
    assert pick.read_claim(second, 62) == held and pick.read_claims(first) == {62: held["sha"]}
    # A later starter with no claim of its own is refused too, and a claim cannot be taken over.
    with TestCase().assertRaises(pick.ClaimTaken):
        take(second, 62)
    with TestCase().assertRaises(pick.ClaimTaken):
        pick.owned_claim(second, 62, "0" * 40)
    assert pick.owned_claim(second, 62, held["sha"]) == held
    # Release deletes only the claim it read; then the ticket can be claimed again.
    with TestCase().assertRaises(subprocess.CalledProcessError):
        pick.release_claim(second, 62, "0" * 40)
    pick.release_claim(second, 62, held["sha"])
    assert pick.read_claim(first, 62) is None
    assert take(second, 62)["sha"] != held["sha"]

# Distinct tickets can be admitted concurrently, even with another repository already holding work.
with TemporaryDirectory() as temp, patch.object(pick, "STATE", Path(temp)):
    root = Path(temp)
    a, b = claim_origin(root, "a", "b")
    dot, = claim_origin(root, "dot", repo="dot-agents")
    take(dot, 5, repo="dot-agents", starter="hand")
    published = threading.Barrier(2)

    def publishing(git):
        def run(*args):
            found = git(*args)
            if args[:2] == ("push", "--quiet") and not args[2].startswith("--force-with-lease="):
                published.wait(5)
            return found
        return run

    with ThreadPoolExecutor(2) as pool:
        racing = [pool.submit(take, publishing(git), n) for git, n in ((a, 10), (b, 11))]
    assert pick.read_claims(a) == {r.result()["issue"]: r.result()["sha"] for r in racing}

# A published claim does not authorize a start while its read-back or fresh scan is pending.
for failure in ("read-back", "scan", "release"):
    with TemporaryDirectory() as temp, patch.object(pick, "STATE", Path(temp)):
        writer, reader = claim_origin(Path(temp), "writer", "reader")
        conflict = take(reader, 61)

        def open_now(repo):
            assert repo == "hr-relay"
            if failure == "scan":
                raise OSError("scan failed")
            return {61}  # the ticket closed after provisional publication

        def interrupted(*args):
            if args[0] == "cat-file" and failure == "read-back":
                raise OSError("read-back failed")
            if args[:2] == ("push", "--quiet") and args[-1].startswith(":refs/claims/") and failure == "release":
                raise OSError("release failed")
            out = writer(*args)
            if args[:2] == ("push", "--quiet") and not args[2].startswith("--force-with-lease="):
                published = pick.read_claim(reader, 62)
                with TestCase().assertRaises(pick.ClaimTaken):
                    pick.owned_claim(reader, 62, published["sha"])
            return out

        with TestCase().assertRaises((OSError, pick.ClaimRefused)):
            take(interrupted, 62, open_issues=open_now)
        listed = pick.read_claims(reader)
        assert listed[61] == conflict["sha"], listed
        if failure == "release":
            with TestCase().assertRaises(pick.ClaimTaken):
                pick.owned_claim(reader, 62, listed[62])
        else:
            assert 62 not in listed, listed

# The admission write may land before its push receipt is lost.
with TemporaryDirectory() as temp, patch.object(pick, "STATE", Path(temp)):
    writer, reader = claim_origin(Path(temp), "writer", "reader")
    lost_receipts = []

    def lost_admission_receipt(*args):
        out = writer(*args)
        if args[:2] == ("push", "--quiet") and args[2].startswith("--force-with-lease=") and args[-1][0] != ":":
            lost_receipts.append(args[-1].partition(":")[0])
            raise OSError("reply lost")
        return out

    held = take(lost_admission_receipt, 62)
    assert lost_receipts == [held["sha"]]
    assert pick.owned_claim(reader, 62, held["sha"]) == held

# A rejected publication reports its Git diagnostic when no ref lands.
with TemporaryDirectory() as temp, patch.object(pick, "STATE", Path(temp)):
    writer, = claim_origin(Path(temp), "writer")

    def rejected_push(*args):
        if args[0] == "push":
            raise subprocess.CalledProcessError(1, args, stderr="pre-push hook refused this claim")
        return writer(*args)

    with TestCase().assertRaisesRegex(RuntimeError, "pre-push hook refused this claim"):
        take(rejected_push, 62)

# A hand claim needs no Project card lookup. Coder starts still require an owned claim.
with TemporaryDirectory() as temp:
    root = Path(temp)
    git, = claim_origin(root, "relay")
    take(git, 3, starter="tick")
    with (patch.object(pick, "checkout_git", return_value=git), patch.object(pick, "list_open_issues", OPEN),
          patch("sweep.project_meta", side_effect=AssertionError("claim should not look up a card")),
          patch.object(pick.account_usage, "load_config", return_value={}),
          redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err):
        assert pick.main(["claim", "--issue", "58"]) == 0, (out.getvalue(), err.getvalue())
    held = pick.read_claim(git, 58)
    assert json.loads(out.getvalue()) == {"ref": "refs/claims/58", "sha": held["sha"], "request": held["request"]}
    assert (held["starter"], held["repo"]) == ("hand", "hr-relay") and "area" not in held
    line = pick.claim_line("hr-relay", 58, held["sha"])
    tasks = {"tasks": [{"id": "old", "spec": "brief without a claim"}, {"id": "named", "spec": f"brief\n\n{line}\n"}]}
    for n, unowned in enumerate((f"> {line}", line + "0", f"{line}\nClaim: other ref sha", line + "\nextra")):
        tasks["tasks"].append({"id": f"invalid-{n}", "spec": unowned})
    starts = []
    with (patch.object(pick, "checkout_git", return_value=git),
          patch.object(pick, "start", side_effect=lambda *a, **k: starts.append(k) or {
              "label": "seat", "route": a[4], "dispatch": "d", "terminal": "t"}),
          patch("sweep.runtime", return_value=tasks), patch("sweep.command", return_value="Tier: backend"),
          patch.object(pick.account_usage, "load_config", return_value={}),
          patch.object(pick, "STATE", root), redirect_stdout(io.StringIO())):
        coder = ["start", "--role", "coder", "--issue", "58", "--host", "local", "--route", "codex/gpt-6.2-sol/high"]
        for extra, refusal in (([], "is not the claim"), (["--claim", "0" * 40], "is not the claim"),
                               (["--claim", held["sha"], "--retry-request", "other"], "is not claim"),
                               (["--claim", held["sha"], "--task", "old"], "does not name " + line)):
            with redirect_stderr(io.StringIO()) as err:
                assert pick.main([*coder, *extra]) == 1
            assert refusal in err.getvalue(), err.getvalue()
        assert starts == []
        for n in range(4):
            with redirect_stderr(io.StringIO()) as err:
                assert pick.main([*coder, "--claim", held["sha"], "--task", f"invalid-{n}"]) == 1
            assert "does not name " + line in err.getvalue(), err.getvalue()
        with redirect_stderr(io.StringIO()):
            assert pick.main([*coder, "--claim", held["sha"], "--task", "named", "--retry-of", "old-dispatch",
                              "--retry-request", held["request"]]) == 1
        assert starts == []
        # A named Task replays the claim's request; a replacement for an earlier Dispatch gets its own stable key.
        assert pick.main([*coder, "--claim", held["sha"], "--task", "named"]) == 0
        assert pick.main([*coder, "--claim", held["sha"], "--task", "named", "--retry-of", "old-dispatch"]) == 0
        # #92: a FIX round after a completed coder starts a new Task; it has its own key, the same on every repeat.
        for _ in range(2):
            assert pick.main([*coder, "--claim", held["sha"], "--replaces", "done-dispatch"]) == 0
        with redirect_stderr(io.StringIO()) as err:
            assert pick.main([*coder, "--claim", held["sha"], "--replaces", "done-dispatch",
                              "--retry-request", held["request"]]) == 1
        assert "drop --retry-of and --retry-request" in err.getvalue()
        custom = "Continue the work from the progress file.\nKeep the existing scope.\n"
        spec_file = root / "brief.txt"
        spec_file.write_text(custom)
        assert pick.main([*coder, "--claim", held["sha"], "--spec-file", str(spec_file)]) == 0
        reviewer = ["start", "--role", "reviewer", "--issue", "58", "--host", "local",
                    "--route", "codex/gpt-6.2-sol/high"]
        with patch("sys.stdin", io.StringIO(custom)):
            assert pick.main([*reviewer, "--spec-file", "-"]) == 0
        # A file's own /goal and Role lines stay; only a missing one is added.
        own_goal, role = "/goal Land julianthant/hr-relay#58 by its ruling.", "Role: Custom worker instructions."
        for head in (f"{own_goal}\n{role}\n", f"{own_goal}\n\n{role}\n", f"{role}\n{own_goal}\n",
                     f"{own_goal}\n", f"{role}\n"):
            spec_file.write_text(head + custom)
            assert pick.main([*coder, "--claim", held["sha"], "--spec-file", str(spec_file)]) == 0
        for agent_route in ("claude/claude-sonnet-5-5/high", "cursor/grok-4.7-high/high"):
            for start_args in ([*coder[:-1], agent_route, "--claim", held["sha"]], [*reviewer[:-1], agent_route]):
                assert pick.main(start_args) == 0
        for start_args, prefix, goal, heading, ending in (
            ([*coder, "--claim", held["sha"]], "/worker\n",
             "/goal Implement julianthant/hr-relay#58.", "/worker", f"\n{line}\n"),
            (reviewer, f"{own_goal}\n/reviewer\n", own_goal, "/reviewer", ""),
            (reviewer, f"{own_goal}\n/reviewer\nRole: $reviewer\n", own_goal, "/reviewer\nRole: $reviewer", ""),
        ):
            spec_file.write_text(prefix + custom)
            assert pick.main([*start_args, "--spec-file", str(spec_file)]) == 0
            args = starts.pop()["worker_args"]
            assert args[args.index("--spec") + 1] == f"{goal}\n{heading}\n{custom}{ending}"
    replacement = str(uuid.uuid5(uuid.UUID(held["request"]), "retry:done-dispatch"))
    assert len(starts) == 15, starts
    assert [k["request"] for k in starts[:4]] == [
        held["request"], str(uuid.uuid5(uuid.UUID(held["request"]), "retry:old-dispatch")), replacement, replacement], starts
    assert [k["replaces"] for k in starts[2:4]] == ["done-dispatch"] * 2
    for launch in starts[2:4]:
        brief = launch["worker_args"][launch["worker_args"].index("--spec") + 1]
        assert brief.splitlines()[:3] == ["/goal Implement julianthant/hr-relay#58.", "Role: $worker", "/worker"]
        assert pick.last_spec_line(brief) == line
    for launch, goal, skill, ending in (
        (starts[4], "/goal Implement julianthant/hr-relay#58.", "worker", f"\n{line}\n"),
        (starts[5], "/goal Review julianthant/hr-relay#58 and return the verdict.", "reviewer", ""),
    ):
        args = launch["worker_args"]
        assert "--spec-file" not in args
        assert args[args.index("--spec") + 1] == f"{goal}\nRole: ${skill}\n/{skill}\n{custom}{ending}"
    for launch, goal, heading in zip(starts[6:11], (*[own_goal] * 4, "/goal Implement julianthant/hr-relay#58."),
                                     (*[role] * 3, "Role: $worker\n/worker", role)):
        args = launch["worker_args"]
        assert args[args.index("--spec") + 1] == f"{goal}\n{heading}\n{custom}\n{line}\n"
    for launch, skill, slash_first in zip(starts[11:], ("worker", "reviewer") * 2, (True, True, False, False)):
        args = launch["worker_args"]
        goal, first, second, *_ = args[args.index("--spec") + 1].splitlines()
        assert goal == ("/goal Implement julianthant/hr-relay#58." if skill == "worker"
                        else "/goal Review julianthant/hr-relay#58 and return the verdict.")
        slash, dollar = f"/{skill}", f"Role: ${skill}"
        assert (first, second) == ((slash, dollar) if slash_first else (dollar, slash))
    # A checkout of another repository cannot claim for this one.
    with TestCase().assertRaisesRegex(ValueError, "not a checkout of julianthant/dot-agents"):
        pick.checkout_git(root / "relay", "dot-agents")


# A coder start whose reply was lost is repeated from its claim's request: the repeat replays on the account and
# route the first attempt used, and Orca, which keys the start by that request, starts one worker.
with TemporaryDirectory() as temp:
    root = Path(temp)
    cfg = {"account": [dict(agent="codex", id=f"seat{i}", label=f"seat{i}", host="local", enabled=True, plan="plus")
                       for i in (1, 2)]}
    active, workers, lose, sent = ["coord"], {}, [True], []

    def orca(*args):
        if args[:2] == ("account", "list"):
            return {"codex": {"activeAccountId": active[0]}}
        if args[:2] == ("account", "select"):
            active[0] = args[-1]
            return {}
        assert args[:2] == ("orchestration", "worker-start") and args[-2] == "--retry-request", args
        request = args[-1]
        sent.append(request)
        workers.setdefault(request, {"dispatchId": f"d{len(workers)}", "account": active[0],
                                     "effects": [{"kind": "terminal", "role": "agent", "id": f"term{len(workers)}"}]})
        if lose[0]:
            lose[0] = False
            raise subprocess.TimeoutExpired("worker-start", 1)
        return workers[request]

    choices = iter(["seat1", "seat2"])
    with (patch.object(pick, "STATE", root), patch.object(pick, "live_handles", return_value={"term0"}),
          patch.object(pick, "start_claim", return_value={"request": "claim-request"}),
          patch.object(pick, "choose", side_effect=lambda cfg, routes, *a, **k: (
              next(r for r in cfg["account"] if r["id"] == next(choices)), routes[0], []))):
        call = lambda: pick.start(cfg, "coder", 62, "local", ("codex", "gpt-6.2-sol", "high", None), runtime=orca,
                                  worker_args=("--task", "t"), holds_path=root / "holds.json", request="claim-request")
        with TestCase().assertRaises(subprocess.TimeoutExpired):
            call()
        assert active == ["coord"]
        receipt = call()
        replay = pick.start(cfg, "coder", 62, "local", receipt["route"], runtime=orca, worker_args=("--task", "t"),
                            holds_path=root / "holds.json", retry_request="claim-request", request="claim-request")
        assert replay["dispatch"] == "d0"
        assert json.loads((root / "seat-requests.json").read_text())["claim-request"]["dispatch"] == "d0"
        # Once the receipt is recorded, a later confirmation reads it without switching accounts or asking Orca.
        assert call()["dispatch"] == "d0" and sent == ["claim-request"] * 3
    assert len(workers) == 1 and workers["claim-request"]["account"] == "seat1"
    assert (receipt["dispatch"], receipt["account"]) == ("d0", "seat1") and active == ["coord"]
    assert json.loads((root / "holds.json").read_text())["term0"]["account"] == "seat1"

# #92: Orca replays a start by its request. Two FIX-round starts replacing the completed coder under one admitted
# claim return the same new Dispatch, never the completed start the claim's own request recorded.
with TemporaryDirectory() as temp:
    root = Path(temp)
    cfg = {"account": [dict(agent="codex", id="seat1", label="seat1", host="local", enabled=True, plan="plus")]}
    claim_request = "00000062-0000-4000-8000-000000000000"
    replays = {claim_request: {"dispatchId": "d-completed", "effects": [{"kind": "terminal", "role": "agent", "id": "term-old"}]}}
    sent = []

    def orca(*args):
        if args[:2] == ("account", "list"):
            return {"codex": {"activeAccountId": "seat1"}}
        assert args[:2] == ("orchestration", "worker-start") and args[-2] == "--retry-request", args
        sent.append(args[-1])
        return replays.setdefault(args[-1], {"dispatchId": f"d{len(replays)}", "effects": [
            {"kind": "terminal", "role": "agent", "id": f"term{len(replays)}"}]})

    replacement = pick.attempt_request({"request": claim_request}, "d-completed")
    with (patch.object(pick, "STATE", root), patch.object(pick, "live_handles", return_value=set()),
          patch.object(pick, "start_claim", return_value={"request": claim_request}),
          patch.object(pick, "choose", side_effect=lambda cfg, routes, *a, **k: (cfg["account"][0], routes[0], []))):
        fix = [pick.start(cfg, "coder", 62, "local", ("codex", "gpt-6.2-sol", "high", None), runtime=orca,
                          worker_args=("--spec", "FIX round brief"), holds_path=root / "holds.json",
                          request=replacement, replaces="d-completed")["dispatch"] for _ in range(2)]
        with TestCase().assertRaisesRegex(ValueError, "does not match its admitted claim"):
            pick.start(cfg, "coder", 62, "local", ("codex", "gpt-6.2-sol", "high", None), runtime=orca,
                       worker_args=("--spec", "FIX round brief"), holds_path=root / "holds.json",
                       request=claim_request, replaces="d-completed")
    assert fix == ["d1", "d1"] and "d-completed" not in fix and sent == [replacement], (fix, sent)

print("seat: all checks pass")
