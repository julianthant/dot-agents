import io
import json
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, nullcontext, redirect_stderr, redirect_stdout
from tempfile import TemporaryDirectory
from unittest import TestLoader, TestSuite, TextTestRunner
from unittest.mock import Mock, patch

import sweep
import seat as pick

RELEASE = ("orchestration", "worker-release")

ACCOUNT_SELECT = tuple("account select".split())

_snapshot_dir = TemporaryDirectory()  # never read or write the live issue snapshot
sweep.SNAPSHOT = sweep.Path(_snapshot_dir.name) / "issues.json"
sweep.PROJECT_CACHE = sweep.Path(_snapshot_dir.name) / "project.json"
sweep.RETRO_STAMP = sweep.Path(_snapshot_dir.name) / "retro.json"
sweep.RETRO_STAMP.write_text('{"at": 1e12}')  # the weekly retro never starts a worker here; test_retro covers it
sweep.AUDIT_STAMP = sweep.Path(_snapshot_dir.name) / "deepening.json"
sweep.AUDIT_STAMP.write_text('{"at": 1e12}')  # the deepening audit starts only in its own test below
pick.STATE = sweep.Path(_snapshot_dir.name)
pick.HOLDS = pick.STATE / "holds.json"
patch.object(pick, "live_handles", return_value=set()).start()
patch.object(pick.account_usage, "load_config", return_value={"account": []}).start()

# refs/claims on a fake origin, {issue: claim}; the real push and read-back run against git in the race tests.
CLAIMS = {}
REAL_CLAIM, REAL_READ_CLAIMS, REAL_READ_CLAIM = pick.claim, pick.read_claims, pick.read_claim
REAL_CLAIM_REMOTE, REAL_RELEASE_CLAIM = pick.claim_remote, pick.release_claim


def fake_claim(git, repo, issue, **fields):
    if issue in CLAIMS:
        raise pick.ClaimTaken(f"#{issue} is already claimed by {CLAIMS[issue]['sha']}")
    CLAIMS[issue] = dict(fields, repo=repo, issue=issue, time=1, nonce="n", admitted=True,
                         request=f"{issue:08d}-0000-4000-8000-000000000000", sha=f"claim-{issue}")
    return CLAIMS[issue]


patch.object(pick, "claim", side_effect=fake_claim).start()
patch.object(pick, "claim_remote", side_effect=lambda git, repo: repo).start()
patch.object(pick, "read_claims", side_effect=lambda git, remote="origin": {n: c["sha"] for n, c in CLAIMS.items()}).start()
patch.object(pick, "read_claim", side_effect=lambda git, issue, remote="origin": CLAIMS.get(issue)).start()
patch.object(pick, "release_claim", side_effect=lambda git, issue, sha, remote="origin": CLAIMS.pop(issue)).start()

def fixture_roadmap(source, **query):
    if source == "heads":
        return {repo: {"main": "abc"} for repo in ("hr-relay", "dot-agents")}
    raise AssertionError((source, query))


REAL_ROADMAP_READ = sweep.github_poller.read
fixture_patch = patch.object(sweep.github_poller, "read", side_effect=fixture_roadmap)
fixture_patch.start()

L = sweep.limited
assert L(["⏺ working", "⎿  You've hit your 5-hour limit · resets 5pm"]) == "⎿  You've hit your 5-hour limit · resets 5pm"
assert L(["■ You’ve hit your usage limit. Try again in 3 days"]).startswith("■ You’ve hit")
assert L(["Weekly usage limit reached."]) == "Weekly usage limit reached."
# Output after the limit line makes it history; quoted limit text is not a limit screen.
assert L(["You've hit your limit", "⏺ Back at work"]) is None
assert L(["- the worker said you've hit your limit"]) is None
assert L([]) is None


# The dry-run plan reserves account capacity in priority order.
from unittest import TestCase
check = TestCase()
base = dict(status="Todo", kind="Task", later=False, assigned=False, blocked=False, busy=False,
            repo="hr-relay", branch="task/a/lane", paths=["src/a"], route=("codex", "gpt-6.2-sol", "medium", None),
            score=0, item="card", title="a / lane")
tickets = [dict(base, number=1, score=3), dict(base, number=2, paths=["src/a/file.ts"]),
           dict(base, number=3, paths=["src/b"]), dict(base, number=4, blocked=True, score=9),
           dict(base, number=5, status="In Progress", paths=["src/c"]),
           dict(base, number=6, paths=["src/c/sub"]), dict(base, number=7, later=True),
           dict(base, number=8, assigned=True, paths=["src/d"]), dict(base, number=9, kind="Feature")]
for t in tickets:
    t["branch"] += str(t["number"])

account = dict(id="seat", label="example")
def seat(ticket, held):
    return (account, ticket["route"], []) if len(held) < 1 else (None, None, ["capacity"])
plan = list(sweep.fill_plan(tickets, seat))
check.assertEqual([t["number"] for t, a, _ in plan if a], [1])
check.assertEqual({t["number"]: why for t, _, why in plan}[2], "no seat")
body = """## Owned paths

src/backend/logs/ (writers), tests/backend/logs*.ts

## Route

- Coder: claude (claude-sonnet-5-5, effort high) with Opus advisor · Reviewer: codex (gpt-6.2-sol, effort medium)
"""
check.assertEqual(sweep.coder_route(body), ("claude", "claude-sonnet-5-5", "high", "opus"))
# The card label cannot show +advisor for Codex: rejected since 25ea75d.
assert sweep.coder_route("Coder: codex / gpt-6.2-sol / high + opus advisor") is None
assert sweep.coder_route("Coder: grok / grok-4.7 / xhigh") == ("grok", "grok-4.7", "xhigh", None)
assert sweep.coder_route("Coder: cursor / grok-4.7-high / high") == ("cursor", "grok-4.7-high", "high", None)
assert sweep.coder_route("Coder: cursor / grok-4.7-high / xhigh") is None
coding_body = "Coder: cursor / grok-4.7-high / high\nReviewer: claude / claude-sonnet-5-5 / medium"
cursor_ticket = dict(base, number=25, body=coding_body, route=sweep.coder_route(coding_body))
assert next(sweep.fill_plan([cursor_ticket], seat))[1] == account
assert next(sweep.fill_plan([dict(cursor_ticket, body=coding_body.replace("claude-sonnet", "claude-opus"))],
                           seat))[2] == "Grok coding needs a Sonnet reviewer"
check.assertEqual(sweep.owned_paths(body), ["src/backend/logs/", "tests/backend/logs*.ts"])
check.assertEqual(sweep.owned_paths("Owned paths: selected service code and fixtures."), ["*"])

import sqlite3
from pathlib import Path

# Relevant fields from an Orca worker-start --full receipt, with identifiers redacted.
def full_start(dispatch, terminal):
    return {"state": "ready", "dispatchId": dispatch, "stage": "input_accepted", "turnStart": "observed",
            "effects": [{"kind": "worktree", "action": "reused", "id": "tree"},
                        {"kind": "setup", "action": "not_applicable", "state": "not_applicable"},
                        {"kind": "terminal", "role": "agent", "action": "created", "id": terminal, "surface": "visible"},
                        {"kind": "dispatch_input", "role": "agent", "id": terminal, "state": "accepted"}]}

receipt = dict(full_start("grok-dispatch", "grok-pane"), state="outcome_unknown", turnStart="unobserved",
               stage="turn_start_unobserved")
with patch.object(sweep.subprocess, "run", return_value=subprocess.CompletedProcess(
        [], 1, json.dumps({"ok": True, "result": receipt}), "")):
    assert sweep.runtime("orchestration", "worker-start", "--agent", "grok", "--full") == receipt


def option(argv, flag):
    return argv[argv.index(flag) + 1]


# Exercise launch through the real advisor file, claim requests, hold and Project-edit boundary. A repeated launch
# for the same claim replays the Task and the start instead of making a second worker.
from types import SimpleNamespace
with TemporaryDirectory() as tmp, patch.object(pick, "STATE", Path(tmp)):
    CLAIMS.clear()
    root = Path(tmp)
    card = []
    starts = []
    comments = []
    tasks = {}
    ticket = dict(base, number=51, sha="sha", base="origin/main", route=("claude", "claude-sonnet-5-5", "medium", "opus"))
    args = SimpleNamespace(anchor=None, run=None, repo_path=root)
    claim = fake_claim(None, "hr-relay", 51, starter="tick", run="fixture", host="local")
    def cli(*args):
        if args[0] == "git":
            return "sha" if "rev-parse" in args else ticket["branch"]
        if args[:4] == ("gh", "api", "-X", "POST"):
            check.assertTrue(starts)
            comments.append(args[-1].removeprefix("body="))
            raise sweep.OrcaError("comment receipt lost")
        if args[:2] == ("gh", "api"):
            check.assertIn("/issues/51/comments", args[3])
            return "1\n" if comments else ""
        check.assertEqual(args[:3], ("gh", "project", "item-edit"))
        card.append(args[-1])
        return ""
    def local(*args):
        verb = args[:2]
        if verb == ("orchestration", "task-create"):
            spec = option(args, "--spec")
            check.assertTrue(spec.startswith("/goal Implement julianthant/hr-relay#51"))
            check.assertCountEqual(spec.splitlines()[1:3], ["/worker", "Role: $worker"])
            check.assertIn("Claim: julianthant/hr-relay refs/claims/51 claim-51", spec)
            request = option(args, "--retry-request")
            check.assertNotEqual(request, claim["request"])
            tasks.setdefault(request, f"fixture-task{len(tasks) or ''}")
            return {"task": {"id": tasks[request], "spec": spec}}
        if verb == ("orchestration", "run-current"):
            return {"runId": "fixture"}
        if verb == ("worktree", "create"):
            return {"worktree": {"path": str(root), "branch": "refs/heads/" + ticket["branch"], "head": "sha", "id": "wt"}}
        if verb == ACCOUNT_SELECT:
            return {}
        if verb == ("account", "list"):
            return {"claude": {"activeAccountId": "seat"}}
        if verb == ("orchestration", "worker-start"):
            starts.append(args)
            check.assertEqual(option(args, "--task"), "fixture-task")
            check.assertEqual(option(args, "--retry-request"), claim["request"])
            check.assertEqual(json.loads((root / ".claude/settings.local.json").read_text()), {"advisorModel": "opus"})
            check.assertNotIn("--from", args)
            check.assertIn("--full", args)
            return full_start("fixture-dispatch", "fixture-terminal")
        check.assertEqual(verb, ("orchestration", "worker-show"))
        return {"dispatch": {"id": "fixture-dispatch", "assigneeHandle": "fixture-terminal", "runId": "fixture",
                             "taskId": "fixture-task"}, "worker": {"state": "ready", "worktreeId": "wt"}}

    with patch.object(sweep, "project_fields", return_value=("project", [("s","progress"),("c","coding"),("a",None)], ("c","needs-you"))), \
         patch.object(sweep, "runtime", local), patch.object(sweep, "command", cli), \
         patch.object(pick, "pick", return_value=(account, [])), patch.dict(os.environ, {"ORCA_TERMINAL_HANDLE":"fixture"}), redirect_stdout(io.StringIO()):
        with check.assertRaisesRegex(sweep.OrcaError, "comment receipt lost"):
            sweep.launch(root, dict(ticket, overlap_note="Overlaps #40 on `src/a`."), "local", args, root / "holds.json", claim)
        tree = {"path": str(root), "branch": "refs/heads/" + ticket["branch"], "id": "wt"}
        sweep.launch(root, dict(ticket, tree=tree, overlap_note="Overlaps #40 on `src/a`."), "local", args,
                    root / "holds.json", claim)
    check.assertEqual(len(starts), 1)
    check.assertEqual(len(tasks), 1)
    check.assertEqual(len(comments), 1)
    check.assertIn("Overlaps #40 on `src/a`.", comments[0])
    check.assertEqual(json.loads((root / "holds.json").read_text())["fixture-terminal"]["account"], "seat")

# A failed preparation undoes the worktree and Task and releases the claim. A lost start reply keeps the claim:
# the next fill resumes it, replays the same request, forwards a parked Codex menu once and then records Coding.
with TemporaryDirectory() as tmp:
    CLAIMS.clear()
    root = Path(tmp)
    holds = root / "holds.json"
    args = SimpleNamespace(anchor=None, run=None, dry_run=False, repo_path=root, holds=holds, issue=None)
    codex_ticket = dict(ticket, route=base["route"])
    screen = ["Switch model?"]
    operations = []
    preparation_failed = True
    refused = False
    lose = [False]
    workers = {}
    cancels = []
    cancel_fails = False
    active, selects = ["coord"], []  # the coordinator bot's Codex account
    restore_fails = [False]
    task_fails = [False]
    sends = []
    def recovery_runtime(*argv):
        verb = argv[:2]
        operations.append(verb)
        if verb == ("orchestration", "task-create") and task_fails[0]:
            task_fails[0] = False
            raise sweep.OrcaError("task store down")
        if verb == ACCOUNT_SELECT:
            if restore_fails[0] and argv[-1] == "coord":
                restore_fails[0] = False
                raise sweep.OrcaError("account switch refused")
            selects.append(argv[-1])
            if not preparation_failed:  # a racing selection holds the account while preparation fails
                active[0] = argv[-1]
            return {}
        if verb == ("account", "list"):
            return {"codex": {"activeAccountId": active[0]}}
        if verb == ("orchestration", "task-update"):
            cancels.append(argv)
            if cancel_fails:
                raise sweep.OrcaError("cancel refused")
            return {}
        if verb == ("orchestration", "worker-start"):
            import tomllib
            with (root / ".codex/config.toml").open("rb") as cfg:
                check.assertEqual(tomllib.load(cfg), {"notice": {"hide_rate_limit_model_nudge": True}})
            if refused:
                reply = {"ok": False, "error": {"message": "refused", "data": {"effectsApplied": False}}}
                with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess(argv, 1, json.dumps(reply), "")):
                    return real_command("orca", *argv)
            # Orca keys a start by its request: a repeat replays the first worker.
            workers.setdefault(option(argv, "--retry-request"), full_start("fixture-dispatch", "fixture-terminal"))
            if lose[0]:
                lose[0] = False
                raise subprocess.TimeoutExpired("worker-start", 1)
            return workers[option(argv, "--retry-request")]
        if verb == ("orchestration", "worker-show"):
            return dict(local(*argv), observation=None, terminal={"handle": "fixture-terminal"})
        if verb == ("orchestration", "send"):
            check.assertEqual(argv[argv.index("--to")+1], "run:fixture")
            check.assertIn(screen[0], argv[argv.index("--body")+1])
            sends.append(option(argv, "--retry-request"))
            return {"messageId": "notice"}
        if verb == ("terminal", "read"):
            return {"terminal": {"tail": screen}}
        return local(*argv)

    recovery_edits = []
    edit_fails = [False]
    real_command = sweep.command
    def recovery_command(*argv):
        if argv[:3] == ("gh", "project", "item-edit"):
            if edit_fails[0]:
                edit_fails[0] = False
                raise sweep.OrcaError("Project unavailable")
            recovery_edits.append(argv)
            return ""
        if "--git-path" in argv:
            return str(root / "info/exclude")
        if "get-url" in argv:
            return "git@github.com:julianthant/hr-relay.git"
        if "for-each-ref" in argv or "ls-remote" in argv:
            return ""
        return cli(*argv)

    card = dict(codex_ticket, agent=None, stage=None)
    def found_tree(path, items, repo, emit, host, counts):
        for t in items:
            t["tree"] = {"path": str(root), "branch": "refs/heads/" + ticket["branch"], "id": "wt"}
        return set()

    with (patch.object(sweep, "project_fields", return_value=("project", [("field", "coding")], ("field","needs-you"))),
          patch.object(sweep, "runtime", recovery_runtime), patch.object(sweep, "command", recovery_command),
          patch.object(sweep, "tickets", side_effect=lambda fresh=False: [dict(card)]),
          patch.object(sweep, "inventory", side_effect=found_tree),
          patch.object(pick, "pick", return_value=(account, [])), patch.object(pick, "STATE", root),
          patch.dict(os.environ, {"ORCA_TERMINAL_HANDLE": "fixture"}), redirect_stdout(io.StringIO()) as output):
        with sqlite3.connect(root / "state") as db:
            def launch():
                held = CLAIMS.get(51) or fake_claim(None, "hr-relay", 51, starter="tick", run="fixture", host="local")
                return sweep.launch(root, codex_ticket, "local", args, holds, held)
            with check.assertRaisesRegex(sweep.Unclaimed, f"codex account selection changed.*worktree {root}"):
                launch()
            check.assertEqual(cancels, [("orchestration", "task-update", "--id", "fixture-task",
                                         "--status", "failed", "--result", "cancelled")])
            check.assertNotIn(51, CLAIMS)
            cancel_fails = True
            with check.assertRaisesRegex(sweep.OrcaError, f"uncancelled Task fixture-task.*worktree {root}"):
                launch()
            cancel_fails = False
            # A failed preparation hands the coordinator its account back.
            check.assertEqual(selects, ["seat", "coord", "seat", "coord"])
            preparation_failed = False
            refused = True
            with check.assertRaisesRegex(sweep.OrcaError, "no start effects"):
                launch()
            check.assertNotIn(51, CLAIMS)
            check.assertEqual((selects[-2:], active), (["seat", "coord"], ["coord"]))
            # A failed restore is journaled even for a known no-effect start.
            restore_fails[0] = True
            with check.assertRaisesRegex(sweep.OrcaError, "no start effects") as exc:
                launch()
            check.assertIn("account switch refused", str(exc.exception.__notes__))
            check.assertEqual(active, ["seat"])
            pick.recover_local_selection(recovery_runtime)
            check.assertEqual((selects[-1], active), ("coord", ["coord"]))
            # A failed Task creation leaves the account alone and the issue available on the next fill.
            task_fails[0] = True
            selected = len(selects)
            with check.assertRaisesRegex(sweep.OrcaError, "task store down"):
                launch()
            check.assertNotIn(51, CLAIMS)
            check.assertEqual((len(selects), active), (selected, ["coord"]))
            refused = False
            lose[0] = True
            pick.STATE.joinpath("seat-requests.json").unlink(missing_ok=True)
            with check.assertRaisesRegex(sweep.OrcaError, "start receipt unavailable for Task fixture-task"):
                launch()
            # A lost reply still restores the previous account and keeps the claim for the next fill.
            check.assertEqual(active, ["coord"])
            check.assertIn(51, CLAIMS)
            refused = True
            with check.assertRaisesRegex(sweep.OrcaError, "resumed start for Task fixture-task pending"):
                launch()
            refused = False
            held = CLAIMS[51]
            replay = pick.start({}, "coder", 51, "local", codex_ticket["route"][:3], runtime=recovery_runtime,
                                worker_args=("--task", "fixture-task"), holds_path=holds, retry_request=held["request"],
                                request=held["request"], admission=(None, "hr-relay", "hr-relay", held["sha"]),
                                task_spec=pick.claim_line("hr-relay", 51, held["sha"]))
            check.assertEqual(replay["dispatch"], "fixture-dispatch")
            check.assertEqual(replay["route"], codex_ticket["route"])
            # The lost start's worker may be running: a failed replay of the Task, or a refusal, keeps the claim, the
            # Task and the worktree until the start is reconciled.
            cancelled = len(cancels)
            task_fails[0] = True
            with check.assertRaisesRegex(sweep.OrcaError, f"resumed start for Task None pending, worktree {root} kept"):
                launch()
            check.assertIn(51, CLAIMS)
            check.assertEqual(len(cancels), cancelled)
            check.assertTrue(root.exists())
            operations.clear()
            edit_fails[0] = True  # the Project write fails; the start is already confirmed
            sweep.fill_tick(args)
            check.assertIn("Project unavailable", output.getvalue())
            check.assertEqual(active, ["coord"])
            sweep.fill_tick(args)
            check.assertIn("waiting for operator input", output.getvalue())
            check.assertIn('"prompt": "Switch model?"', output.getvalue())
            check.assertEqual(json.loads(holds.read_text())["fixture-terminal"]["account"], "seat")
            card["stage"] = "Needs you"
            sweep.fill_tick(args)
            screen[:] = ["Hooks need review before continuing"]
            sweep.fill_tick(args)
            check.assertIn('"prompt": "Hooks need review before continuing"', output.getvalue())
            # One request per prompt: Orca replays a repeated notice instead of mailing it again.
            check.assertEqual(len(set(sends)), 2)
            check.assertEqual(sends[1], sends[2])
            check.assertEqual([edit[-1] for edit in recovery_edits], ["needs-you"])
            screen.clear()
            sweep.fill_tick(args)
            check.assertEqual([edit[-1] for edit in recovery_edits], ["needs-you", "coding"])
            card["agent"] = "coder gpt-6.2-sol medium @example"
            sweep.fill_tick(args)
    check.assertEqual(len(workers), 1)
    check.assertEqual(operations.count(("orchestration", "worker-start")), 0)  # fill uses the explicit replay's receipt
    check.assertNotIn(("terminal", "send"), operations)
    check.assertNotIn(("orchestration", "approve"), operations)

# The fleet's actual model menu has no question mark. Quoted prose is not a prompt.
menu = ["Approaching rate limits", "› 1. Switch to gpt-6-luna", "  2. Keep current model"]
check.assertEqual(sweep.codex_prompt(["unrelated transcript", *menu, "unrelated footer"]), "\n".join(menu))
check.assertIsNone(sweep.codex_prompt(['I did not see the "Hooks need review" screen.']))

# An in-pane worker cannot select somebody else's anchor even with a valid-looking Run.
with patch.dict(os.environ, {"ORCA_TERMINAL_HANDLE":"fixture"}), \
        patch.object(sweep, "runtime") as call:
    with check.assertRaisesRegex(sweep.OrcaError, "pane-less"):
        sweep.launch(None, ticket, "local", SimpleNamespace(anchor="external", run="run"), None, claim)
    call.assert_not_called()


# Dry-run reads the existing account ledger without pruning it or starting work.
from contextlib import ExitStack
with TemporaryDirectory() as tmp, ExitStack() as stack:
    CLAIMS.clear()
    root = Path(tmp)
    holds = root / "holds.json"
    holds.write_text('{"dead": {"host": "local"}}')
    stack.enter_context(patch.object(sweep, "tickets", return_value=[dict(ticket)]))
    stack.enter_context(patch.object(sweep, "inventory", return_value=set()))
    stack.enter_context(patch.object(sweep, "command", side_effect=["git@github.com:julianthant/hr-relay.git", "origin/main"]))
    stack.enter_context(patch.object(pick.account_usage, "load_config", return_value={}))
    stack.enter_context(patch.object(pick, "pick", return_value=(account, [])))
    launch = stack.enter_context(patch.object(sweep, "launch"))
    with redirect_stdout(io.StringIO()) as output:
        with patch.object(Path, "home", return_value=root):
            sweep.fill(SimpleNamespace(repo_path=root, dry_run=True, holds=holds, issue=None))
    check.assertFalse((root / ".local").exists())
    check.assertIn('would start', output.getvalue())
    check.assertIn('"issue": 51', output.getvalue())
    check.assertEqual(holds.read_text(), '{"dead": {"host": "local"}}')
    launch.assert_not_called()


# Only the chosen upstream base is fetched. A concurrent remote branch blocks the start.
with TemporaryDirectory() as temp, ExitStack() as stack:
    root = Path(temp)
    args = SimpleNamespace(repo_path=root, dry_run=False, issue=51, holds=root / "holds.json")
    calls = []
    raced = False
    def git(*argv):
        calls.append(argv)
        if "--git-path" in argv:
            return str(root / "info/exclude")
        if "get-url" in argv:
            return "git@github.com:julianthant/hr-relay.git"
        if "for-each-ref" in argv:
            return ""
        if "ls-remote" in argv:
            return "abc refs/heads/main" + ("\ndef refs/heads/task/a/lane" if raced and argv[-1] != "origin" else "")
        if "fetch" in argv:
            check.assertEqual(argv[3:], ("fetch", "--no-tags", "origin", "refs/heads/main:refs/remotes/origin/main"))
            return ""
        check.assertEqual(argv[3:], ("rev-parse", "--verify", "origin/main"))
        return "abc"

    stack.enter_context(patch.object(sweep, "command", git))
    stack.enter_context(patch.object(sweep, "tickets", side_effect=lambda fresh=False: [dict(ticket)]))
    stack.enter_context(patch.object(sweep, "inventory", return_value=set()))
    stack.enter_context(patch.object(sweep, "supervisor", return_value=([], "own")))
    stack.enter_context(patch.object(pick.account_usage, "load_config", return_value={}))
    stack.enter_context(patch.object(pick, "pick", return_value=(account, [])))
    start = stack.enter_context(patch.object(sweep, "launch"))
    stack.enter_context(redirect_stdout(io.StringIO()))
    CLAIMS.clear()
    sweep.fill_tick(args)
    check.assertEqual(start.call_args.args[1]["sha"], "abc")
    check.assertEqual(start.call_args.args[5], CLAIMS[51])
    check.assertEqual((CLAIMS[51]["starter"], CLAIMS[51]["run"], CLAIMS[51]["host"]), ("tick", "own", "local"))
    check.assertEqual([c[3] for c in calls][-3:], ["fetch", "ls-remote", "rev-parse"])
    raced = True
    CLAIMS.clear()
    with check.assertRaisesRegex(sweep.OrcaError, "base changed or task branch"):
        sweep.fill_tick(args)
    start.assert_called_once()
    check.assertEqual(CLAIMS, {})  # no claim for a start refused before it

    # A sleeping WSL host at discovery or at prelaunch refresh only removes overflow.
    raced = False
    host = "Juzzark-WSL"
    for failure in ("checkout", "inventory", "refresh"):
        start.reset_mock()
        CLAIMS.clear()
        scans = []
        def scan(path, items, repo, emit, target, counts):
            if target == host:
                scans.append(target)
                if failure == "inventory" or len(scans) == 2:
                    raise TimeoutError("inventory unavailable")
            return set()
        with (patch.object(pick.account_usage, "load_config", return_value={"hosts": {host: {"target_tickets": 1}}}),
              patch.object(pick.account_usage, "host_checkout", return_value="/remote/relay",
                           side_effect=OSError("checkout unavailable") if failure == "checkout" else None),
              patch.object(sweep, "inventory", side_effect=scan), redirect_stdout(io.StringIO()) as output):
            sweep.fill_tick(args)
        start.assert_called_once()
        assert start.call_args.args[0] == root.resolve() and start.call_args.args[2] == "local"
        assert host in output.getvalue() and "unavailable" in output.getvalue()


# A claim another Run's fill made stays pending there and still holds its seat. A Bug can start alongside live
# work on overlapping paths.
with TemporaryDirectory() as tmp, ExitStack() as stack:
    CLAIMS.clear()
    root = Path(tmp)
    stuck = dict(ticket, number=40, branch="task/a/stuck", paths=["src/occupied", "src/unrelated"], agent=None)
    overlap_ticket = dict(ticket, number=41, branch="task/a/overlap", kind="Bug", paths=["src/occupied/file"], agent=None)
    held = fake_claim(None, "hr-relay", 40, starter="tick", run="different", host="local")
    (root / "seat-requests.json").write_text(json.dumps({held["request"]: dict(
        account="held", label="held", route=base["route"], host="local", time=1, fallback=None)}))
    args = SimpleNamespace(repo_path=root, dry_run=False, issue=None, holds=root / "holds.json")
    stack.enter_context(patch.object(sweep, "command", git))
    raced = False
    stack.enter_context(patch.object(sweep, "tickets", side_effect=lambda fresh=False: [
        dict(t) for t in (stuck, overlap_ticket, dict(ticket, agent=None))]))
    stack.enter_context(patch.object(sweep, "supervisor", return_value=([], "own")))
    def live_inventory(path, issues, repo, emit, host, counts):
        next(t for t in issues if t["number"] == 40)["live"] = True
        return set()
    stack.enter_context(patch.object(sweep, "inventory", side_effect=live_inventory))
    stack.enter_context(patch.object(pick.account_usage, "load_config", return_value={}))
    picker = stack.enter_context(patch.object(pick, "pick", return_value=(account, [])))
    start = stack.enter_context(patch.object(sweep, "launch"))
    ceiling = stack.enter_context(patch.object(sweep, "over_ceiling", return_value=set()))
    output = stack.enter_context(redirect_stdout(io.StringIO()))
    sweep.fill_tick(args)
    check.assertIn("reconcile from its owning Run different", output.getvalue())
    starts = [call.args[1] for call in start.call_args_list]
    check.assertEqual([t["number"] for t in starts], [41, ticket["number"]])
    check.assertIn("#40", starts[0]["overlap_note"])
    check.assertIn("src/occupied", starts[0]["overlap_note"])
    check.assertNotIn("src/unrelated", starts[0]["overlap_note"])
    check.assertEqual(picker.call_args.kwargs["holds"][0]["account"], "held")
    check.assertEqual(sorted(CLAIMS), [40, 41, 51])

    # A shared file over the size ceiling refuses the second ticket while the first is live, naming both.
    for n in (41, 51):
        del CLAIMS[n]
    start.reset_mock()
    ceiling.return_value = {"src/occupied/file"}
    sweep.fill_tick(args)
    check.assertEqual([call.args[1]["number"] for call in start.call_args_list], [ticket["number"]])
    check.assertIn('"issue": 41, "reason": "live #40 owns over-ceiling src/occupied/file"', output.getvalue())
    output.truncate(0)
    output.seek(0)
    sweep.fill_tick(SimpleNamespace(**{**vars(args), "dry_run": True}))
    check.assertIn('"issue": 41, "reason": "live #40 owns over-ceiling src/occupied/file"', output.getvalue())
    check.assertNotIn('"issue": 41, "repo"', output.getvalue())  # no "would start" line for it

# The over-ceiling files are those the size guard lists at the base ref and the ticket owns, globs included.
with TemporaryDirectory() as tmp:
    sh = lambda *a: subprocess.run(["git", *a], cwd=tmp, check=True, capture_output=True)
    sh("init", "--quiet")
    (Path(tmp) / "README.md").write_text("x\n")
    sh("add", ".")
    sh("-c", "user.name=t", "-c", "user.email=t@t", "commit", "--quiet", "-m", "no guard")
    check.assertEqual(sweep.over_ceiling(tmp, "HEAD", ["src/a/**"]), set())  # no size guard: nothing listed
    guard = Path(tmp) / sweep.CEILINGS
    guard.parent.mkdir(parents=True)
    guard.write_text(json.dumps({"files": {"src/a/long.ts": 2338, "src/b/long.ts": 900}, "functions": {}}))
    sh("add", ".")
    sh("-c", "user.name=t", "-c", "user.email=t@t", "commit", "--quiet", "-m", "guard")
    check.assertEqual(sweep.over_ceiling(tmp, "HEAD", ["src/a/**"]), {"src/a/long.ts"})
    check.assertEqual(sweep.over_ceiling(tmp, "HEAD", ["src/c"]), set())
    check.assertEqual(sweep.over_ceiling(tmp, "HEAD~1", ["src/a/**"]), set())
    with check.assertRaises(sweep.OrcaError):
        sweep.over_ceiling(tmp, "origin/missing", ["src"])

# Two production starters race against real origins: fill (sweep) and a hand `seat.py claim` + `seat.py start`. Every
# claim goes through Git. One issue gets one worker, and distinct issues can both start.
def real_origins(root):
    sh = lambda *a: subprocess.run(["git", *a], cwd=root, check=True, capture_output=True, text=True)
    for repo in pick.REPOS:
        sh("init", "--quiet", "--bare", f"julianthant/{repo}.git")
    sh("clone", "--quiet", "julianthant/hr-relay.git", "tick")
    sh("clone", "--quiet", "julianthant/hr-relay.git", "hand")
    sh("clone", "--quiet", "julianthant/dot-agents.git", "dot")


def real_claims(stack):
    for name, real in (("claim", REAL_CLAIM), ("read_claims", REAL_READ_CLAIMS), ("read_claim", REAL_READ_CLAIM),
                       ("claim_remote", REAL_CLAIM_REMOTE), ("release_claim", REAL_RELEASE_CLAIM)):
        stack.enter_context(patch.object(pick, name, real))
    stack.enter_context(patch.object(pick, "list_open_issues", lambda repo: set(range(1, 100))))


CLAIM_GIT = ("ls-remote", "fetch", "cat-file", "hash-object", "commit-tree", "push")
REAL_COMMAND = sweep.command


def claim_router(root, fallback):
    """Fill's checkout reports a GitHub origin; claim git runs for real against the local bare repositories."""
    def route(*argv):
        if argv[0] == "git" and "get-url" in argv:
            return "https://github.com/julianthant/hr-relay.git"
        if argv[0] == "git" and any(v in argv for v in CLAIM_GIT) and "refs/heads/main" not in " ".join(argv):
            return REAL_COMMAND(*(a.replace("https://github.com/julianthant/", f"{root}/julianthant/") for a in argv))
        return fallback(*argv)
    return route

for hand_issue, simultaneous in ((51, False), (52, False), (52, True)):
    with TemporaryDirectory() as tmp, ExitStack() as stack:
        CLAIMS.clear()
        root = Path(tmp)
        real_origins(root)
        writes = []
        def other_command(*argv):
            if argv[0] == "git" and "--show-current" in argv:
                return ticket["branch"]
            if argv[:2] == ("gh", "api") and "/issues/" in argv[2]:
                return "Tier: backend"
            if argv[0] != "git":
                writes.append(argv)
            return git(*argv)
        workers = []
        def orca(*a, **_):
            if a[:2] == ("orchestration", "worker-start"):
                issue = 51 if "--task" in a else hand_issue
                workers.append((issue, option(a, "--retry-request")))
                return full_start(f"d{issue}", f"t{issue}")
            if a[:2] == ("orchestration", "task-create"):
                return {"task": {"id": "T", "spec": option(a, "--spec")}}
            if a[:2] == ("account", "list"):
                return {agent: {"activeAccountId": account["id"]} for agent in ("claude", "codex")}
            raise AssertionError(a)
        hand = root / "hand"
        def start_hand(issue, sha):
            spec = hand / "spec.md"
            spec.write_text("brief")
            check.assertEqual(pick.main(["start", "--role", "coder", "--issue", str(issue), "--claim", sha,
                                         "--checkout", str(hand), "--host", "local",
                                         "--route", "codex/gpt-6.2-sol/high", "--spec-file", str(spec)]), 0)

        def hand_start(issue):
            with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
                if pick.main(["claim", "--issue", str(issue), "--checkout", str(hand)]):
                    return
                start_hand(issue, json.loads(out.getvalue())["sha"])

        real_claims(stack)
        published = threading.Barrier(2) if simultaneous else None

        def publishing(git_):
            def publish(*a):
                out = git_(*a)
                if a[:2] == ("push", "--quiet") and not a[2].startswith("--force-with-lease="):
                    published.wait(5)
                return out
            return publish

        def race_claim(git_, repo, issue, **fields):
            if published:
                git_ = publishing(git_)
            elif fields.get("starter") == "tick":
                hand_start(hand_issue)
            return REAL_CLAIM(git_, repo, issue, **fields)

        stack.enter_context(patch.object(pick, "claim", side_effect=race_claim))
        stack.enter_context(patch.object(pick, "STATE", root))
        stack.enter_context(patch.object(pick, "HOLDS", root / "holds.json"))
        stack.enter_context(patch.object(sweep, "worker_settings"))
        card_write = stack.enter_context(patch.object(sweep, "review_card"))
        stack.enter_context(patch.object(sweep, "command", claim_router(root, other_command)))
        stack.enter_context(patch.object(sweep, "runtime", side_effect=orca))
        stack.enter_context(patch.object(sweep, "confirm_start"))
        stack.enter_context(patch.object(sweep, "tickets", side_effect=lambda fresh=False: [dict(ticket, agent=None, area="fleet")]))
        def found_tree(path, items, repo, emit, host, counts):
            for t in items:
                t["tree"] = {"path": str(root / "tick"), "branch": "refs/heads/" + ticket["branch"], "id": "wt"}
            return set()
        stack.enter_context(patch.object(sweep, "inventory", side_effect=found_tree))
        stack.enter_context(patch.object(sweep, "supervisor", return_value=([], "own")))
        stack.enter_context(patch.object(pick.account_usage, "load_config", return_value={}))
        stack.enter_context(patch.object(pick, "pick", return_value=(account, [])))
        output = stack.enter_context(redirect_stdout(io.StringIO()))
        args = SimpleNamespace(repo_path=root / "tick", dry_run=False, issue=None, holds=root / "holds.json")
        if simultaneous:
            def contend():
                held = pick.claim(pick.repo_git(hand), "hr-relay", hand_issue, starter="hand")
                start_hand(hand_issue, held["sha"])

            with ThreadPoolExecutor(1) as pool:
                contender = pool.submit(contend)
                decisions = sweep.fill_tick(args)
                contender.result()
        else:
            decisions = sweep.fill_tick(args)
        expected = [51] if hand_issue == 51 else [51, 52]
        claims = REAL_READ_CLAIMS(pick.repo_git(root / "tick"))
        check.assertEqual(sorted(claims), expected)
        check.assertEqual(sorted(workers), [
            (n, REAL_READ_CLAIM(pick.repo_git(root / "tick"), n)["request"]) for n in expected])
        check.assertEqual(decisions, {51: "claimed" if hand_issue == 51 else None})
        check.assertEqual(writes, [])
        # A later hand start of the sweep's ticket still cannot launch a duplicate.
        stack.enter_context(patch.object(pick, "claim", REAL_CLAIM))
        hand_start(51)
        check.assertEqual(sorted(n for n, _ in workers), expected)

# All tickets share a Project Area. Host capacity admits eleven disjoint claims while a fresh T3
# conflict blocks the second owner of an oversized file, including a conflict created in this fill.
for shared, inventory_delay in ((False, False), (True, False), (True, True)):
    with TemporaryDirectory() as tmp, ExitStack() as stack:
        root = Path(tmp)
        real_origins(root)
        real_claims(stack)
        stack.enter_context(patch.object(sweep, "command", claim_router(root, git)))
        numbers = range(70, 82) if not shared else range(70, 73)
        paths = lambda n: ["src/70"] if shared and n == 71 else [f"src/{n}"]
        stack.enter_context(patch.object(sweep, "tickets", side_effect=lambda fresh=False: [
            dict(ticket, agent=None, number=n, branch=f"task/a/{n}", paths=paths(n), area="fleet")
            for n in numbers]))
        starts = []
        def inventory(path, items, repo, emit, host, counts):
            counts[host] = len(starts)
            for t in items:
                if not inventory_delay and t["number"] in starts:
                    t["live"] = True
            return set()
        stack.enter_context(patch.object(sweep, "inventory", side_effect=inventory))
        stack.enter_context(patch.object(sweep, "over_ceiling", return_value={"src/70"}))
        stack.enter_context(patch.object(sweep, "supervisor", return_value=([], "own")))
        stack.enter_context(patch.object(pick.account_usage, "load_config", return_value={"local_target_tickets": 11}))
        stack.enter_context(patch.object(pick, "pick", return_value=(account, [])))
        stack.enter_context(patch.object(sweep, "launch", side_effect=lambda path, t, *a, **kw: starts.append(t["number"])))
        args = SimpleNamespace(repo_path=root / "tick", dry_run=False, issue=None, holds=root / "holds.json")
        decisions = sweep.fill_tick(args, emit=lambda *_: None)
        expected = [70, 72] if shared else list(range(70, 81))
        refused = {71: "live #70 owns over-ceiling src/70"} if shared else {81: "ticket target reached"}
        check.assertEqual(decisions, dict.fromkeys(expected) | refused)
        check.assertEqual(starts, expected)
        check.assertEqual(sorted(REAL_READ_CLAIMS(pick.repo_git(root / "tick"))), expected)

# Recovery must never launch from a claim that the original fill did not admit.
with TemporaryDirectory() as tmp, ExitStack() as stack:
    CLAIMS.clear()
    root = Path(tmp)
    fake_claim(None, "hr-relay", 51, starter="tick", run="own").update(admitted=False, time=int(sweep.time.time()))
    stack.enter_context(patch.object(sweep, "command", git))
    stack.enter_context(patch.object(sweep, "tickets", return_value=[dict(ticket, agent=None)]))
    stack.enter_context(patch.object(sweep, "inventory", return_value=set()))
    stack.enter_context(patch.object(sweep, "supervisor", return_value=([], "own")))
    start = stack.enter_context(patch.object(sweep, "launch"))
    sweep.fill_tick(SimpleNamespace(repo_path=root, dry_run=False, issue=None, holds=root / "holds.json"),
                   emit=lambda *_: None)
    start.assert_not_called()
    CLAIMS.clear()

# A stale provisional ref is released only after a complete inventory finds no worker holding the ticket.
for state in ("stale", "fresh", "live", "remote live", "remote unavailable", "dry run", "legacy", "native", "native live"):
    with TemporaryDirectory() as tmp, ExitStack() as stack:
        root = Path(tmp)
        CLAIMS.clear()
        repo = "dot-agents" if state.startswith("native") else "hr-relay"
        held = fake_claim(None, repo, 51, starter="hand", area="fleet")
        held.update(admitted=False, time=9 if state == "fresh" else 0)
        if state == "legacy":
            del held["admitted"]

        def scan_claim(path, items, repo, emit, host, counts=None):
            if host == "Juzzark-WSL" and state == "remote unavailable":
                raise OSError("offline")
            for t in items:
                if (state, host) in (("live", "local"), ("remote live", "Juzzark-WSL"), ("native live", "local")):
                    t["live"] = True
            return set()

        def command(*argv):
            if argv[-3:] == ("remote", "get-url", "origin"):
                return f"https://github.com/julianthant/{repo}.git"
            if argv[:2] == ("gh", "api") and "/issues/" in argv[2]:
                return "Branch: task/fleet/claim-admission"
            return git(*argv)

        stack.enter_context(patch.object(sweep.time, "time", return_value=600))
        stack.enter_context(patch.object(sweep, "command", command))
        stack.enter_context(patch.object(sweep, "tickets", side_effect=lambda fresh=False: [dict(ticket, agent=None)]))
        stack.enter_context(patch.object(sweep, "inventory", side_effect=scan_claim))
        stack.enter_context(patch.object(sweep, "supervisor", return_value=([], "own")))
        stack.enter_context(patch.object(pick.account_usage, "host_checkout", return_value=str(root)))
        stack.enter_context(patch.object(pick.account_usage, "load_config", return_value={
            "hosts": {"Juzzark-WSL": {"target_tickets": 0}}} if state.startswith("remote") else {}))
        stack.enter_context(patch.object(pick, "pick", return_value=(account, [])))
        start = stack.enter_context(patch.object(sweep, "launch"))
        release = stack.enter_context(patch.object(pick, "release_claim", side_effect=lambda git, issue, *_: CLAIMS.pop(issue)))
        args = SimpleNamespace(repo_path=root, dry_run=state == "dry run", issue=None, holds=root / "holds.json")
        decisions = sweep.fill_tick(args, emit=lambda *_: None)
        if state == "stale":
            check.assertEqual(decisions, {51: None})
            check.assertEqual(release.call_args.args[1:], (51, held["sha"], "hr-relay"))
            start.assert_called_once()
            check.assertTrue(start.call_args.args[-1]["admitted"])
        elif state.startswith("native"):
            check.assertEqual(decisions, {})
            if state == "native":
                check.assertEqual(release.call_args.args[1:], (51, held["sha"], "dot-agents"))
            else:
                release.assert_not_called()
            start.assert_not_called()
        else:
            check.assertEqual(decisions, {51: "claimed"})
            release.assert_not_called()
            start.assert_not_called()
        CLAIMS.clear()


# Bug 7: prose "test"/"tests" is no path, or every ticket overlaps the whole tests tree.
check.assertEqual(sweep.owned_paths("Owned paths: `src/a.ts` and its tests; focused test updates."), ["src/a.ts"])
check.assertEqual(sweep.owned_paths("Owned paths: src/a.ts, tests"), ["src/a.ts", "tests"])  # a listed path still counts

with TemporaryDirectory() as tmp:
    import tomllib
    cfg = Path(tmp) / ".codex/config.toml"
    cfg.parent.mkdir()
    cfg.write_text('[profile]\nname="unchanged"\n[notice] # existing notices\nhide_rate_limit_model_nudge = false\n')
    sweep.configure_codex_notice(Path(tmp))
    check.assertEqual(tomllib.loads(cfg.read_text()), {"profile": {"name": "unchanged"},
                                                       "notice": {"hide_rate_limit_model_nudge": True}})

    cfg.write_text('notice = { hide_other_banner = true }\n')
    sweep.configure_codex_notice(Path(tmp))
    check.assertEqual(tomllib.loads(cfg.read_text())["notice"], {"hide_other_banner": True,
                                                                 "hide_rate_limit_model_nudge": True})

# A Codex worktree keeps its .codex/ settings out of git status, so a coder cannot commit them.
with TemporaryDirectory() as tmp:
    repo, wt = Path(tmp) / "repo", Path(tmp) / "wt"
    run = lambda *argv: subprocess.run(["git", *argv], check=True, capture_output=True, text=True).stdout
    run("init", "-q", "-b", "main", str(repo))
    run("-C", str(repo), "-c", "user.name=F", "-c", "user.email=f@example.invalid", "commit", "-q", "--allow-empty", "-m", "base")
    run("-C", str(repo), "worktree", "add", "-q", "-b", "task/x", str(wt))
    for _ in range(2):
        sweep.worker_settings(wt, ("codex", "gpt-6.2-sol", "high", None))
    assert (wt / ".codex/config.toml").exists()
    check.assertEqual(run("-C", str(wt), "status", "--porcelain", "--untracked-files=all"), "")
    exclude = Path(run("-C", str(wt), "rev-parse", "--path-format=absolute", "--git-path", "info/exclude").strip())
    check.assertEqual(exclude.read_text().splitlines().count(".codex/"), 1)
    # The exclude is the clone's shared one: .codex/ stays out of the main checkout and every other worktree too.
    other = Path(tmp) / "other"
    run("-C", str(repo), "worktree", "add", "-q", "-b", "task/y", str(other))
    for checkout in (repo, other):
        (checkout / ".codex").mkdir(exist_ok=True)
        (checkout / ".codex/config.toml").write_text("x = 1\n")
        check.assertEqual(run("-C", str(checkout), "status", "--porcelain", "--untracked-files=all"), "")

with patch.object(sweep, "project_meta", return_value={"id": "project", "fields": {
        "Status": {"name": "Status", "id": "status", "options": [{"name": "In Progress", "id": "progress"}]},
        "Agent state": {"name": "Agent state", "id": "stage", "options": [{"name": "Coding", "id": "coding"},
                                                           {"name": "Needs you", "id": "waiting"}]},
        "Agent": {"name": "Agent", "id": "agent"}}}):
    check.assertEqual(sweep.project_fields()[2], ("stage", "waiting"))

# Git owns the fixture worktree and refs; only the Orca transport is simulated.
for interrupted in ("clean", "committed", "untracked", "preexisting"):
    with TemporaryDirectory() as tmp, sqlite3.connect(":memory:") as db:
        repo = Path(tmp) / "repo"
        checkout = Path(tmp) / "worker"
        def git_at(path, *argv):
            return subprocess.run(["git", "-C", str(path), *argv], check=True, capture_output=True, text=True).stdout.strip()
        repo.mkdir()
        git_at(repo, "init", "-b", "main")
        git_at(repo, "config", "user.name", "Fixture")
        git_at(repo, "config", "user.email", "fixture@example.invalid")
        git_at(repo, "commit", "--allow-empty", "-m", "base")
        base_sha = git_at(repo, "rev-parse", "HEAD")
        test_ticket = dict(ticket, base="main", sha=base_sha, route=base["route"])
        branch = test_ticket["branch"]
        if interrupted == "preexisting":
            git_at(repo, "branch", branch, base_sha)
        def worktree_runtime(*argv):
            verb = argv[:2]
            if verb == ("worktree", "create"):
                if interrupted == "preexisting":
                    git_at(repo, "worktree", "add", str(checkout), branch)
                else:
                    git_at(repo, "worktree", "add", "-b", branch, str(checkout), base_sha)
                return {"worktree": {"id": "fixture-tree", "head": base_sha, "path": str(checkout),
                                     "branch": "refs/heads/" + branch}}
            if verb == ("worktree", "rm"):
                check.assertNotIn("--force", argv)
                git_at(repo, "worktree", "remove", str(checkout))
                return {"removed": True}
            if verb == ("orchestration", "task-create"):
                return {"task": {"id": "fixture-task", "spec": option(argv, "--spec")}}
            if verb == ("orchestration", "task-update"):
                return {}
            if verb == ("account", "list"):
                return {"codex": {"activeAccountId": "coord"}}
            if verb == ACCOUNT_SELECT:
                if argv[-1] == "coord":
                    return {}
                if interrupted == "committed":
                    git_at(checkout, "commit", "--allow-empty", "-m", "someone's new commit")
                if interrupted == "untracked":
                    (checkout / "notes").write_text("keep my working copy")
                raise sweep.OrcaError("account selection failed")
            raise AssertionError(argv)

        with (patch.object(sweep, "runtime", worktree_runtime),
              patch.object(pick, "pick", return_value=(account, [])),
              patch.object(sweep, "project_fields", return_value=("p", [], ("s","needs-you"))),
              patch.object(sweep, "supervisor", return_value=([], "run")),
              redirect_stdout(io.StringIO()), check.assertRaisesRegex(sweep.OrcaError, "account selection failed")):
            CLAIMS.clear()
            sweep.launch(repo, test_ticket, "local", args, repo / "holds.json", fake_claim(None, "hr-relay", 51, starter="tick"))
        check.assertEqual(CLAIMS, {})
        check.assertEqual(checkout.exists(), interrupted != "clean")
        check.assertEqual(bool(git_at(repo, "branch", "--list", branch)), interrupted != "clean")
        if interrupted == "committed":
            check.assertNotEqual(git_at(checkout, "rev-parse", "HEAD"), base_sha)
        if interrupted == "untracked":
            check.assertEqual((checkout / "notes").read_text(), "keep my working copy")

# Legacy titles provide a branch when the body omits it; explicit branches win.
empty = {"nodes": [], "totalCount": 0}
def issue_row(number, title, body=""):
    return dict(number=number, title=title, body=body, issueType={"name": "Task"}, milestone=None,
                projectItems=empty, assignees=empty, subIssues=empty, closedByPullRequestsReferences=empty,
                labels=empty, blockedBy=empty, blocking=empty)

rows = [issue_row(473, "dashboard-frontend-speed / clock-tick-in-leaves: render labels"),
        issue_row(497, "driver-reads / CRM SSO route recovery: recover sign-in"),
        issue_row(506, "tests-reliability / timing-guesses: condition waits", "Branch: task/tests/explicit")]
def issue_page(nodes, more=False):
    return json.dumps({"data": {"repository": {"issues": {"nodes": nodes,
                                                          "pageInfo": {"hasNextPage": more, "endCursor": "c"}}}}})


with patch.object(sweep, "command", side_effect=lambda *a: issue_page(rows if "states=OPEN" in a else [])):
    parsed = sweep.tickets(fresh=True)
check.assertEqual([row["branch"] for row in parsed], ["task/dashboard-frontend-speed/clock-tick-in-leaves",
                  "task/driver-reads/crm-sso-route-recovery", "task/tests/explicit"])

review_base_row = issue_row(507, "tests / explicit target",
                            "Branch: `task/tests/explicit` from feature/tests. PR into `development`.")
review_base_ticket, = sweep.tickets(rows=[review_base_row])
assert "against base origin/development." in sweep.reviewer_spec("julianthant/hr-relay", review_base_ticket, "a" * 40, "coder")
native_row = issue_row(508, "fleet / explicit target", "Branch: `task/fleet/explicit`. PR into main.")
with patch.object(sweep, "github_state", return_value=[native_row]):
    native_ticket, = sweep.agent_tickets()
for agent, skill_lines in (("codex", ["Role: $reviewer", "/reviewer"]),
                           ("claude", ["/reviewer", "Role: $reviewer"])):
    spec = sweep.reviewer_spec("julianthant/dot-agents", native_ticket, "a" * 40, "coder", agent)
    assert spec.splitlines()[:3] == [f"/goal Review {'a' * 40} and return its verdict.", *skill_lines]
    assert "against base origin/main." in spec
legacy_ticket, = sweep.tickets(rows=[issue_row(509, "tests / legacy target")])
legacy_prs = [{"head": {"sha": sha * 40, "repo": {"full_name": repo}}, "base": {"ref": ref}}
              for sha, repo, ref in (("a", "julianthant/hr-relay", "development"),
                                     ("b", "julianthant/hr-relay", "feature/tests"),
                                     ("a", "fork/hr-relay", "feature/tests"))]
with patch.object(sweep, "command", return_value=json.dumps([legacy_prs])):
    assert "against base origin/development." in sweep.reviewer_spec("julianthant/hr-relay", legacy_ticket, "a" * 40, "coder")

research_body = ("Branch: none (read-only).\nReviewer: none (the orchestrator checks the report)\n"
                 "Coder: grok / grok-4.7 / xhigh\nOwned paths: none.\n")
research_ticket, = sweep.tickets(rows=[issue_row(762, "dependencies / package review: research", research_body)])
assert (research_ticket["branch"], research_ticket["base"], research_ticket["paths"]) == (None, "origin/development", [])

# The poller reads closed issues incrementally, while consumers only see its saved result.
with TemporaryDirectory() as tmp:
    calls, closed_rows = [], [dict(issue_row(n, f"c / {n}"), updatedAt=f"2026-11-23T10:0{n % 10}:00Z") for n in (1, 2)]

    def gh(*a):
        calls.append(("OPEN" if "states=OPEN" in a else "CLOSED", next((x for x in a if x.startswith("since=")), None)))
        if "states=OPEN" in a:
            return issue_page(rows[:2] if "endCursor=c" in a else rows[2:], more="endCursor=c" not in a)
        return issue_page(closed_rows if not calls[-1][1] else [dict(closed_rows[0], title="edited"), dict(rows[0], updatedAt="2026-11-23T11:00:00Z")])

    clock = [1_795_400_000]
    with patch.object(sweep, "SNAPSHOT", Path(tmp) / "issues.json"), patch.object(sweep, "command", gh), \
            patch.object(sweep.time, "time", lambda: clock[0]):
        snap = sweep.refresh_snapshot()
        check.assertEqual(len(snap["open"]), 3)
        # Two open pages and a closed delta one rebuild period back; the closed rebuild is a separate, later step.
        check.assertEqual(calls, [("OPEN", None), ("OPEN", None), ("CLOSED", "since=2026-11-23T02:01:20Z")])
        snap = sweep.rebuild_closed()
        check.assertEqual(calls[3:], [("CLOSED", None)])
        with patch.object(sweep.github_poller, "read", return_value=snap) as shared:
            sweep.tickets(), sweep.snapshot()
            check.assertEqual([request.args for request in shared.call_args_list], [("issues",), ("issues",)])
        check.assertEqual(len(calls), 4)
        clock[0] += 61
        snap = sweep.refresh_snapshot()
        check.assertEqual(calls[4:], [("OPEN", None), ("OPEN", None), ("CLOSED", "since=2026-11-23T02:11:20Z")])
        # An edited closed issue is replaced; one still open is never listed as closed.
        check.assertEqual([(i["number"], i["title"]) for i in snap["closed"]], [(2, "c / 2"), (1, "edited")])
        sweep.stale_snapshot()
        sweep.refresh_snapshot()
        check.assertEqual(calls[7:], [("OPEN", None), ("OPEN", None), ("CLOSED", "since=2026-11-23T02:12:21Z")])
        with patch.object(sweep, "SNAPSHOT", Path(tmp) / "missing" / "issues.json"):
            sweep.stale_snapshot()  # no snapshot yet (nor its directory): nothing to mark
        sweep.tickets(fresh=True)  # fill's refresh before side effects never uses a cached read
        check.assertEqual(len(calls), 12)
        clock[0] += 600
        sweep.refresh_snapshot()
        sweep.rebuild_closed()
        check.assertEqual(calls[-1], ("CLOSED", None))  # ten minutes on: a closed rebuild page again

# With no snapshot, the first refresh publishes the open issues before any optional rebuild page. A rebuild page that
# is refused by the local cap, fails with an HTTP error or times out (the clock moving on) changes nothing; the next
# call resumes from the same cursor and the closed list fills in.
with TemporaryDirectory() as tmp:
    closed_pages, failures = [], {2: sweep.github_poller.Unavailable("cap"), 4: ValueError("HTTP 502"),
                                  6: subprocess.TimeoutExpired("gh", 10)}

    def gh(*args):
        if "states=OPEN" in args:
            return issue_page(rows)
        if any(a.startswith("since=") for a in args):
            return issue_page([])
        closed_pages.append(args)
        if failure := failures.get(len(closed_pages)):
            clock[0] += 10
            raise failure
        served = len(closed_pages) - sum(1 for index in failures if index < len(closed_pages))
        return json.dumps({"data": {"repository": {"issues": {"nodes": [
            dict(issue_row(n, "closed"), number=1000 + n, updatedAt=f"{1000 - n}") for n in range(50 * served - 50, 50 * served)],
            "pageInfo": {"hasNextPage": True, "endCursor": str(served)}}}}})

    clock = [1_795_400_000]
    with patch.object(sweep, "SNAPSHOT", Path(tmp) / "issues.json"), patch.object(sweep, "command", gh), \
            patch.object(sweep.time, "time", lambda: clock[0]):
        snap = sweep.refresh_snapshot()
        check.assertEqual((snap["fetched"], len(snap["open"]), snap["closed"]), (clock[0], 3, []))
        while True:
            clock[0] += 45
            published = clock[0]
            check.assertEqual(sweep.refresh_snapshot()["fetched"], published)
            before = json.loads(sweep.SNAPSHOT.read_text())
            rebuilt = sweep.rebuild_closed()
            if len(closed_pages) in failures:
                check.assertIsNone(rebuilt)
                check.assertEqual(json.loads(sweep.SNAPSHOT.read_text()), before)
            elif "closed_scan" not in rebuilt:
                break
        check.assertEqual((len(rebuilt["closed"]), len(closed_pages)), (400, 11))
        # Each failed page is asked for again with the same cursor.
        cursors = [next((a for a in page if a.startswith("endCursor=")), None) for page in closed_pages]
        check.assertEqual(cursors[:7], [None, "endCursor=1", "endCursor=1", "endCursor=2", "endCursor=2",
                                        "endCursor=3", "endCursor=3"])

# The ten-minute closed rebuild reads one page per refresh and swaps in at its end, keeping rows updated meanwhile.
with TemporaryDirectory() as tmp:
    requests = []

    def gh(*args):
        state = "OPEN" if "states=OPEN" in args else "CLOSED"
        since = any(a.startswith("since=") for a in args)
        page = int(next((a.split("=")[1] for a in args if a.startswith("endCursor=")), 0))
        requests.append((state, since, page))
        if state == "OPEN":
            return issue_page([])
        if since:
            return issue_page([dict(issue_row(1, "edited"), updatedAt="2026-11-23T03:00:00Z")] if len(requests) == 8 else [])
        rows = [dict(issue_row(n, "old"), updatedAt="2026-11-23T01:00:00Z") for n in range(3 * page + 1, 3 * page + 4)]
        return json.dumps({"data": {"repository": {"issues": {"nodes": rows, "pageInfo": {
            "hasNextPage": page < 2, "endCursor": str(page + 1)}}}}})

    clock = [1_795_400_000]
    old = [dict(issue_row(1, "before"), updatedAt="2026-11-23T00:00:00Z")]
    with patch.object(sweep, "SNAPSHOT", Path(tmp) / "issues.json"), patch.object(sweep, "command", gh), \
            patch.object(sweep.time, "time", lambda: clock[0]):
        sweep.SNAPSHOT.write_text(json.dumps({"fetched": clock[0], "read": clock[0], "closed_full": clock[0] - 600,
                                              "open": [], "closed": old}))
        for refresh in range(3):
            clock[0] += 45
            sweep.refresh_snapshot()
            snap = sweep.rebuild_closed()
            check.assertEqual(requests[-2:], [("CLOSED", True, 0), ("CLOSED", False, refresh)])
            if refresh < 2:
                check.assertEqual([(i["number"], i["title"]) for i in snap["closed"]], [(1, "before")])
        check.assertNotIn("closed_scan", snap)
        check.assertEqual(snap["closed_full"], clock[0])
        check.assertEqual(sorted((i["number"], i["title"]) for i in snap["closed"]),
                          [(1, "edited")] + [(n, "old") for n in range(2, 10)])
        clock[0] += 45
        sweep.refresh_snapshot()
        check.assertIsNone(sweep.rebuild_closed())  # not due again for ten minutes
        check.assertEqual(requests[-1], ("CLOSED", True, 0))

# Bug 8: the roadmap moved here renders a recorded snapshot exactly as the live script did for the same GitHub
# replies (ROADMAP_BEFORE is that script's output), while reading issues from the shared snapshot.
import roadmap

def rm_card(status, agent, stage, area, project=5):
    return {"id": "item", "project": {"number": project, "owner": {"login": "julianthant"}},
            "status": status and {"name": status}, "agent": agent and {"text": agent},
            "stage": stage and {"name": stage}, "area": area and {"name": area}}
def rm_issue(n, state, updated, title, reason=None, cards=(), labels=(), blocked=(), parent=None, kids=0, done=0, ms=None, kind="Task"):
    conn = lambda xs: {"totalCount": len(xs), "nodes": list(xs)}
    return {"number": n, "title": title, "body": "Owned paths: `a`", "state": state, "stateReason": reason, "updatedAt": updated,
            "issueType": kind and {"name": kind}, "milestone": ms and {"title": ms}, "parent": parent and {"number": parent},
            "subIssuesSummary": {"total": kids, "completed": done} if kids else None,
            "assignees": conn([]), "subIssues": conn([{}] * kids), "closedByPullRequestsReferences": conn([]),
            "labels": conn([{"name": l} for l in labels]), "blockedBy": conn([{"number": b, "state": s} for b, s in blocked]),
            "blocking": conn([]), "projectItems": conn(list(cards))}
RM_OPEN = [rm_issue(10, "OPEN", "2026-11-23T09:00:00Z", "area / older", cards=[rm_card("Todo", None, "Queued", "Tick")], ms="Staging cut"),
        rm_issue(11, "OPEN", "2026-11-23T10:00:00Z", "area / newest", cards=[rm_card(None, None, None, None, 7), rm_card("In Progress", "coder m e @a", "Coding", "Roadmap")],
              labels=["later", "bug"], blocked=[(10, "OPEN"), (3, "CLOSED")], parent=1),
        rm_issue(12, "OPEN", "2026-11-23T09:30:00Z", "feature", kind="Feature", kids=3, done=1)]
RM_CLOSED = [rm_issue(3, "CLOSED", "2026-11-22T08:00:00Z", "done one", reason="COMPLETED", cards=[rm_card("Done", None, None, "Tick")]),
          rm_issue(4, "CLOSED", "2026-11-22T07:00:00Z", "dropped", reason="NOT_PLANNED", kind=None)]
RM_PR = lambda n, state: {"number": n, "title": f"pr {n}", "headRefName": f"task/a/{n}", "autoMergeRequest": None if n % 2 else {},
                          "headRefOid": "a" * 40, "baseRef": {"refUpdateRule": {"requiredStatusCheckContexts": ["tests"]}},
                          "commits": {"nodes": [{"commit": {"statusCheckRollup": {"contexts": {"nodes": [
                              {"name": "tests", "state": state}]}}}}]}, "isDraft": False,
                          "closingIssuesReferences": {"nodes": [{"number": 11, "repository": {"nameWithOwner": "julianthant/hr-relay"}}]},
                          "updatedAt": "2026-11-23T09:00:00Z"}
def rm_answer(args):
    """The recorded gh reply for one command line, for both the old and the moved script."""
    a = " ".join(args)
    if args[:2] == ["project", "view"]:
        return {"id": "proj"}
    if args[:2] == ["project", "field-list"]:
        return {"fields": [{"name": "Status", "options": [{"name": "Todo"}]}, {"name": "Area", "options": [{"name": "Tick"}, {"name": "Roadmap"}]}]}
    if args[:2] == ["api", "graphql"]:
        return {"data": {"relay": {"dev": {"nodes": [RM_PR(21, "PENDING"), RM_PR(22, "FAILURE")]},
                                   "staging": {"nodes": [RM_PR(30, "SUCCESS")]}}, "agents": {"task": {"nodes": []}}}}
    if "releases?per_page=1" in a:
        return [{"tag_name": "v1.2.0", "published_at": "2026-11-20T12:00:00Z"}]
    if "search/issues" in args:
        assert "q=repo:julianthant/hr-relay is:pr is:merged base:development merged:>2026-11-20" in args, args
        return {"total_count": 7, "items": [{}]}
    if a.startswith("api repos/julianthant/hr-relay/compare/"):
        return {"ahead_by": 4 if "staging..." in a else 9}
    if a == "api repos/julianthant/hr-relay/commits/main":
        return {"commit": {"committer": {"date": "2026-11-19T00:00:00Z"}}}
    if a.endswith("matching-refs/heads/cut/"):
        return [{"ref": "refs/heads/cut/2026-11-21"}]
    if "actions/runs" in a:
        return {"workflow_runs": [{"event": "schedule", "head_branch": "development", "conclusion": "success",
                                   "status": "completed", "created_at": "2026-11-23T06:00:00Z",
                                   "head_sha": "abc", "html_url": "u", "path": ".github/workflows/full.yml"}]}
    if "milestones" in a:
        return [{"title": "Staging cut"}, {"title": "Later"}]
    raise AssertionError(args)

ROADMAP_BEFORE = json.loads(
    "{\"areas\":[\"Tick\",\"Roadmap\"],\"milestones\":[\"Staging cut\",\"Later\"],\"issues\":[{\"n\":11,\"t\":\"area / newest\",\"type\":"
    "\"Task\",\"open\":true,\"done\":false,\"ms\":null,\"later\":true,\"parent\":1,\"kids\":0,\"kidsDone\":0,\"blockers\":[10],\"deps\""
    ":[10,3],\"who\":\"coder m e @a\",\"updated\":\"2026-11-23T10:00:00Z\",\"status\":\"In Progress\",\"agent\":\"Coding\",\"area\":\""
    "Roadmap\"},{\"n\":12,\"t\":\"feature\",\"type\":\"Feature\",\"open\":true,\"done\":false,\"ms\":null,\"later\":false,\"parent\":nul"
    "l,\"kids\":3,\"kidsDone\":1,\"blockers\":[],\"deps\":[],\"who\":null,\"updated\":\"2026-11-23T09:30:00Z\",\"status\":null,\"age"
    "nt\":null,\"area\":null},{\"n\":10,\"t\":\"area / older\",\"type\":\"Task\",\"open\":true,\"done\":false,\"ms\":\"Staging cut\",\"la"
    "ter\":false,\"parent\":null,\"kids\":0,\"kidsDone\":0,\"blockers\":[],\"deps\":[],\"who\":null,\"updated\":\"2026-11-23T09:00:"
    "00Z\",\"status\":\"Todo\",\"agent\":\"Queued\",\"area\":\"Tick\"},{\"n\":3,\"t\":\"done one\",\"type\":\"Task\",\"open\":false,\"done\":t"
    "rue,\"ms\":null,\"later\":false,\"parent\":null,\"kids\":0,\"kidsDone\":0,\"blockers\":[],\"deps\":[],\"who\":null,\"updated\":\""
    "2026-11-22T08:00:00Z\",\"status\":\"Done\",\"agent\":null,\"area\":\"Tick\"},{\"n\":4,\"t\":\"dropped\",\"type\":null,\"open\":fals"
    "e,\"done\":false,\"ms\":null,\"later\":false,\"parent\":null,\"kids\":0,\"kidsDone\":0,\"blockers\":[],\"deps\":[],\"who\":null,"
    "\"updated\":\"2026-11-22T07:00:00Z\",\"status\":null,\"agent\":null,\"area\":null}],\"pipeline\":{\"devPrs\":[{\"n\":21,\"t\":\"p"
    "r 21\",\"head\":\"task/a/21\",\"auto\":false,\"draft\":false,\"checks\":\"running\",\"issues\":[11],\"updated\":\"2026-11-23T09:"
    "00:00Z\"},{\"n\":22,\"t\":\"pr 22\",\"head\":\"task/a/22\",\"auto\":true,\"draft\":false,\"checks\":\"failing\",\"issues\":[11],\"up"
    "dated\":\"2026-11-23T09:00:00Z\"}],\"mergedSinceRelease\":7,\"devAheadOfStaging\":4,\"devAheadOfMain\":9,\"stagingPr\":[{"
    "\"n\":30,\"head\":\"task/a/30\",\"checks\":\"green\"}],\"release\":{\"tagName\":\"v1.2.0\",\"publishedAt\":\"2026-11-20T12:00:00Z"
    "\"},\"cuts\":[\"cut/2026-11-21\"],\"fullRun\":null}}")  # fullRun waits for its `full` job read (test_roadmap)

with TemporaryDirectory() as tmp:
    root = Path(tmp)
    from urllib.parse import unquote_plus
    poller = roadmap.github_poller.Poller()

    def fixture_issue_nodes(state, *_, query=None, **__):
        if getattr(query, "keywords", {}).get("repo") == "dot-agents":
            return []
        return RM_OPEN if state == "OPEN" else RM_CLOSED

    with (patch.object(roadmap, "STATE", root / "roadmap.json"),
          patch.object(sweep, "SNAPSHOT", root / "issues.json"),
          patch.object(sweep, "PROJECT_CACHE", root / "project.json"),
          patch.object(sweep, "issue_nodes", side_effect=fixture_issue_nodes),
          patch.object(sweep, "issue_page", side_effect=lambda state, since=None, *_, **kw: {
              "nodes": [] if since else RM_CLOSED, "pageInfo": {"hasNextPage": False, "endCursor": None}}),
          patch.object(roadmap, "github_query", lambda _: rm_answer(["api", "graphql"])["data"]),
          patch.object(poller.rest, "poll", lambda url, _: (
              200, None, json.dumps({"total_count": 7} if url.startswith("search/issues?")
                                   else rm_answer(["api", unquote_plus(url)])))),
          patch.object(roadmap, "readiness", return_value={})):
        poller.poll_runs()
        poller.set("heads", {"hr-relay": {"cut/2026-11-21": "cut"}, "dot-agents": {}})
        poller.set("project", {"id": "proj", "fields": {
            f["name"]: f for f in rm_answer(["project", "field-list"])["fields"]}})
        poller.set("prs", roadmap.pull_requests())
        poller.set("pipeline", roadmap.pipeline(poller))
        roadmap.poll_issues(poller)
        built = roadmap.publish_board(poller, None)
        check.assertEqual(roadmap.render()["pipeline"], built["pipeline"])

built.pop("generated")
check.assertIsNotNone(built.pop("githubFetchedAt"))
check.assertEqual(built.pop("agentIssues"), [])
for card in built["issues"]:
    check.assertEqual(card.pop("agentLabel"), {11: "Writing code", 10: "Waiting to start"}.get(card["n"]))
    live = card.pop("now")
    if card["n"] == 11:
        check.assertEqual((live["stage"], live["pr"]["n"]), (1, 21))
    else:
        check.assertIsNone(live)
    if card["open"] and card["type"] == "Task":
        check.assertFalse(card.pop("ready"))
        check.assertEqual(card.pop("holdReason"), "readiness unavailable")
check.assertEqual(built["pipeline"].pop("agentPrs"), [])
for pr in built["pipeline"]["devPrs"]:
    check.assertEqual(pr.pop("sha"), "a" * 40)
built["pipeline"]["stagingPr"] = [{k: p[k] for k in ("n", "head", "checks")} for p in built["pipeline"]["stagingPr"]]
check.assertEqual(built, {**ROADMAP_BEFORE, "tick": None})

# Project writes read IDs from the roadmap, including when its field options change.
with TemporaryDirectory() as tmp:
    reads = []
    edits = []
    fields = {"fields": [{"name": "Agent", "id": "f_agent"},
                         {"name": "Agent state", "id": "f_stage", "options": [{"name": "Coding", "id": "o_coding"}]},
                         {"name": "Step", "id": "f_step"}]}

    def gh(*a):
        if a[1:3] == ("project", "item-edit"):
            edits.append(a[-3:])
            return "{}"
        raise AssertionError(a)

    def project(source):
        reads.append(source)
        return {"id": "proj", "fields": {f["name"]: f for f in fields["fields"]}}

    with patch.object(sweep, "PROJECT_CACHE", Path(tmp) / "project.json"), patch.object(sweep, "command", gh), \
            patch.object(sweep.github_poller, "read", side_effect=project):
        card = {"item": "card"}
        sweep.review_card(card, "Coding", "coder")
        sweep.review_card(card, "Coding", "coder")
        check.assertEqual(reads, ["project", "project"])
        fields["fields"][1]["options"].append({"name": "Fixing", "id": "o_fixing"})
        sweep.review_card(card, "Fixing", "coder", "Fixing failing CI on a1b2c3d")
        check.assertEqual(edits[-1], ("f_step", "--text", "Fixing failing CI on a1b2c3d"))
        check.assertEqual(reads, ["project", "project", "project"])
    # A failed edit drops the cache through command(), so the next edit refetches.
    cache = Path(tmp) / "project.json"
    with patch.object(sweep, "PROJECT_CACHE", cache), patch.object(sweep.subprocess, "run",
            return_value=subprocess.CompletedProcess([], 1, "", "Could not resolve to a node")):
        with check.assertRaises(sweep.OrcaError):
            sweep.command("gh", "project", "item-edit", "--id", "card")
    check.assertFalse(cache.exists())

project_edit = ("gh", "project", "item-edit", "--id", "card", "--field-id", "agent", "--text", "coder")
with patch.object(sweep, "write_through") as write, patch.object(sweep, "stale_snapshot") as stale, \
        patch.object(sweep.subprocess, "run", return_value=subprocess.CompletedProcess(
            project_edit, 1, "", "error: no changes to make\n")):
    sweep.command(*project_edit)
    write.assert_called_once_with(project_edit)
    stale.assert_not_called()
    with check.assertRaisesRegex(sweep.OrcaError, "no changes to make"):
        sweep.command("gh", "project", "item-list")

# A poller that keeps returning stale data exhausts the wait without serving it.
clock, timeouts = [0], []

def stale_response(url, *, timeout):
    timeouts.append(timeout)
    return io.StringIO('{"data": {}, "stale": true, "ageSeconds": null}')

with patch.object(sweep.github_poller, "urlopen", stale_response), \
        patch.object(sweep.time, "monotonic", side_effect=lambda: clock[0]), \
        patch.object(sweep.time, "sleep", side_effect=lambda delay: clock.__setitem__(0, clock[0] + delay)):
    with check.assertRaisesRegex(sweep.github_poller.Unavailable, "stale"):
        REAL_ROADMAP_READ("issues", wait_for_fresh=3)
check.assertEqual((clock, timeouts), ([3], [3, 1]))

# The local roadmap survives an unavailable GitHub API and preserves the cached Area order.
with TemporaryDirectory() as tmp:
    root = Path(tmp)
    cache, snap = root / "project.json", root / "issues.json"
    snap.write_text(json.dumps({"open": RM_OPEN, "closed": RM_CLOSED, "fetched": 0}))
    with (patch.object(roadmap, "STATE", root / "roadmap.json"),
          patch.object(sweep, "PROJECT_CACHE", cache), patch.object(sweep, "SNAPSHOT", snap),
          patch.object(sweep, "command", side_effect=AssertionError("local render called GitHub")),
          patch.object(roadmap, "github_query", side_effect=AssertionError("local render called GitHub"))):
        check.assertEqual(roadmap.render()["areas"], [])
        cache.write_text(json.dumps({"id": "proj", "fields": {"Area": {"options": [{"name": "Driver"}]}}}))
        data = roadmap.render()
        check.assertEqual(data["areas"], ["Driver"])
        check.assertTrue(cache.exists())
        check.assertEqual([card["n"] for card in data["issues"]], [11, 12, 10, 3, 4])

# Orca identifies agent terminals separately from plain shells and links recovery worktrees to issues.
items = [dict(base, number=row["number"], branch=row["branch"], paths=[str(row["number"])]) for row in parsed]
items.append(dict(base, number=484, branch="task/speed/read", paths=["disjoint"]))
trees = [{"id": "agent", "branch": "refs/heads/" + items[0]["branch"]},
         {"id": "recovery", "branch": "refs/heads/task/driver-reads/crm-sso-recovery", "linkedIssue": 497},
         {"id": "shell", "branch": "refs/heads/" + items[2]["branch"]},
         {"id": "other", "branch": "refs/heads/task/closed/lane"}]
terms = [{"worktreeId": t["id"], "handle": t["id"], **({"agentIdentity": "codex"} if t["id"] != "shell" else {})}
         for t in trees]
with patch.object(sweep, "runtime", side_effect=[{"worktrees": trees, "truncated": False},
                                               {"terminals": terms, "truncated": False}]), redirect_stdout(io.StringIO()) as out:
    sweep.inventory(Path("/fixture"), items, "hr-relay")
    plan = list(sweep.fill_plan(items, lambda t, _: (account, t["route"], []), 484))
check.assertEqual([(t.get("occupied", False), t["busy"]) for t in items],
                  [(True, True), (True, True), (True, False), (False, False)])
check.assertIn("task/closed/lane", out.getvalue())

for host in ("local", "Juzzark-WSL"):
    counts, events = {}, []
    trees = [{"id": name, "branch": f"refs/heads/task/demo/{name}"} for name in ("open", "closed", "merged", "unknown")]
    terms = [{"worktreeId": tree["id"], "handle": tree["id"], "agentIdentity": "codex", "branch": tree["branch"]}
             for tree in trees]
    replies = {"worktree": {"worktrees": trees, "truncated": False},
               "terminal": {"terminals": terms, "truncated": False}}
    with (patch.object(sweep, "runtime", side_effect=lambda verb, *_: replies[verb]),
          patch.object(pick.account_usage, "host_orca", side_effect=lambda _, verb, *args: replies[verb])):
        sweep.inventory(Path("/fixture"), [], "hr-relay", lambda *event: events.append(event), host, counts,
                        closed={"closed", "merged"})
    check.assertEqual(counts[host], 2)
    check.assertEqual([event[1]["branch"] for event in events], ["task/demo/open", "task/demo/unknown"])
check.assertEqual([t["number"] for t, a, _ in plan if a], [484])

# A task report needs the current remote branch SHA and its own successful task workflow.
review_ticket = {"number": 41, "branch": "task/ui/header", "repo": "hr-relay"}
sha = "a" * 40
def fallback_ci(head, conclusion):
    with patch.object(sweep, "command", side_effect=[
        head, sweep.OrcaError("check runs unavailable"),
        json.dumps([{"headSha": head, "headBranch": "task/ui/header", "status": "completed",
                     "conclusion": conclusion}])]) as git:
        result = sweep.review_ci(review_ticket, sha)
        check.assertEqual(git.call_count, 3 if head == sha else 1)
        return result
assert fallback_ci(sha, "success") is True
assert fallback_ci(sha, "failure") is False
assert fallback_ci("b" * 40, "success") is None

# A green check for a different workflow or event must not satisfy dot-agents task CI.
agent_ticket = dict(review_ticket, repo="dot-agents")
agent_checks = json.dumps([{"check_runs": [{
    "head_sha": sha,
    "details_url": "https://github.com/julianthant/dot-agents/actions/runs/42/job/43",
}]}])
for workflow, event, expected in (("tests.yml", "pull_request", True), ("tests.yml", "push", None),
                                  ("unrelated.yml", "pull_request", None)):
    run = json.dumps({"head_sha": sha, "head_branch": agent_ticket["branch"], "event": event,
                      "path": f".github/workflows/{workflow}", "status": "completed", "conclusion": "success"})
    with patch.object(sweep, "command", side_effect=[sha, agent_checks, run, "[]"]) as git:
        assert sweep.review_ci(agent_ticket, sha) is expected
        assert git.call_count == (3 if expected else 4)


def review_fixture():
    ticket = dict(review_ticket, body="Reviewer: claude / claude-sonnet-5-5 / medium", item="card",
                  base="origin/development", route=("codex", "gpt-6.2-sol", "medium", None))
    state = {"coder": "coder", "expected": "coder", "path": "/fixture", "model": "gpt-6.2-sol",
                 "agent": "coder gpt-6.2-sol medium @seat", "history": [], "stage": "Coding"}
    return ticket, state



def check_worker_review_request(conclusion, *, verdict=False, lost=False, rerequest=False, no_seat=False,
                                followup=None, skip_case=None, search_lag=False):
    ticket, _ = review_fixture()
    head = [sha]
    # #89: the card and the Coder: line name a first coder (Opus) that never asked for review; only the
    # committing coder's model (gpt-6.2-sol) and recorded models may keep a reviewer model out.
    ticket.update(body="Branch: `task/ui/header`. PR into development.\n"
                       "Coder: claude / claude-opus-5-5 / medium\n"
                       "Reviewer: codex / gpt-6.2-sol / medium\nTier: backend",
                  agent="coder claude-opus-5-5 medium @seat", route=("claude", "claude-opus-5-5", "medium", None),
                  stage="Reviewing")
    args = SimpleNamespace(issue=None, coder=None)
    comments = [{"id": 123, "body": f"Review request: {sha}", "created_at": "2026-12-01T19:00:00Z",
                 "author_association": "OWNER"}]
    if verdict:
        comments.append(dict(comments[0], id=124, body=f"REVIEW VERDICT: FIX {sha}\n1. Fix the evidence."))
    tasks = [{"id": "task", "title": "#41 coder", "task_title": "#41 coder"}]
    workers = [{"dispatchId": "coder", "taskId": "task", "runId": "run", "dispatchStatus": "dispatched",
                "agentTerminalHandle": "coder-pane", "projection": {"liveness": {"verdict": "live"}}}]
    starts, notices = [], []
    coder = "coder"

    def enter_followup():
        nonlocal coder
        coder = "followup-coder"
        title = f"REVIEW VERDICT: FIX {sha}" if followup == "recorded" else "Apply review feedback"
        tasks[0] = {"id": "followup-task", "task_title": title}
        workers[0].update(dispatchId=coder, taskId="followup-task")

    if followup == "card":
        enter_followup()
        ticket["agent"] = "coder codex/gpt-6.2-sol/medium @seat · reviewer claude-opus-5-5 medium @other"
        tasks.extend([{"id": "review-parent", "task_title": "#41 reviewer"},
                      {"id": "review-followup", "task_title": "Continue the task"}])
        workers.append(dict(workers[0], dispatchId="review-followup", taskId="review-followup",
                            projection={"workspace": {"id": "tree"}, "liveness": {"verdict": "live"}}))
    if skip_case == "no review request":
        comments.clear()
    elif skip_case == "no reviewer route":
        ticket["body"] = "Reviewer: none\nTier: UI, simple"
    elif skip_case:
        workers.clear()

    def orca(*argv):
        match argv[:2]:
            case "orchestration", "task-list":
                assert argv[2:] == ("--run", "run", "--full")
                return {"tasks": tasks}
            case "orchestration", "worker-list":
                return {"workers": workers, "page": {"hasMore": False}}
            case "orchestration", "dispatch-show":
                worker = next((w for w in workers if w["taskId"] == argv[3]), None)
                return {"dispatch": {"id": worker["dispatchId"], "status": "dispatched"} if worker else None}
            case "orchestration", "worker-show":
                if argv[3] == "review-followup":
                    return {"dispatch": {"id": argv[3], "runId": "run", "taskId": "review-followup",
                                         "status": "dispatched", "followUpOf": "review-predecessor"},
                            "worker": {"worktreeId": "tree"}}
                if argv[3] == "review-predecessor":
                    return {"dispatch": {"id": argv[3], "runId": "run", "taskId": "review-parent", "status": "completed"}}
                assert argv[3] == coder, argv
                active = workers[0]
                worker = {"worktreeId": "tree"}
                if coder == "coder":
                    worker["startOptions"] = {"launch": {"effective": {"model": "gpt-6.2-sol"}}}
                return {"dispatch": {"id": coder, "runId": "run", "taskId": active["taskId"],
                                     "status": "dispatched", "assigneeHandle": "coder-pane"},
                        "worker": worker}
            case "worktree", "show":
                return {"worktree": {"id": "tree", "path": "/fixture", "branch": ticket["branch"]}}
            case "account", "list":
                return {"claude": {"activeAccountId": "seat"}, "codex": {"activeAccountId": "seat"}}
            case "orchestration", "worker-start":
                starts.append(argv)
                assert argv[argv.index("--from") + 1] == "supervisor"
                assert argv[argv.index("--model") + 1] != "gpt-6.2-sol"
                spec = argv[argv.index("--spec") + 1]
                assert {"Role: $reviewer", "/reviewer"} <= set(spec.splitlines())
                assert all(value in spec for value in ("julianthant/hr-relay#41", head[0],
                                                       "origin/development", "Dispatch " + coder))
                if lost:
                    raise sweep.OrcaError("lost reviewer receipt")
                tasks.append({"id": f"review-task{len(starts)}", "task_title": argv[argv.index("--task-title") + 1],
                              "spec": spec})
                workers.append(dict(workers[0], dispatchId=f"reviewer{len(starts)}", taskId=f"review-task{len(starts)}"))
                return full_start("reviewer", "reviewer-pane")
        raise AssertionError(argv)

    def github(*argv):
        if argv[:2] == ("git", "-C"):
            return "https://github.com/julianthant/hr-relay.git"
        if "repos/julianthant/hr-relay/issues/41/comments?per_page=100" in argv:
            return json.dumps([comments])
        if argv[:4] == ("gh", "api", "-X", "POST"):
            notices.append(argv[-1].removeprefix("body="))
            return ""
        if "repos/julianthant/hr-relay/issues/41/comments" in argv:
            return "125" if notices else ""
        if argv[:3] == ("gh", "api", f"repos/julianthant/hr-relay/git/matching-refs/heads/{ticket['branch']}"):
            return head[0]
        if argv[:5] == ("gh", "api", "--paginate", "--slurp",
                        f"repos/julianthant/hr-relay/commits/{head[0]}/check-runs?filter=all&per_page=100"):
            if not search_lag or conclusion is None:
                return '[{"check_runs": []}]'
            return json.dumps([{"check_runs": [{
                "head_sha": head[0],
                "status": "in_progress" if conclusion == "pending" else "completed",
                "conclusion": None if conclusion == "pending" else conclusion,
                "details_url": "https://github.com/julianthant/hr-relay/actions/runs/42/job/43",
            }]}])
        if search_lag and argv[:3] == ("gh", "api", "repos/julianthant/hr-relay/actions/runs/42"):
            return json.dumps({"head_sha": head[0], "head_branch": ticket["branch"],
                               "status": "in_progress" if conclusion == "pending" else "completed",
                               "conclusion": None if conclusion == "pending" else conclusion,
                               "path": ".github/workflows/development.yml", "event": "push"})
        if argv[:3] == ("gh", "run", "list"):
            if search_lag:
                return "[]"
            return json.dumps([{"headSha": head[0], "headBranch": ticket["branch"], "status": "completed",
                                "conclusion": conclusion}])
        raise AssertionError(argv)

    with TemporaryDirectory() as tmp, sqlite3.connect(":memory:") as db, ExitStack() as stack:
        stack.enter_context(patch.object(sweep, "tickets", return_value=[ticket]))
        stack.enter_context(patch.object(sweep, "supervisor", return_value=(["--from", "supervisor"], "run")))
        stack.enter_context(patch.object(sweep, "runtime", side_effect=orca))
        stack.enter_context(patch.object(sweep, "command", side_effect=github))
        stack.enter_context(patch.object(sweep, "worker_settings"))
        card_write = stack.enter_context(patch.object(sweep, "review_card"))
        stack.enter_context(patch.object(pick, "STATE", sweep.Path(tmp)))
        stack.enter_context(patch.object(pick, "HOLDS", sweep.Path(tmp) / "holds.json"))
        stack.enter_context(patch.object(pick, "pick", return_value=(None, ["full"]) if no_seat else
                                         ({"id": "seat", "label": "seat"}, [])))
        seat_start = stack.enter_context(patch.object(sweep.fleet_seat, "start", wraps=sweep.fleet_seat.start))
        logs = stack.enter_context(patch.object(sweep, "log"))
        if lost:
            with check.assertRaisesRegex(sweep.OrcaError, "lost reviewer receipt"):
                sweep.review_tick(args, db)
        else:
            sweep.review_tick(args, db)
        sweep.review_tick(args, db)
        sweep.review_tick(args, db)
        if rerequest:
            comments.append(dict(comments[0], id=124, body=f"REVIEW VERDICT: FIX {sha}"))
            sweep.review_tick(args, db)
            head[0] = "c" * 40
            if followup == "recorded":
                enter_followup()
            comments.append(dict(comments[0], id=125, body=f"Review request: {head[0]}"))
            sweep.review_tick(args, db)
            comments.append(dict(comments[0], id=126, body=f"REVIEW VERDICT: PUSH {head[0]}"))
            sweep.review_tick(args, db)
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master")}
        assert "reviews" not in tables and "review_mail" not in tables
        # #89: the coder's model is recorded once it asks for review on a green SHA, never at its start.
        recorded_models = sweep.recorded_coder_models(db, "julianthant/hr-relay", 41)
        # A green request that waits for a seat still records it, so a manual reviewer start excludes it.
        assert recorded_models == (["gpt-6.2-sol"] if starts or no_seat else []), recorded_models
        assert all(set(call.kwargs["coder_models"]) == {"gpt-6.2-sol"} for call in seat_start.call_args_list)
        assert no_seat or len(seat_start.call_args_list) == len(starts)
        assert card_write.call_count == (0 if lost else len(starts))
        not_green = conclusion in ("failure", "pending")
        expected_skip = (skip_case or ("already reviewed" if verdict else None)
                         or ("Task CI is not green for this SHA" if not_green else None)
                         or ("CI unknown" if conclusion is None else None))
        if expected_skip:
            assert [args[1]["reason"] for args, _ in logs.call_args_list if args[0] == "review skip"] == [expected_skip] * 3
    assert len(starts) == (1 + rerequest if conclusion == "success" and not (verdict or no_seat or skip_case) else 0)
    assert not no_seat or seat_start.call_args_list, "the green request never reached seat choice"
    assert len(notices) == (1 if not_green or no_seat else 0)  # a seat wait posts its notice
    if notices and not no_seat:
        assert sha in notices[0] and "not green" in notices[0]


check_worker_review_request("success")
check_worker_review_request("success", search_lag=True)
check_worker_review_request("pending", search_lag=True)
check_worker_review_request(None, search_lag=True)
check_worker_review_request("success", no_seat=True)
check_worker_review_request("failure")
check_worker_review_request("success", verdict=True)
check_worker_review_request("success", lost=True)
check_worker_review_request("success", rerequest=True)
check_worker_review_request("success", rerequest=True, followup="recorded")
check_worker_review_request("success", followup="card")
for reason in ("no review request", "no reviewer route", "no live coder found for the issue worktree"):
    check_worker_review_request("success", skip_case=reason)


def close_fixture(tmp, *, liveness="exited", settled=False, claim_failure=None, comment_lost=False,
                  worker_revived=False, merged=True, contained=False, dirty=False, refused=False, ticks=1,
                  host="local", reclaimable=False, standalone=False, published=False):
    root = Path(tmp)
    path = str(root / "task-tree")
    branch = "task/dev-auto/example"
    ref = "refs/heads/" + branch
    claim_ref, claim_sha = "refs/claims/41", "b" * 40
    origin = "https://github.com/julianthant/dot-agents.git"
    issue_repo = "dot-agents"
    snapshot_path = root / "issues.json"
    snapshot_path.write_text('{"open": [], "closed": [], "fetched": 42}')
    claim_remote = f"https://github.com/julianthant/{issue_repo}.git"
    worktree = "repo::" + path
    holds = root / "holds.json"
    handles = {"term_coder", "term_reviewer"}
    holds.write_text(json.dumps({handle: {"host": "local"} for handle in (*handles, "term_other")}))
    args = SimpleNamespace(repo_path=root, issue=None if standalone else 41, holds=holds, closed_worktrees={})
    card = dict(id="card", agent={"text": "coder"}, stage={"name": "Merging"},
                project={"number": 5, "owner": {"login": "julianthant"}})
    pr = dict(merged=True, headRefName=branch, headRefOid=sha, isCrossRepository=False,
              repository={"nameWithOwner": "julianthant/dot-agents"})
    issue = dict(issue_row(41, "dev-auto / example", f"Branch: dot-agents `{branch}`"), state="CLOSED",
                 projectItems={"totalCount": 1, "nodes": [card]},
                 closedByPullRequestsReferences={"totalCount": int(merged), "nodes": [pr] if merged else []})
    # Projected fields from the #551 worker-list and worker-show receipts.
    workers = [dict(dispatchId=dispatch, runId="run", taskId=dispatch + "-task", agentTerminalHandle=terminal if owns else None,
                    dispatchStatus="completed", projection={"workspace": {"id": worktree}, "host": {"kind": "local"}})
               for dispatch, terminal, owns in (("ctx_merge", "term_coder", True),
                                                ("ctx_review", "term_reviewer", True),
                                                ("ctx_initial", "term_coder", False))]
    if liveness == "exited" and not settled:
        workers[0]["dispatchStatus"] = "dispatched"
    workers[0]["projection"]["liveness"] = {"verdict": liveness}
    if reclaimable:
        workers[0]["terminalState"] = "reclaimable"
    workers[1]["terminalState"] = "released"
    events = []
    tree = dict(id=worktree, path=path, branch=ref, head=sha, isMainWorktree=False)
    present = True
    local_ref = sha
    remote_present = published
    claim_tip = claim_sha
    claim_pushes = 0
    comments = []

    def cli(*args, update_snapshot=True):
        nonlocal local_ref, remote_present, claim_tip, claim_pushes
        events.append(args)
        if args[:4] == ("gh", "api", "-X", "POST"):
            assert args[4:] == ("repos/julianthant/dot-agents/issues/41/comments", "-f", "body=Close finished by sweep")
            comments.append({"body": args[-1].removeprefix("body=")})
            if comment_lost:
                raise sweep.OrcaError("comment reply lost")
            return ""
        if args[:2] == ("gh", "api"):
            if args[2] == "--paginate":
                assert args[3:] == ("--slurp", "repos/julianthant/dot-agents/issues/41/comments")
                return json.dumps([comments])
            if args[-1] == "states=CLOSED":
                assert 'name:"dot-agents"' in args[4]
                return issue_page([] if standalone else [issue])
            if standalone:
                assert 'headRefName:"task/dev-auto/example"' in args[-1]
                return json.dumps({"data": {"repository": {"b0": {"nodes": [dict(pr, number=123)]}}}})
            assert args[-2:] == ("-F", "number=41"), args
            assert args[-3] == f"repo={issue_repo}"
            return json.dumps({"data": {"repository": {"issue": issue}}})
        if args[0] == "gh":
            assert args[1:3] == ("project", "item-edit")
            return REAL_COMMAND(*args, update_snapshot=update_snapshot)
        if args[3:5] == ("remote", "get-url"):
            return origin + "\n"
        if args[3:5] == ("worktree", "list"):
            return f"worktree {root}\0HEAD {sha}\0branch refs/heads/main\0\0" + (
                f"worktree {path}\0HEAD {sha}\0branch {ref}\0\0" if present else "")
        if args[3] == "status":
            return "?? notes.txt\n" if dirty else ""
        if args[3] == "rev-parse":
            assert args[4:] == ("--verify", ref)
            return local_ref + "\n"
        if args[3] == "fetch":
            assert args[4:] == ("--no-tags", "origin", "refs/heads/main:refs/remotes/origin/main")
            return ""
        if args[3] == "merge-base":
            assert args[4:] == ("--is-ancestor", sha, "origin/main")
            if not contained:
                raise sweep.OrcaError("git merge-base failed")
            return ""
        if args[3] == "ls-remote":
            if args[-1] == claim_ref:
                assert args[4] == claim_remote
                return f"{claim_tip}\t{claim_ref}\n" if claim_tip else ""
            return f"{sha}\t{ref}\n" if remote_present else ""
        if args[3] == "push":
            if args[-1] == ":" + claim_ref:
                assert not present and claim_tip == claim_sha
                assert args[4:] == ("--quiet", f"--force-with-lease={claim_ref}:{claim_sha}", claim_remote, ":" + claim_ref)
                claim_pushes += 1
                if claim_failure == "retry" and claim_pushes == 1:
                    raise sweep.OrcaError("claim push unavailable")
                if claim_failure == "race":
                    claim_tip = "c" * 40
                    raise sweep.OrcaError("stale claim lease")
                claim_tip = None
                return ""
        if args[3] == "for-each-ref":
            return f"{local_ref} {ref}\n" if local_ref else ""
        if args[3] == "update-ref":
            assert args[4:] == ("-d", ref, sha)
            local_ref = ""
            return ""
        raise AssertionError(args)

    def orca(*args):
        nonlocal present
        events.append(args)
        if args[:2] == ("worktree", "list"):
            return {"truncated": False, "worktrees": [tree] if present else []}
        if args[:2] == ("orchestration", "worker-list"):
            if host != "local" and "--on" not in args:
                return {"workers": [], "page": {"hasMore": False, "nextCursor": None}}
            if not present:
                return {"workers": [], "page": {"hasMore": False, "nextCursor": None}}
            if "--cursor" in args:
                return {"workers": workers[2:], "page": {"hasMore": False, "nextCursor": None}}
            return {"workers": workers[:2], "page": {"hasMore": True, "nextCursor": "recorded-cursor"}}
        if args[:2] == ("orchestration", "task-list"):
            return {"tasks": [{"id": "ctx_merge-task", "spec":
                    f"Claim: julianthant/{issue_repo} {claim_ref} {claim_sha}"}] if claim_tip else []}
        if args[:2] == ("orchestration", "worker-show"):
            worker = next(w for w in workers if w["dispatchId"] == args[3])
            terminal = worker["agentTerminalHandle"] or "term_coder"
            status = worker["dispatchStatus"]
            return {"dispatch": {"id": args[3], "runId": "run" if host == "local" else "run_remote", "taskId": worker["taskId"],
                                 "assigneeHandle": terminal, "status": status},
                    "projection": {"liveness": {"verdict": "live" if worker_revived else liveness}},
                    "worker": {"dispatchId": args[3], "worktreeId": worktree, "effects": [
                        {"kind": "terminal", "role": "agent", "action": "reused", "id": terminal}]}}
        if args[:2] == ("orchestration", "worker-stop"):
            assert args[3] == "ctx_merge" and liveness == "exited" and not worker_revived
            return {"dispatchId": args[3], "processAction": "closed_agent_terminal"}
        if args[:2] == ("orchestration", "worker-release"):
            assert settled or args[3] != "ctx_merge"
            return {"ctx_merge": {"state": "released", "reason": "closed_agent_terminal"},
                    "ctx_review": {"state": "already_released"},
                    "ctx_initial": {"state": "retained", "reason": "ownership_transferred"}}[args[3]]
        if args[:2] == ("terminal", "list"):
            return {"truncated": False, "terminals": []}
        if args[:2] == ("worktree", "rm"):
            assert args == ("worktree", "rm", "--worktree", "id:" + worktree)
            if refused:
                raise sweep.OrcaError("untracked leftovers")
            present = False
            return {"removed": True}
        raise AssertionError(args)

    def read_host(target, *args):
        assert target == host != "local", args
        return orca(*args)

    with sqlite3.connect(":memory:") as db, patch.object(pick, "HOLDS", holds), \
            patch.object(pick, "claim_remote", REAL_CLAIM_REMOTE), patch.object(pick, "release_claim", REAL_RELEASE_CLAIM), \
            patch.object(sweep, "supervisor", return_value=([], "run")), \
            patch.object(sweep, "SNAPSHOT", snapshot_path), \
            patch.object(sweep.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "")), \
            patch.object(sweep, "project_fields", return_value=("project", [("status", "progress"),
                         ("stage", "coding"), ("agent", None)] + ([('step', None)] if dirty else []), ("stage", "needs"))), \
            patch.object(sweep.github_poller, "read", return_value={"closed": []}), \
            patch.object(pick.account_usage, "load_config", return_value={"hosts": {"account-only": {}} |
                         ({host: {"target_tickets": 0}} if host != "local" else {})}), \
            patch.object(pick.account_usage, "host_checkout", return_value=str(root)), \
            patch.object(pick.account_usage, "host_orca", side_effect=read_host), \
            patch.object(pick.account_usage, "remote_output", side_effect=lambda target, _, argv: cli(*argv)), \
            patch.object(sweep, "runtime", side_effect=orca), patch.object(sweep, "command", side_effect=cli), \
            redirect_stdout(io.StringIO()) as output:
        for _ in range(ticks):
            try:
                sweep.close_tick(args, db)
            except sweep.OrcaError as e:
                assert claim_failure or comment_lost or not merged or dirty or refused, e
        pending = db.execute("SELECT workspace,claim FROM sweep_cleanup").fetchall()
        retired = {"closing", "close_notice", "close_request", "reviews"}
        assert not retired.intersection(row[0] for row in db.execute("SELECT name FROM sqlite_master"))

    # Native dot-agents cleanup edits are outside the HR Relay issue snapshot.
    check.assertEqual(json.loads(snapshot_path.read_text())["fetched"], 42)
    edits = [event[-3:] for event in events if event[:3] == ("gh", "project", "item-edit")]
    destructive = [event for event in events if event[:2] in
                   (RELEASE, ("worktree", "rm"), ("orchestration", "worker-stop"))]
    if reclaimable:
        assert worktree in args.closed_worktrees[host]
        assert '"branch": "task/dev-auto/example"' in output.getvalue()
        assert f'"host": "{host}"' in output.getvalue()
    if (liveness != "exited" and not reclaimable) or worker_revived:
        assert not destructive and not edits and present and local_ref == sha and claim_tip == claim_sha and not comments
        return
    if standalone:
        assert not present and local_ref == sha and claim_tip == claim_sha and not edits and not comments
        assert worktree in args.closed_worktrees[host]
        assert '"branch": "task/dev-auto/example"' in output.getvalue()
        return
    if not (merged or contained or published) or dirty or refused:
        assert present and local_ref == sha and claim_tip == claim_sha and not comments
        expected = [("stage", "--single-select-option-id", "needs")]
        if dirty:
            expected.append(("step", "--text", "Waiting for the operator to resolve a cleanup problem."))
        assert edits == expected
        if not merged:
            assert not destructive
            assert bool([event for event in events if event[3] == "merge-base"]) != dirty
        return
    assert not present and local_ref == (sha if published else "")
    assert remote_present == published
    if contained:
        assert sum(event[3] == "merge-base" for event in events) == 1
    assert [event[3] for event in events if event[:2] == ("orchestration", "worker-stop")] == (
        [] if settled else ["ctx_merge"])
    assert [event[3] for event in events if event[:2] == RELEASE] == (
        ["ctx_merge", "ctx_initial"] if settled else ["ctx_initial"])
    blocked = [("stage", "--single-select-option-id", "needs")]
    if claim_failure == "race":
        assert pending == [(worktree, claim_sha)]
        assert claim_tip == "c" * 40 and claim_pushes == 1 and not comments
        assert edits == blocked * ticks
    else:
        assert not pending
        assert claim_tip is None and claim_pushes == (2 if claim_failure == "retry" else 1)
        assert comments == [{"body": "Close finished by sweep"}]
        assert edits == (blocked if claim_failure or comment_lost else []) + [
            ("--field-id", "agent", "--clear"), ("--field-id", "stage", "--clear")]


for scenario in ({"liveness": "live"}, {"liveness": "unverifiable"}, {},
                 {"worker_revived": True}, {"settled": True}, {"settled": True, "worker_revived": True},
                 {"claim_failure": "retry", "ticks": 2}, {"claim_failure": "race", "ticks": 2},
                 {"comment_lost": True, "ticks": 2}, {"merged": False}, {"dirty": True}, {"refused": True}):
    with TemporaryDirectory() as tmp:
        close_fixture(tmp, **scenario)


# Screens recorded from live workers. Codex 2026-11-22 at and near its limit; Claude from the retired dev_auto.py tests.
CODEX_AT_LIMIT = [
    "■ You've hit your usage limit. Upgrade to Pro (https://chatgpt.com/explore/pro), visit",
    "  https://chatgpt.com/codex/settings/usage to purchase more credits or try again at 6:49 PM.",
    "",
    "  Approaching rate limits",
    "› 1. Switch to gpt-6-luna   Uses fewer credits for upcoming turns",
    "  2. Keep current model",
    "  3. Keep current model (never show again)   Hide future rate limit reminders about switching models",
]
CODEX_NEAR_LIMIT = [
    "• Ran python3 test_sweep.py",
    "⚠ Heads up, you have less than 5% of your 5h limit left.",
    "› Ask Codex to do anything",
    "  gpt-6.2-astra medium · ~/work/repo",
    "  ⚠ 5h limit: only 4% left · resets at 5:57 PM",
]
CODEX_SWITCHED = ["• Working (12s • esc to interrupt)", "› Ask Codex to do anything",
                  "  GPT-6-Luna medium · ~/work/repo"]
# Claude Code 2.1.330's wording, read from its installed binary: "You've hit your session limit" (5-hour) and
# "Usage limit reached · set to continue automatically ..."; its goal status line stays under the limit line.
CLAUDE_CURRENT = ["⏺ Running the tests.", "  ⎿  You've hit your session limit · resets 5am (America/Los_Angeles)",
                  "⏺ Goal paused · usage limit reached · resets 5am"]
assert sweep.limited(CLAUDE_CURRENT) == CLAUDE_CURRENT[1].strip()
assert sweep.limited(["Usage limit reached · set to continue automatically at 5am"])
assert sweep.limited([*CLAUDE_CURRENT, "⏺ Back at work."]) is None
CLAUDE_AT_LIMIT = ["⏺ Running the tests.", "  ⎿  You've hit your 5-hour limit · resets 5am (America/Los_Angeles)",
                   "Usage limit reached · continuing automatically at 5am · esc to cancel"]
CLAUDE_WORKING = ["⏺ Reading sweep.py", "✶ Prestidigitating… (5m 45s · ↓ 2.8k tokens)", "❯",
                  "  ⏵⏵ bypass permissions on (shift+tab to cycle) · esc to interrupt"]
assert sweep.screen_limit(CODEX_AT_LIMIT, {"agent": "codex", "model": "gpt-6.2-astra"}).startswith("■ You've hit")
assert sweep.screen_limit(CODEX_AT_LIMIT[3:], {"agent": "codex", "model": "gpt-6.2-astra"}) == "Approaching rate limits"
assert sweep.screen_limit(CODEX_SWITCHED, {"agent": "codex", "model": "gpt-6.2-astra"}) is None
assert sweep.screen_limit(CODEX_SWITCHED, {"agent": "codex", "model": None}) is None
assert sweep.screen_limit(CODEX_NEAR_LIMIT, {"agent": "codex", "model": "gpt-6.2-astra"}) is None
assert sweep.screen_limit(CLAUDE_AT_LIMIT, {"agent": "claude", "model": "claude-opus-5-5"}).startswith("Usage limit reached")
assert sweep.screen_limit(CLAUDE_AT_LIMIT[:2], {"agent": "claude", "model": "claude-opus-5-5"}).startswith("⎿  You've hit")
assert sweep.screen_limit(CLAUDE_WORKING, {"agent": "claude", "model": "claude-opus-5-5"}) is None
assert sweep.screen_limit(["Error: Quota exhausted"], {"agent": "antigravity"}) == "Error: Quota exhausted"
assert [l for l in CODEX_NEAR_LIMIT if sweep.NEAR_LIMIT.match(l)] == CODEX_NEAR_LIMIT[1:2] + CODEX_NEAR_LIMIT[-1:]
assert not sweep.NEAR_LIMIT.match("⚠ Heads up, you have less than 25% of your 5h limit left. Run /status for a breakdown.")
assert not sweep.NEAR_LIMIT.match("  ⚠ 5h limit: only 24% left · resets at 5:57 PM")
assert sweep.card_agent("coder gpt-6.2-astra medium @jzaw", False, "x2") == "coder gpt-6.2-astra medium @x2"
assert sweep.card_agent("coder m e @a · reviewer m e @b", True, "c") == "coder m e @a · reviewer m e @c"


class Fleet:
    """One coder in the coordinating Run, shaped like the recorded #553 worker-list and worker-show receipts."""

    def __init__(self, tmp, agent="codex", model="gpt-6.2-astra", screen=CODEX_NEAR_LIMIT):
        self.tmp = Path(tmp)
        self.holds = self.tmp / "holds.json"
        self.holds.write_text(json.dumps({"term_coder": {"account": "jzaw", "label": "jzaw", "host": "local"}}))
        self.agent, self.model, self.screen = agent, model, screen
        self.dispatch, self.terminal, self.status, self.state = "ctx_coder", "term_coder", "dispatched", "ready"
        self.terminal_state = None
        self.liveness, self.failure, self.wait = "live", None, None
        self.seats = ["jzaw", "x2"]  # the limited account is first in accounts.toml order
        self.superseded = False
        self.task_status = "dispatched"
        self.follow_row = False
        self.replacement = None
        self.transferred = False  # the follow-up owns the current attempt's pane, which lists no older attempt
        # The follow-up's own worker in its fresh pane, listed once it exists.
        self.follow_status, self.follow_liveness = "succeeded", "exited"
        self.effort = "medium" if model else None  # a follow-up Dispatch records no model or effort
        self.follow_of = None  # the Dispatch this one follows up
        self.orig_title = "#553 reviewer"  # the Task of the Dispatch it follows up
        self.orig_parent = None  # the Dispatch that original itself follows up, on a "#553 reviewer" Task
        self.bare = False  # the Task's newest attempt has no terminal or resource record
        self.started_retry = None  # whether the restart passed --retry-of
        self.start_error = None
        self.lose_start = False  # Orca starts the retry, but the response is lost
        self.note_error = None
        self.select_error = None  # selecting the coordinator's account fails
        self.stop_lost = False  # worker-stop applies, but its reply is lost
        self.active = "coord"
        self.events, self.cards, self.steps, self.now = [], [], [], 1_795_389_500
        self.comments = []
        self.seat_routes = None
        self.head = "a" * 40
        self.next_start = ("ctx_restart", "term_restart")
        self.fresh_spec = None
        self.ticket = dict(number=553, repo="hr-relay", item="card", agent=f"coder {model} medium @jzaw",
                           stage="Coding")
        self.other_tickets = []
        self.title = "#553 coder"
        self.claim = dict(sha="a" * 40, admitted=True, issue=553, repo="hr-relay",
                          request="00000553-0000-4000-8000-000000000000")
        self.claim_line = pick.claim_line("hr-relay", 553, self.claim["sha"])
        self.spec = f"/goal Implement julianthant/hr-relay#553 and report a green SHA.\n{self.claim_line}"
        self.worktree = "repo::/wt"
        self.branch = "task/test/work"
        self.notes = []
        self.followups = []  # Tasks Orca created for mail to a settled Dispatch
        self.note_lost = False  # the send to the replacement applies, but its reply is lost
        self.follow_retried = False  # Orca retried the follow-up Task; its newest attempt has no followUpOf
        self.follow_terminal = "term_follow"  # the fresh pane Orca starts a follow-up in; None before its worker record
        self.tickets_error = None
        self.cfg = None  # accounts.toml rows, when a test needs labels
        self.closed = False  # the issue has left the Project's open tickets
        self.host = "local"
        self.paired_proxy = False
        self.omit_show_handle = False
        self.receipts = {}  # Orca's recorded receipts by request id
        self.db = sqlite3.connect(":memory:")

    def orca(self, *args):
        self.events.append(args)
        verb = args[:2]
        if verb == ("orchestration", "task-list"):
            return {"tasks": [{"id": "task_coder", "run_id": "run", "task_title": self.title, "status": self.task_status,
                               "created_at": "2026-11-24 19:00:00", "spec": self.spec},
                              *([dict(id="task_replacement", run_id="run", task_title=self.replacement["title"],
                                      spec=self.replacement["spec"],
                                      created_at="2026-11-24 19:01:00" if self.replacement["newer"] else "2026-11-24 18:59:00")]
                                if self.replacement and self.replacement["task_listed"] else []),
                              *self.followups,
                              *([{"id": "task_orig", "run_id": "run", "task_title": self.orig_title}]
                                if self.follow_of or (self.replacement or {}).get("follow_of") else []),
                              *([{"id": "task_root", "run_id": "run", "task_title": "#553 reviewer"}] if self.orig_parent else [])]}
        if verb == ("orchestration", "worker-list"):
            row = dict(dispatchId=self.dispatch, taskId="task_coder", runId="run", workerState=self.state,
                       dispatchStatus=self.status, agentTerminalHandle=self.terminal, terminalState=self.terminal_state,
                       resource={"ownerDispatchId": "ctx_follow" if self.transferred else self.dispatch},
                       projection={"host": {"kind": "local"}, "workspace": {"id": self.worktree},
                                   "liveness": {"verdict": self.liveness}})
            if self.host != "local":
                if "--on" in args:
                    assert args[args.index("--on") + 1] == self.host
                else:
                    assert "--include-remote" in args
                    row = dict(row, server={"name": self.host}, projection=None, resource=None)
                return {"workers": [row],
                        "page": {"hasMore": False, "nextCursor": None}}
            manual, remote = [], []
            if self.replacement:
                manual = [dict(row, dispatchId="ctx_manual", taskId="task_replacement", agentTerminalHandle="term_manual",
                               dispatchStatus=self.replacement["status"], workerState="ready",
                               resource={"ownerDispatchId": "ctx_manual"},
                               projection=dict(row["projection"], workspace={"id": self.replacement["worktree"]},
                                               liveness={"verdict": self.replacement["liveness"]}))]
                if self.replacement["remote"]:
                    if "--include-remote" in args:
                        remote = [dict(manual[0], server={"name": "peer"}, projection=None)]
                    manual = []
            # An older attempt on the same pane is history.
            old = dict(row, dispatchId="ctx_older", dispatchStatus="failed", resource={"ownerDispatchId": "ctx_older"})
            # A follow-up's predecessor can be listed while the pane belongs to the newer Dispatch.
            before = [dict(row, dispatchId="ctx_followed", resource={"ownerDispatchId": self.dispatch})] if self.superseded else []
            # The Task's earlier attempt on its own, older pane is history too.
            retried = dict(row, dispatchId="ctx_first", dispatchStatus="failed", workerState="failed",
                           agentTerminalHandle="term_first", resource={"ownerDispatchId": "ctx_first"})
            # After a retry, the replaced attempt stays listed behind it.
            replaced = [dict(row, dispatchId="ctx_coder", dispatchStatus="failed", workerState="stopped",
                             agentTerminalHandle="term_coder", resource={"ownerDispatchId": "ctx_coder"})
                        ] if self.dispatch == "ctx_restart" else []
            # A settled follow-up Task's newer Dispatch on the same pane.
            follow = [dict(row, dispatchId="ctx_follow", taskId="task_follow", dispatchStatus="succeeded",
                           workerState="succeeded", resource={"ownerDispatchId": "ctx_follow"})] if self.follow_row else []
            fresh = [dict(row, dispatchId="ctx_follow", taskId="task_follow", agentTerminalHandle=self.follow_terminal,
                          dispatchStatus=self.follow_status, workerState="ready" if self.follow_status == "dispatched" else "succeeded",
                          resource={"ownerDispatchId": "ctx_follow"},
                          projection={"host": {"kind": "local"}, "liveness": {"verdict": self.follow_liveness}})
                     ] if self.followups and self.follow_terminal and self.follow_terminal != self.terminal else []
            olds = [] if self.transferred else [old]
            if self.bare:
                newest = dict(row, dispatchId="ctx_newest", dispatchStatus="succeeded", workerState="succeeded",
                              agentTerminalHandle=None, resource=None)
                return {"workers": [newest, retried], "page": {"hasMore": False, "nextCursor": None}}
            manual_is_newer = self.replacement and self.replacement["newer"]
            peers = [*manual, row] if manual_is_newer else [row, *manual]
            return {"workers": [*fresh, *follow, *before, *peers, *olds, retried, *replaced, *remote],
                    "page": {"hasMore": False, "nextCursor": None}}
        if verb == ("worktree", "show"):
            assert args[2:] == ("--worktree", "id:" + self.worktree), args
            return {"worktree": {"id": self.worktree, "path": str(self.tmp), "branch": self.branch}}
        if verb == ("orchestration", "dispatch-show") and args[3] == "task_follow":
            current = "ctx_follow_retry" if self.follow_retried else "ctx_follow"
            return {"dispatch": {"id": current, "status": self.follow_status, "task_id": "task_follow",
                                 "run_id": "run", "retry_of_dispatch_id": "ctx_follow" if self.follow_retried else None,
                                 "follow_up_of_dispatch_id": None if self.follow_retried else "ctx_restart"}}
        if verb == ("orchestration", "dispatch-show") and args[3] == "task_replacement":
            return {"dispatch": {"id": "ctx_manual", "status": self.replacement["status"], "run_id": "run",
                                 "task_id": "task_replacement", "retry_of_dispatch_id": None,
                                 "follow_up_of_dispatch_id": self.replacement["follow_of"]}}
        if verb == ("orchestration", "worker-show") and args[3] == "ctx_follow_retry":
            return {"dispatch": {"id": "ctx_follow_retry", "runId": "run", "taskId": "task_follow",
                                 "retryOfDispatchId": "ctx_follow", "followUpOf": None},
                    **self.follow_worker("ctx_follow_retry")}
        if verb == ("orchestration", "worker-show") and args[3] == "ctx_follow":
            return {"dispatch": {"id": "ctx_follow", "runId": "run", "taskId": "task_follow", "followUpOf": "ctx_restart",
                                 "status": self.follow_status, "assigneeHandle": self.follow_terminal, "lastFailure": None},
                    "projection": {"liveness": {"verdict": self.follow_liveness}},
                    **self.follow_worker("ctx_follow")}
        if verb == ("orchestration", "dispatch-show"):
            # Recorded shape: only the newest Dispatch's id and status.
            return {"dispatch": {"id": self.dispatch, "status": self.status, "taskId": None, "assigneeHandle": None}}
        if verb == ("orchestration", "worker-show") and args[3] == "ctx_root":
            return {"dispatch": {"id": "ctx_root", "runId": "run", "taskId": "task_root", "followUpOf": None}}
        if verb == ("orchestration", "worker-show") and args[3] == "ctx_orig":
            return {"dispatch": {"id": "ctx_orig", "runId": "run", "taskId": "task_orig", "followUpOf": self.orig_parent}, "worker": {"startOptions": {"launch": {
                "effective": {"agent": "codex", "model": "gpt-6.2-sol", "effort": "xhigh"}}}}}
        if verb == ("orchestration", "worker-show") and args[3] == "ctx_manual":
            return {"dispatch": {"id": "ctx_manual", "runId": "run", "taskId": "task_replacement",
                                 "status": self.replacement["status"], "followUpOf": self.replacement["follow_of"]},
                    "worker": {"state": "ready", "worktreeId": self.replacement["worktree"],
                               "startOptions": {"launch": {"effective": {}}}},
                    "projection": {"liveness": {"verdict": self.replacement["liveness"]}}}
        if verb == ("orchestration", "worker-show"):
            assert args[3] == self.dispatch, args
            retry = "ctx_coder" if self.dispatch == "ctx_restart" and self.started_retry is not False else None
            return {"dispatch": {"id": self.dispatch, "runId": "run", "taskId": "task_coder", "status": self.status,
                                 "assigneeHandle": None if self.omit_show_handle else self.terminal, "lastFailure": self.failure,
                                 "retryOfDispatchId": retry, "followUpOf": self.follow_of},
                    "worker": {"state": self.state, "worktreeId": self.worktree, "dispatchId": self.dispatch,
                               "effects": [{"kind": "terminal", "role": "agent", "action": "created", "id": self.terminal}],
                               "startOptions": {"launch": {"effective": {"agent": self.agent, "model": self.model,
                                                                         "effort": self.effort}}}},
                    "projection": {"liveness": {"verdict": self.liveness},
                                   "resource": {"releaseState": self.terminal_state}},
                    "terminal": {"handle": self.terminal, "agentWait": self.wait}, "observation": {"agentWait": self.wait}}
        if verb == ("terminal", "read"):
            if args[3] == "term_manual":
                return {"terminal": {"handle": "term_manual", "tail": self.replacement["screen"], "source": "screen"}}
            return {"terminal": {"handle": self.terminal, "tail": self.screen, "source": "screen"}}
        if verb == ("orchestration", "worker-stop") and args[3] == "ctx_follow":
            self.follow_status = "failed"
            return {"dispatchId": "ctx_follow", "state": "stopped", "alreadySettled": False,
                    "processAction": "closed_agent_terminal"}
        if verb in (("orchestration", "worker-stop"), ("orchestration", "worker-abandon")):
            if verb[1] == "worker-stop" and self.liveness == "exited" and self.terminal not in getattr(
                    self, "live_handles", {self.terminal}):
                self.state = "stop_unknown"
                return {"dispatchId": self.dispatch, "state": "stop_unknown", "alreadySettled": False,
                        "processAction": "unknown", "lastError": "Its terminal closed, but the agent was not proven stopped."}
            self.state, self.status, self.failure = "stopped", "failed", "stopped"
            if self.stop_lost:
                self.stop_lost = False
                raise sweep.OrcaError("{'code': 'runtime_unavailable', 'message': 'stop reply lost'}")
            return {"dispatchId": self.dispatch, "state": "abandoned" if verb[1] == "worker-abandon" else "stopped",
                    "alreadySettled": False, "stale": False,
                    "processAction": "none" if verb[1] == "worker-abandon" else "closed_agent_terminal"}
        if verb == ACCOUNT_SELECT:
            if self.select_error and args[-1] == "coord":
                raise self.select_error
            self.active = args[-1]
            return {}
        if verb == ("account", "list"):
            return {agent: {"activeAccountId": self.active} for agent in (self.agent, "claude", "codex")}
        if verb == ("orchestration", "worker-start"):
            if self.host != "local":
                assert args[args.index("--on") + 1] == self.host
            if self.start_error:
                raise self.start_error
            if "--spec" in args:
                self.fresh_spec = args[args.index("--spec") + 1]
                assert "--retry-of" not in args and "--task" not in args, args
                assert self.status in ("failed", "completed"), args
            elif args[args.index("--task") + 1] == "task_follow":
                # The follow-up Task retries in its own pane's worktree.
                assert args[args.index("--retry-of") + 1] == "ctx_follow" and self.follow_status == "failed", args
                self.follow_status, self.followups = "retried", []
                return full_start("ctx_follow2", "term_follow2")
            else:
                # The same Task retries unless Orca already made it ready.
                assert args[args.index("--task") + 1] == "task_coder"
                assert ("--retry-of" not in args) if self.task_status == "ready" else args[args.index("--retry-of") + 1] == self.dispatch
                assert "--task-title" not in args and self.status == "failed", args
            self.started_retry = "--retry-of" in args
            assert args[args.index("--worktree") + 1] == "id:" + self.worktree
            self.dispatch, self.terminal = self.next_start
            self.status, self.state, self.liveness, self.failure = "dispatched", "ready", "live", None
            self.screen = CLAUDE_WORKING
            if self.lose_start:
                raise sweep.OrcaError("timed out")
            return full_start(self.dispatch, self.terminal)
        if verb == ("orchestration", "send"):
            if args[args.index("--to") + 1] == "dispatch:ctx_restart":
                if self.note_error:
                    raise self.note_error
                request = args[args.index("--retry-request") + 1] if "--retry-request" in args else None
                if request in self.receipts:
                    return self.receipts[request]  # Orca replays an applied request
                self.notes.append(args[args.index("--body") + 1])
                receipt = {"delivery": "queued"}
                if self.status != "dispatched":
                    # Mail to a settled Dispatch starts a follow-up Task and Dispatch.
                    self.followups.append({"id": "task_follow", "run_id": "run", "spec": args[args.index("--body") + 1],
                                           "task_title": args[args.index("--subject") + 1]})
                    receipt = {"delivery": "follow_up", "followUpOf": "ctx_restart", "dispatchId": "ctx_follow"}
                if request:
                    self.receipts[request] = receipt
                if self.note_lost:
                    self.note_lost = False
                    raise sweep.OrcaError("timed out")
                return receipt
            return {"delivery": "queued"}
        raise AssertionError(args)

    def add_replacement(self, title="#553 coder", *, worktree="repo::/wt", live=True, newer=True, spec="", remote=False,
                        screen=CLAUDE_WORKING, follow_of=None, task_listed=True):
        self.replacement = dict(title=title, worktree=worktree, newer=newer, spec=spec, remote=remote,
                                status="dispatched" if live else "completed", liveness="live" if live else "exited",
                                screen=screen, follow_of=follow_of, task_listed=task_listed)

    def checkpoint_failure(self, body="", *, subject="", report_path="/wt/.handoff-553.md"):
        self.status, self.state, self.liveness = "failed", "failed", "exited"
        self.failure = json.dumps({"provenance": "worker_report", "outcome": "failed",
                                   "reportPath": report_path, "subject": subject, "body": body})

    def follow_worker(self, dispatch):
        """Orca's worker record for a follow-up, omitted while it has none."""
        return {"worker": {"dispatchId": dispatch, "state": "ready", "worktreeId": "repo::/wt",
                           "startOptions": {"launch": {"effective": {"agent": self.agent, "model": None, "effort": None}}},
                           "effects": [{"kind": "terminal", "role": "agent", "action": "created", "id": self.follow_terminal}]}
                } if self.follow_terminal else {}

    def git(self, *args):
        if args[:4] == ("gh", "api", "-X", "POST"):
            self.comments.append(args[-1].removeprefix("body="))
            return ""
        if args[:2] == ("gh", "api"):
            return "1" if any(note.splitlines()[-1] in args[-1] for note in self.comments) else ""
        if args[-3:] == ("remote", "get-url", "origin"):
            return "https://github.com/julianthant/hr-relay.git\n"
        ref = "refs/heads/" + self.branch if self.branch else "HEAD"
        assert args == ("git", "-C", str(self.tmp), "rev-parse", "--verify", ref), args
        return self.head + "\n"

    def tick(self, minutes=0):
        self.now += minutes * 60
        self.events.clear()
        def seat(cfg, agent, model, effort, *_, **options):
            names = self.seats if self.seat_routes is None else self.seat_routes.get((agent, model, effort), [])
            return (next(({"id": s, "label": s} for s in names if s in [r["id"] for r in cfg["account"]]), None), ["full"])
        cfg = self.cfg or {"account": [{"id": "jzaw"}, *({"id": s} for s in self.seats)]}
        def remote(host, *args):
            assert host == self.host != "local", args
            reply = self.orca(*args)
            if args[:2] == ("orchestration", "worker-show"):
                if self.paired_proxy:
                    reply["dispatch"]["assigneeHandle"] = None
                    reply.update(worker={"stage": "server_record", "worktreeId": None}, projection=None, terminal=None)
                    return reply
                reply["dispatch"]["runId"] = "remote-run"
            return reply

        def remote_output(host, path, args):
            if args[:3] == ("orca", "orchestration", "worker-show"):
                assert host == self.host and path == Path("/wt"), (host, path)
                reply = self.orca(*args[1:])
                reply["dispatch"]["runId"] = "remote-run"
                return json.dumps({"ok": True, "result": reply})
            return self.git(*args)

        def record(ticket, stage, agent, step=None):
            self.cards.append((stage, agent))
            ticket.update(agent=agent)
            if step:
                self.steps.append(step)
        out = io.StringIO()
        with patch.object(sweep, "supervisor", return_value=([], "run")), patch.object(sweep, "runtime", self.orca), \
                patch.object(sweep, "command", self.git), \
                patch.object(sweep, "tickets", side_effect=self.tickets_error,
                             return_value=self.other_tickets if self.closed else [self.ticket, *self.other_tickets]), \
                patch.object(sweep, "review_card", record), \
                patch.object(pick, "STATE", self.tmp), patch.object(pick, "due", side_effect=getattr(self, "due", None), return_value=[]), \
                patch.object(pick, "read_claim", side_effect=lambda git, issue, remote: self.claim if issue == 553 else None), \
                patch.object(pick, "live_handles", return_value=getattr(
                    self, "live_handles", {self.terminal, "term_restart", "term_follow"})), \
                patch.object(pick, "record_usage_handoff") as self.usage_handoff, \
                patch.object(pick.account_usage, "host_orca", side_effect=remote), \
                patch.object(pick.account_usage, "host_checkout", return_value="/wt"), \
                (patch.object(pick.account_usage, "remote_account", side_effect=lambda host, *args: remote(host, "account", *args))
                 if self.host != "local" else nullcontext()), \
                patch.object(pick.account_usage, "remote_output", side_effect=remote_output), \
                patch.object(pick, "pick", seat), patch.object(pick.account_usage, "load_config", return_value=cfg), \
                patch.object(sweep.time, "time", return_value=self.now), redirect_stdout(out):
            try:
                sweep.watch_tick(SimpleNamespace(holds=self.holds), self.db)
            finally:
                self.lines = out.getvalue().splitlines()
        assert len(self.lines) == 1 and self.lines[0].startswith("watch"), self.lines
        return [e[:2] for e in self.events]

    def sent(self):
        return [(e[e.index("--to") + 1], e[e.index("--subject") + 1]) for e in self.events
                if e[:2] == ("orchestration", "send") and e[e.index("--to") + 1] != "dispatch:ctx_restart"]


# The second worker restarts unless durable Dispatch lineage identifies a live successor.
for failure, successor in (("transient", False), ("persistent", False), ("permanent", False), ("persistent", True)):
    with TemporaryDirectory() as tmp:
        f = Fleet(tmp, screen=CODEX_AT_LIMIT)
        f.add_replacement("#552 coder", worktree="repo::/other", spec="/goal Implement julianthant/hr-relay#552.",
                          follow_of=f.dispatch if successor else None)
        f.other_tickets.append(dict(f.ticket, number=552, item="other-card"))
        fleet_orca, attempts = f.orca, []
        code = "selector_not_found" if failure == "permanent" else "runtime_unavailable"

        def flaky_worker(*args):
            if args[:4] == ("orchestration", "worker-show", "--dispatch", "ctx_manual"):
                attempts.append(args)
                if failure != "transient" or len(attempts) == 1:
                    raise sweep.OrcaError(str({"code": code, "message": "worker inspection failed"}))
            if args[:4] == ("worktree", "show", "--worktree", "id:repo::/other"):
                return {"worktree": {"id": "repo::/other", "path": str(f.tmp), "branch": "task/test/other"}}
            return fleet_orca(*args)

        f.orca = flaky_worker
        with patch.object(sweep.time, "sleep") as wait:
            if failure != "transient":
                with check.assertRaisesRegex(sweep.OrcaError, f"{2 if successor else 1} watch error"):
                    f.tick()
            else:
                f.tick()
            assert wait.call_count == (0 if failure == "permanent" else 1)
        assert len(attempts) == (1 if failure == "permanent" else 2)
        assert f.dispatch == ("ctx_coder" if successor else "ctx_restart")
        events = json.loads(f.lines[0].split(None, 1)[1])
        errors = [event for event in events if "error" in event]
        if failure != "transient":
            assert len(errors) == (2 if successor else 1)
            assert errors[0]["dispatch"] == "ctx_manual"
            assert "worker-show" in errors[0]["error"] and code in errors[0]["error"]
            if successor:
                assert "live successor ctx_manual" in errors[1]["error"]
                assert all(call[:2] != ("orchestration", "worker-stop") for call in f.events)
        else:
            assert not errors


# The local roster remains usable when the combined inventory and a peer's read both fail.
with TemporaryDirectory() as tmp:
    f = Fleet(tmp, screen=CODEX_AT_LIMIT)
    f.cfg = {"account": [{"id": "jzaw"}, {"id": "x2"}, {"id": "peer-seat", "host": "peer"}]}
    fleet_orca, inventory_attempts = f.orca, []

    def flaky_inventory(*args):
        if args[:2] == ("orchestration", "worker-list"):
            if "--include-remote" in args:
                inventory_attempts.append("combined")
            elif "--on" in args and args[args.index("--on") + 1] == "peer":
                inventory_attempts.append("peer")
            else:
                return fleet_orca(*args)
            raise sweep.OrcaError("{'code': 'runtime_unavailable', 'message': 'Orca closed the connection before responding'}")
        return fleet_orca(*args)

    f.orca = flaky_inventory
    with patch.object(sweep.time, "sleep") as wait:
        with check.assertRaisesRegex(sweep.OrcaError, "1 watch error"):
            f.tick()
        assert wait.call_count == 2
    assert inventory_attempts == ["combined", "combined", "peer", "peer"]
    assert f.dispatch == "ctx_restart"
    errors = [event for event in json.loads(f.lines[0].split(None, 1)[1]) if "error" in event]
    assert len(errors) == 1 and errors[0]["host"] == "peer"
    assert "worker-list" in errors[0]["error"] and "runtime_unavailable" in errors[0]["error"]


for bad_claim in ("provisional", "wrong final line", "wrong SHA"):
    with TemporaryDirectory() as tmp:
        f = Fleet(tmp, screen=CODEX_AT_LIMIT)
        if bad_claim == "provisional":
            f.claim["admitted"] = False
        elif bad_claim == "wrong final line":
            f.spec += "\nUnrelated instructions"
        else:
            f.claim["sha"] = "b" * 40
        with check.assertRaises(sweep.OrcaError):
            f.tick()
        check.assertIn("claim", f.lines[0].lower())
        check.assertNotIn(("orchestration", "worker-stop"), [event[:2] for event in f.events])
        check.assertNotIn(("orchestration", "worker-start"), [event[:2] for event in f.events])



# Watch retries an owed WSL selection without waiting for a new WSL start.
with TemporaryDirectory() as tmp:
    f = Fleet(tmp, screen=CLAUDE_WORKING)
    remote_lock = f.tmp / "seat-Juzzark-WSL.lock"
    remote_lock.write_text(json.dumps(["codex", "prior"]))
    with patch.object(pick.account_usage, "remote_account", side_effect=[{}, {"codex": {"activeAccountId": "prior"}}]) as remote:
        assert ("orchestration", "worker-start") not in f.tick()
        assert not remote_lock.read_text()
        assert [call.args for call in remote.call_args_list] == [
            ("Juzzark-WSL", "select", "--agent", "codex", "--account", "prior"), ("Juzzark-WSL", "list")]
        f.tick(3)
        assert remote.call_count == 2


# #92: a Run record whose lastFailure the execution host does not report is deferred, never acted on.
for home_failure, host_failure in (("stopped", None), ("stopped", '{"outcome": "failed"}'), (None, "stopped"), ("stopped", "stopped")):
    w = {"dispatchId": "ctx", "runId": "run", "taskId": "task", "host": "wsl"}
    home = {"dispatch": {"id": "ctx", "runId": "run", "taskId": "task", "status": "failed", "lastFailure": home_failure}}
    execution = {"dispatch": {"id": "ctx", "runId": "remote-run", "taskId": "task", "status": "failed",
                              "lastFailure": host_failure}, "worker": {}, "projection": {"liveness": {"verdict": "exited"}}}
    with patch.object(sweep, "runtime", return_value=home), \
            patch.object(pick.account_usage, "host_orca", return_value=execution):
        if home_failure in (None, host_failure):
            assert sweep.watch_show(w)["dispatch"]["lastFailure"] == host_failure
        else:
            with check.assertRaisesRegex(sweep.OrcaError, "lastFailure"):
                sweep.watch_show(w)


def pending_restart(f, **fields):
    """A watch row whose worker-start reply was lost, as prepare() saves it."""
    f.db.execute("CREATE TABLE IF NOT EXISTS watch (run TEXT, terminal TEXT, state TEXT, PRIMARY KEY(run,terminal))")
    pending = dict(starting=True, dispatch="ctx_coder", task="task_coder", number=553, title="#553 coder",
                   worktree="repo::/wt", route=["codex", "gpt-6.2-astra", "medium", None], account="x2", label="x2",
                   note="resume", retry=True, role="coder", host="local", repo="hr-relay", why="usage limit", crash=False)
    f.db.execute("INSERT INTO watch VALUES ('run','term_coder',?)", (json.dumps({"pending": {**pending, **fields}}),))
    f.dispatch, f.terminal, f.screen = "ctx_restart", "term_restart", CLAUDE_WORKING


# #92: a fresh restart Task listed only after the pass's Task snapshot is adopted, never parked.
with TemporaryDirectory() as tmp:
    f = Fleet(tmp, screen=CLAUDE_WORKING)
    f.title, f.spec, f.started_retry = "#553 coder restart of ctx_coder", "restart brief", False
    pending_restart(f, task="task_old", retry=False, leased=True, fresh_title=f.title, fresh_spec=f.spec)
    fleet_orca, task_lists = f.orca, []

    def late_task(*args):
        if args[:2] == ("orchestration", "dispatch-show") and args[3] == "task_old":
            return {"dispatch": {"id": "ctx_coder", "status": "failed", "taskId": None, "assigneeHandle": None}}
        if args[:2] == ("orchestration", "worker-show") and args[3] == "ctx_coder":
            return {"dispatch": {"id": "ctx_coder", "runId": "run", "taskId": "task_old", "status": "failed",
                                 "assigneeHandle": "term_coder", "lastFailure": "stopped"}, "worker": {}}
        reply = fleet_orca(*args)
        if args[:2] == ("orchestration", "task-list"):
            task_lists.append(args)
            if len(task_lists) == 1:
                reply = {"tasks": [t for t in reply["tasks"] if t["id"] != "task_coder"]}
        return reply
    f.orca = late_task
    f.tick()
    rows = dict(f.db.execute("SELECT terminal,state FROM watch"))
    assert f.sent() == [] and "term_coder" not in rows and "term_restart" in rows, (f.sent(), rows, f.lines)

# #92: a Grok successor's final transcript read decides: a late turn adopts, a verified empty transcript escalates,
# and an unavailable or other Dispatch's transcript defers.
for final in ("turn", "empty", "timeout", "other dispatch"):
    with TemporaryDirectory() as tmp:
        f = Fleet(tmp, screen=CLAUDE_WORKING)
        pending_restart(f, route=["grok", "grok-4.7", "xhigh", None])
        fleet_orca, turn_reads = f.orca, []

        def late_turn(*args):
            if args[:2] == ("orchestration", "worker-read"):
                turn_reads.append(args)
                last = len(turn_reads) > 1
                if last and final == "timeout":
                    raise sweep.OrcaError("timed out")
                return {"dispatchId": "ctx_other" if last and final == "other dispatch" else "ctx_restart",
                        "provider": "grok", "source": "transcript", "sourceExact": True,
                        "transcript": {"messages": [{"role": "assistant", "blocks": [{"text": "on it"}]}]
                                       if last and final in ("turn", "other dispatch") else []}}
            return fleet_orca(*args)
        f.orca = late_turn
        try:
            f.tick()
        except sweep.OrcaError:
            assert final in ("timeout", "other dispatch") and "unavailable" in f.lines[0], (final, f.lines)
        rows = dict(f.db.execute("SELECT terminal,state FROM watch"))
        assert len(turn_reads) == 2, (final, turn_reads)
        if final == "turn":
            assert f.sent() == [] and "term_restart" in rows, (f.sent(), rows, f.lines)
        elif final == "empty":
            assert f.sent() == [("run:run", "#553: Grok restart unconfirmed")], f.sent()
        else:
            # Deferred: no escalation, and the pending row stays to be adopted on a later sweep.
            assert f.sent() == [] and json.loads(rows["term_coder"])["pending"]["starting"], (final, f.sent(), rows)

# #92: a stale Task matching the pending fresh restart cannot hide a newly listed one; two matches defer.
with TemporaryDirectory() as tmp:
    f = Fleet(tmp, screen=CLAUDE_WORKING)
    f.title, f.spec, f.started_retry = "#553 coder restart of ctx_coder", "restart brief", False
    pending_restart(f, task="task_old", retry=False, leased=True, fresh_title=f.title, fresh_spec=f.spec)
    fleet_orca, task_lists = f.orca, []
    stale = {"id": "task_stale", "run_id": "run", "task_title": f.title, "spec": f.spec}

    def stale_first(*args):
        if args[:2] == ("orchestration", "dispatch-show") and args[3] in ("task_old", "task_stale"):
            return {"dispatch": {"id": "ctx_coder", "status": "failed", "taskId": None, "assigneeHandle": None}
                    if args[3] == "task_old" else None}
        if args[:2] == ("orchestration", "worker-show") and args[3] == "ctx_coder":
            return {"dispatch": {"id": "ctx_coder", "runId": "run", "taskId": "task_old", "status": "failed",
                                 "assigneeHandle": "term_coder", "lastFailure": "stopped"}, "worker": {}}
        reply = fleet_orca(*args)
        if args[:2] == ("orchestration", "task-list"):
            task_lists.append(args)
            listed = [t for t in reply["tasks"] if t["id"] != "task_coder"] if len(task_lists) == 1 else reply["tasks"]
            reply = {"tasks": [stale, *listed]}
        return reply
    f.orca = stale_first
    with check.assertRaises(sweep.OrcaError):
        f.tick()
    rows = dict(f.db.execute("SELECT terminal,state FROM watch"))
    assert f.sent() == [] and "2 Tasks match" in f.lines[0] and "escalated" not in json.loads(rows["term_coder"]), (
        f.sent(), f.lines)

# #92 A: a settled attempt whose follow-up is live in another pane is history, never restarted.
with TemporaryDirectory() as tmp:
    f = Fleet(tmp, screen=CLAUDE_WORKING)
    f.status, f.state, f.liveness, f.failure = "failed", "failed", "exited", "agent process exited"
    f.ticket["stage"] = "Handed off"
    f.add_replacement("#553: resume", follow_of="ctx_coder")
    calls = f.tick()
    assert ("orchestration", "worker-start") not in calls and f.sent() == [], (calls, f.lines)
    assert "superseded by" in f.lines[0], f.lines
    assert ("orchestration", "worker-start") not in f.tick(1)

# #92 B: a worker whose brief names only its dot-agents claim is resolved in dot-agents, not hr-relay.
with TemporaryDirectory() as tmp:
    f = Fleet(tmp, screen=CLAUDE_WORKING)
    f.status, f.state, f.liveness, f.failure = "failed", "failed", "exited", "agent process exited"
    f.spec = pick.claim_line("dot-agents", 553, "a" * 40)
    # hr-relay#553 is closed; dot-agents#553 is open and in work.
    f.tickets_error = lambda rows=None: [] if rows is None else [dict(f.ticket)]
    with patch.object(sweep, "github_state", return_value=[]) as agent_issues:
        try:
            f.tick()
        except sweep.OrcaError:
            pass
    agent_issues.assert_called_with("agent-issues")
    assert "issue closed" not in f.lines[0], f.lines

# #92 C: a settled attempt whose pane a newer Dispatch owns is skipped without an error.
with TemporaryDirectory() as tmp:
    f = Fleet(tmp, screen=CLAUDE_WORKING)
    f.checkpoint_failure()
    f.ticket["stage"] = "Handed off"
    fleet_orca = f.orca

    def transferred(*args):
        reply = fleet_orca(*args)
        if args[:2] == ("orchestration", "worker-show") and args[3] == "ctx_coder":
            reply["projection"]["resource"] = {"ownerDispatchId": "ctx_newer", "releaseState": "released"}
        return reply
    f.orca = transferred
    for _ in range(2):
        calls = f.tick(1)
        assert ("orchestration", "worker-start") not in calls and f.sent() == [] and "error" not in f.lines[0], f.lines



# A failed account restore after a restart is retried from the host lock; the resume note does not wait for it.
with TemporaryDirectory() as tmp:
    f = Fleet(tmp, screen=CODEX_AT_LIMIT)
    f.select_error = sweep.OrcaError("account switch refused")
    with check.assertRaises(sweep.OrcaError):
        f.tick()
    assert f.active == "x2" and len(f.notes) == 1 and f.cards[-1][0] == "Coding"
    assert json.loads((f.tmp / "seat-local.lock").read_text()) == ["codex", "coord"]
    f.status, f.state, f.liveness = "completed", "succeeded", "exited"  # the replacement settles first
    with check.assertRaises(sweep.OrcaError):
        f.tick(1)
    f.select_error = None
    f.tick(1)
    assert f.active == "coord" and len(f.notes) == 1
    f.tick(1)
    assert not f.db.execute("SELECT * FROM watch").fetchall()


# Orca confirms a restart had no effects: the coordinator's account is restored, or kept owed, and the restart retried.
for restore_fails in (False, True):
    with TemporaryDirectory() as tmp:
        f = Fleet(tmp, screen=CODEX_AT_LIMIT)
        f.start_error = sweep.StartNotApplied("refused")
        f.select_error = sweep.OrcaError("account switch refused") if restore_fails else None
        with check.assertRaises(sweep.OrcaError):
            f.tick()
        row = json.loads(dict(f.db.execute("SELECT terminal,state FROM watch"))["term_coder"])
        assert not row["pending"].get("starting") and f.notes == []
        assert f.active == ("x2" if restore_fails else "coord") and "coordinator" not in row
        assert bool((f.tmp / "seat-local.lock").read_text()) == restore_fails
        f.start_error = f.select_error = None
        calls = f.tick(1)
        assert ("orchestration", "worker-start") in calls and f.active == "coord" and len(f.notes) == 1

# A lost worker-stop reply restores the previous account and leaves the next tick to inspect the stopped worker.
with TemporaryDirectory() as tmp:
    f = Fleet(tmp, screen=CODEX_AT_LIMIT)
    f.stop_lost = True
    with patch.object(sweep.time, "sleep") as wait:
        with check.assertRaises(sweep.OrcaError):
            f.tick()
        wait.assert_not_called()
    assert sum(e[:2] == ("orchestration", "worker-stop") for e in f.events) == 1
    assert f.active == "coord" and not (f.tmp / "seat-local.lock").read_text()
    calls = f.tick(1)
    selects = [e[-1] for e in f.events if e[:2] == ACCOUNT_SELECT]
    assert selects == ["x2", "coord"] and f.active == "coord", selects
    assert ("orchestration", "worker-start") in calls and len(f.notes) == 1


class SweepCleanPassAcceptance(TestCase):
    def test_review_skips_missing_worktrees_for_settled_or_unclaimed_dispatches(self):
        ticket, _ = review_fixture()
        task = {"id": "task", "task_title": "#41 coder"}
        worker = {"dispatchId": "coder", "runId": "run", "taskId": "task", "dispatchStatus": "dispatched",
                  "projection": {"workspace": {"id": "missing"}}}
        show = {"dispatch": {"id": "coder", "status": "completed"}}
        missing = sweep.OrcaError('orca worktree failed: {"error":{"code":"selector_not_found"}}')
        with patch.object(sweep, "watch_host_call", side_effect=missing) as lookup, \
                patch.object(sweep, "watch_show", return_value=show), \
                patch.object(pick, "read_claims", return_value={41: sha}) as claims:
            self.assertIsNone(sweep.find_review_coder("run", ticket, [task], [worker]))
            claims.assert_not_called()
            show["dispatch"]["status"] = "dispatched"
            with self.assertRaisesRegex(sweep.OrcaError, "selector_not_found"):
                sweep.find_review_coder("run", ticket, [task], [worker])
            claims.return_value = {}
            self.assertIsNone(sweep.find_review_coder("run", ticket, [task], [worker]))
            claims.side_effect = sweep.OrcaError("claim lookup unavailable")
            with self.assertRaisesRegex(sweep.OrcaError, "claim lookup unavailable"):
                sweep.find_review_coder("run", ticket, [task], [worker])
            lookup.side_effect = sweep.OrcaError("worktree lookup unavailable")
            with self.assertRaisesRegex(sweep.OrcaError, "worktree lookup unavailable"):
                sweep.find_review_coder("run", ticket, [task], [worker])

    def test_review_checks_missing_followup_worktree_against_its_own_issue(self):
        ticket, _ = review_fixture()
        tasks = [{"id": "task", "task_title": "New messages"},
                 {"id": "parent", "task_title": "Earlier follow-up", "spec": "Issue julianthant/hr-relay#1085."}]
        worker = {"dispatchId": "coder", "runId": "run", "taskId": "task", "dispatchStatus": "dispatched",
                  "projection": {"workspace": {"id": "missing"}}}
        show = {"dispatch": {"id": "coder", "status": "dispatched", "followUpOf": "prior"}}
        prior = {"dispatch": {"id": "prior", "status": "completed", "runId": "run", "taskId": "parent"}}
        missing = sweep.OrcaError('orca worktree failed: {"error":{"code":"selector_not_found"}}')
        with patch.object(sweep, "watch_host_call", side_effect=missing), \
                patch.object(sweep, "watch_show", return_value=show), \
                patch.object(sweep, "inspect_worker", return_value=prior), \
                patch.object(pick, "read_claims", return_value={41: sha}) as claims:
            self.assertIsNone(sweep.find_review_coder("run", ticket, tasks, [worker]))
            claims.return_value = {1085: sha}
            with self.assertRaisesRegex(sweep.OrcaError, "for claimed issue julianthant/hr-relay#1085"):
                sweep.find_review_coder("run", ticket, tasks, [worker])

    def test_close_cleans_contained_branch_and_resumes_after_removal(self):
        with TemporaryDirectory() as tmp:
            close_fixture(tmp, merged=False, contained=True, claim_failure="retry", ticks=2)

    def test_close_leaves_dirty_contained_branch_and_worker_untouched(self):
        with TemporaryDirectory() as tmp:
            close_fixture(tmp, merged=False, contained=True, dirty=True)

    def test_close_removes_settled_worktrees_with_retained_agent_panes(self):
        for host in ("local", "Juzzark-WSL"):
            with self.subTest(host=host), TemporaryDirectory() as tmp:
                close_fixture(tmp, host=host, settled=True, liveness="live", reclaimable=True)

    def test_close_removes_published_worktrees_without_deleting_their_branches(self):
        for scenario in (dict(standalone=True), dict(merged=False, published=True, claim_failure="retry", ticks=2)):
            with self.subTest(scenario=scenario), TemporaryDirectory() as tmp:
                close_fixture(tmp, settled=True, **scenario)


class WatchAcceptance(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.fleet = Fleet(temp.name, screen=CLAUDE_WORKING)
        self.start = ("orchestration", "worker-start")

    def test_watch_skips_settled_closed_issue_before_worktree_lookup(self):
        f = self.fleet
        f.spec, f.closed, f.status = "Role: load the worker skill.", True, "failed"
        with patch.object(sweep, "github_state", return_value=[]):
            self.assertNotIn(("worktree", "show"), f.tick())
        self.assertEqual(json.loads(f.lines[0].split(None, 1)[1]), "no action")

    def test_watch_skips_settled_dispatch_when_task_has_a_newer_attempt(self):
        f = self.fleet
        f.checkpoint_failure()
        f.ticket["stage"] = "Handed off"
        f.task_status = "completed"
        runtime = f.orca

        def current_attempt(*args):
            if args[:2] == ("orchestration", "dispatch-show"):
                return {"dispatch": {"id": "ctx_newer", "status": "completed"}}
            return runtime(*args)

        with patch.object(f, "orca", current_attempt):
            self.assertNotIn(self.start, f.tick())
        self.assertFalse(f.sent())
        self.assertEqual(json.loads(f.lines[0].split(None, 1)[1]), [
            {"issue": 553, "dispatch": "ctx_coder", "superseded by": "ctx_newer"},
        ])

    def test_watch_checks_claim_before_skipping_missing_worktree(self):
        f = self.fleet
        f.screen = CODEX_AT_LIMIT
        runtime = f.orca

        def missing_tree(*args):
            if args[:2] == ("worktree", "show"):
                raise sweep.OrcaError('orca worktree failed: {"error":{"code":"selector_not_found"}}')
            return runtime(*args)

        with patch.object(f, "orca", missing_tree), patch.object(pick, "read_claims", return_value={}) as claims:
            self.assertNotIn(self.start, f.tick())
            self.assertNotIn(("terminal", "read"), [event[:2] for event in f.events])
            self.assertEqual(json.loads(f.lines[0].split(None, 1)[1]), "no action")
            claims.return_value = {553: "a" * 40}
            with self.assertRaises(sweep.OrcaError):
                f.tick()
            self.assertIn("selector_not_found", f.lines[0])
            claims.side_effect = sweep.OrcaError("claim lookup unavailable")
            with self.assertRaises(sweep.OrcaError):
                f.tick()
            self.assertIn("claim lookup unavailable", f.lines[0])

    def test_watch_clears_pending_restart_for_a_different_attempt(self):
        f = self.fleet
        pending_restart(f)
        f.started_retry = False
        self.assertNotIn(self.start, f.tick())
        self.assertIn("cleared pending restart", f.lines[0])
        self.assertNotIn(self.start, f.tick())
        self.assertNotIn("cleared pending restart", f.lines[0])
        self.assertFalse(f.sent())
        self.assertIsNone(f.db.execute("SELECT 1 FROM watch WHERE terminal='term_coder'").fetchone())

    def test_watch_clears_pending_restart_when_same_lineage_receipt_names_another_attempt(self):
        f = self.fleet
        pending_restart(f)
        runtime = f.orca

        def stale_receipt(*args):
            reply = runtime(*args)
            if args[:2] == ("orchestration", "worker-show") and args[3] == "ctx_restart":
                reply["worker"]["dispatchId"] = "ctx_stale"
            return reply

        with patch.object(f, "orca", stale_receipt):
            self.assertNotIn(self.start, f.tick())
            self.assertIn({"issue": 553, "cleared pending restart": "ctx_coder",
                           "current attempt": "ctx_restart", "receipt attempt": "ctx_stale"},
                          json.loads(f.lines[0].split(None, 1)[1]))
            self.assertNotIn(self.start, f.tick(1))
            self.assertNotIn("cleared pending restart", f.lines[0])
        self.assertFalse(f.sent())
        self.assertIsNone(f.db.execute("SELECT 1 FROM watch WHERE terminal='term_coder'").fetchone())

    def test_hold_uses_the_coder_brief_when_the_title_asks_for_a_review_fix(self):
        f = self.fleet
        f.title = "#553: apply review feedback"
        f.ticket["agent"] += " · reviewer codex/gpt-6.2-sol/medium @review-seat"
        f.holds.write_text("{}")
        f.cfg = {"account": [{"id": "jzaw", "label": "jzaw", "agent": "codex"},
                             {"id": "other", "label": "review-seat", "agent": "codex"}]}
        self.assertEqual(sweep.task_role({"task_title": f.title, "spec": f.spec}), "coder")
        self.assertIsNone(sweep.task_role({"task_title": f.title}))
        f.tick()
        self.assertEqual(json.loads(f.holds.read_text())[f.terminal]["account"], "jzaw")

    def test_wsl_handoff_restarts_from_execution_host_evidence(self):
        f = self.fleet
        f.host = "WSL"
        f.holds.write_text(json.dumps({"term_coder": {"account": "jzaw", "label": "jzaw", "host": f.host}}))
        f.paired_proxy = True
        f.due = lambda cfg, host, now: [("jzaw", "term_coder", "usage handoff point")] if host == f.host else []
        f.tick()
        self.assertEqual(f.sent(), [("dispatch:ctx_coder", "#553: hand off now")])
        f.checkpoint_failure()
        self.assertIn(self.start, f.tick(1))
        self.assertEqual(json.loads(f.holds.read_text())["term_restart"]["host"], f.host)

    def test_reboot_without_a_show_handle_restarts_once(self):
        f = self.fleet
        f.omit_show_handle = True
        f.liveness, f.live_handles = "unverifiable", set()
        self.assertIn(self.start, f.tick(31))
        self.assertNotIn(("terminal", "read"), [event[:2] for event in f.events])
        self.assertNotIn(self.start, f.tick())

    def test_current_pane_reappearing_on_the_same_dispatch_blocks_abandon(self):
        for host in ("local", "WSL"):
            with self.subTest(host=host), TemporaryDirectory() as tmp:
                f = Fleet(tmp, screen=CLAUDE_WORKING)
                f.host, f.omit_show_handle = host, True
                f.liveness, f.live_handles = "unverifiable", {"term_reacquired"}
                before = f.orca
                owner_reads = 0

                def pane_change(*args):
                    nonlocal owner_reads
                    response = before(*args)
                    if args[:2] == ("orchestration", "dispatch-show"):
                        owner_reads += 1
                        if owner_reads == (2 if host == "local" else 4):
                            f.terminal = "term_reacquired"
                    return response

                with patch.object(f, "orca", pane_change), self.assertRaises(sweep.OrcaError):
                    f.tick(31)
                self.assertEqual(f.terminal, "term_reacquired")
                listings = [event for event in f.events if event[:2] == ("orchestration", "worker-list")]
                self.assertEqual(len(listings), 2, f.lines)
                if host != "local":
                    self.assertEqual(listings[-1][4:6], ("--on", host))
                self.assertNotIn(("orchestration", "worker-abandon"), [event[:2] for event in f.events])
                self.assertNotIn(self.start, [event[:2] for event in f.events])

    def test_exited_dispatched_worker_is_abandoned_before_retry(self):
        f = self.fleet
        f.liveness, f.live_handles = "exited", set()
        try:
            f.tick(31)
        except sweep.OrcaError:
            pass
        calls = [event[:2] for event in f.events]
        self.assertIn(self.start, calls, f.lines)
        self.assertLess(calls.index(("orchestration", "worker-abandon")), calls.index(self.start))
        self.assertNotIn(("orchestration", "worker-stop"), calls)

    def test_quiet_live_worker_keeps_working_without_a_project_lease(self):
        f = self.fleet
        f.tick()
        f.screen = ["different output"]
        self.assertNotIn(self.start, f.tick(31))
        self.assertIn(("terminal", "read"), [call[:2] for call in f.events])
        self.assertFalse(f.sent())
        self.assertNotIn(self.start, f.tick(31))
        self.assertFalse(f.cards)

    def test_stopped_successor_at_same_head_is_parked_once(self):
        f = self.fleet
        f.liveness, f.live_handles = "exited", set()
        self.assertIn(self.start, f.tick(31))
        f.status, f.state, f.liveness, f.failure = "failed", "stopped", "exited", "terminal closed"
        self.assertNotIn(self.start, f.tick(31))
        self.assertEqual([stage for stage, _ in f.cards if stage == "Needs you"], ["Needs you"])
        f.tick()
        self.assertEqual(len(f.comments), 1)

    def test_stopped_unreported_worker_is_restarted_from_coding(self):
        f = self.fleet
        f.status, f.state, f.liveness, f.failure = "failed", "stopped", "exited", "terminal closed"
        self.assertIn(self.start, f.tick())
        self.assertIn("A new coding session is continuing after the previous session stopped.", f.steps)
        self.assertNotIn(("terminal", "read"), [event[:2] for event in f.events])

    def test_reported_usage_limit_without_checkpoint_restarts_on_another_account(self):
        f = self.fleet
        f.checkpoint_failure("Weekly usage limit reached.", report_path=None)
        self.assertIn(self.start, f.tick())
        self.assertTrue(f.started_retry)
        self.assertIn(".work/progress-553.md", f.notes[0])
        hold = json.loads(f.holds.read_text())["term_restart"]
        self.assertEqual((hold["agent"], hold["model"], hold["effort"], hold["account"]),
                         (f.agent, f.model, f.effort, "x2"))

    def test_reported_context_handoff_without_checkpoint_restarts_on_another_account(self):
        f = self.fleet
        f.checkpoint_failure("I reached the context limit and handed off.", report_path=None)
        self.assertIn(self.start, f.tick())
        self.assertTrue(f.started_retry)
        self.assertIn(".work/progress-553.md", f.notes[0])
        self.assertIn("reported a context handoff", f.notes[0])
        self.assertEqual(json.loads(f.holds.read_text())["term_restart"]["account"], "x2")
        self.assertFalse(f.usage_handoff.called)

    def test_reported_limit_without_an_alternative_account_needs_operator(self):
        f = self.fleet
        f.seats = ["jzaw"]
        f.checkpoint_failure("Weekly usage limit reached.", report_path=None)
        self.assertNotIn(self.start, f.tick())
        self.assertEqual(f.cards[-1][0], "Needs you")
        self.assertIn("No other account", f.steps[-1])

    def test_other_reported_failure_surfaces_first_line_once_even_after_handoff_requested(self):
        f = self.fleet
        f.tick()
        f.ticket["stage"] = "Handed off"
        f.checkpoint_failure("The checkout is unavailable.\nAdditional detail.", report_path=None)
        self.assertNotIn(self.start, f.tick())
        self.assertEqual(f.cards[-1][0], "Needs you")
        self.assertEqual(f.steps[-1], "The checkout is unavailable.")
        self.assertNotIn(self.start, f.tick())
        self.assertEqual(f.steps.count("The checkout is unavailable."), 1)

    def test_reported_success_drops_the_watch_without_card_changes(self):
        f = self.fleet
        f.tick()
        self.assertIsNotNone(f.db.execute("SELECT 1 FROM watch WHERE terminal='term_coder'").fetchone())
        f.status, f.state, f.liveness = "completed", "succeeded", "exited"
        f.failure = json.dumps({"provenance": "worker_report", "outcome": "succeeded", "body": "Work complete."})
        self.assertNotIn(self.start, f.tick())
        self.assertFalse(f.cards)
        self.assertIsNone(f.db.execute("SELECT 1 FROM watch WHERE terminal='term_coder'").fetchone())

    def test_reported_research_checkpoint_restarts_in_detached_worktree(self):
        f = self.fleet
        f.title = "#553 research"
        f.spec = "Research julianthant/hr-relay#553. Work read-only from this detached checkout."
        f.ticket.update(research=True, agent=f"research {f.model} {f.effort} @jzaw")
        f.worktree = f"repo::{sweep.research_root() / 'issue-553-proof'}"
        f.branch = ""
        f.checkpoint_failure("Stopped at the context limit.")
        self.assertIn(self.start, f.tick())
        self.assertTrue(f.started_retry)
        self.assertIn("/wt/.handoff-553.md", f.notes[0])
        self.assertEqual(f.cards[-1][0], "Coding")
        self.assertIn("A new research session", f.steps[-1])

    def test_inventory_handle_that_is_still_present_parks_without_restart(self):
        f = self.fleet
        f.omit_show_handle = True
        f.liveness = "unverifiable"
        self.assertNotIn(self.start, f.tick())
        self.assertFalse(f.sent())
        self.assertNotIn(self.start, f.tick(31))
        self.assertEqual(f.sent(), [("run:run", "#553: worker liveness unverifiable")])
        self.assertEqual(f.cards[-1][0], "Needs you")
        f.tick()
        self.assertFalse(f.sent())

    def test_retained_unverifiable_terminal_with_confirmed_usage_limit_restarts(self):
        f = self.fleet
        f.liveness, f.screen = "unverifiable", CODEX_AT_LIMIT
        calls = f.tick()
        self.assertLess(calls.index(("terminal", "read")), calls.index(("orchestration", "worker-stop")))
        self.assertLess(calls.index(("orchestration", "worker-stop")), calls.index(self.start))
        self.assertNotIn(("orchestration", "worker-abandon"), calls)
        self.assertEqual(f.dispatch, "ctx_restart")
        self.assertFalse(f.sent())

    def test_needs_you_parks_a_legacy_note_without_card_or_pending_start(self):
        f = self.fleet
        f.tick()
        f.ticket["stage"] = "Needs you"
        note = {"to": f.dispatch, "subject": "#553: resume", "body": "Read the latest handoff."}
        with f.db:
            f.db.execute("INSERT OR REPLACE INTO watch VALUES (?,?,?)",
                         ("run", f.terminal, json.dumps({"note": note})))
        self.assertNotIn(("orchestration", "send"), f.tick(31))
        self.assertEqual(f.steps[-1], "Waiting for the operator to resolve this ticket before work resumes.")
        raw, = f.db.execute("SELECT state FROM watch WHERE terminal=?", (f.terminal,)).fetchone()
        self.assertEqual(json.loads(raw)["note"], note)

    def test_unverifiable_screen_failure_is_visible_after_attention_was_recorded(self):
        f = self.fleet
        f.liveness = "unverifiable"
        f.tick()
        f.tick(31)
        self.assertEqual(f.sent(), [("run:run", "#553: worker liveness unverifiable")])
        f.ticket["stage"] = "Coding"
        orca = f.orca

        def screen_unavailable(*args):
            if args[:2] == ("terminal", "read"):
                raise sweep.OrcaError("screen read failed")
            return orca(*args)

        with patch.object(f, "orca", side_effect=screen_unavailable):
            self.assertNotIn(self.start, f.tick())
        self.assertFalse(f.sent())
        actions = json.loads(f.lines[0].split(None, 1)[1])
        self.assertIsInstance(actions, list)
        self.assertIn({"issue": 553, "dispatch": f.dispatch,
                       "screen unavailable": "local terminal read: screen read failed"}, actions)

    def test_needs_you_parks_preclaim_brief_without_reading_or_restarting_worker(self):
        f = self.fleet
        f.spec = f.spec.splitlines()[0]
        f.ticket["stage"] = "Needs you"
        f.screen = CODEX_AT_LIMIT
        calls = f.tick(31)
        self.assertNotIn(("orchestration", "worker-show"), calls)
        self.assertNotIn(self.start, calls)
        self.assertEqual(json.loads(f.lines[0].split(None, 1)[1]), [
            {"issue": 553, "dispatch": "ctx_coder", "parked": "Needs you"},
        ])

    def test_dispatch_without_claimable_role_logs_one_action_without_restarting(self):
        f = self.fleet
        f.title, f.spec = "Follow-up", "Issue julianthant/hr-relay#553."
        f.screen = CODEX_AT_LIMIT
        calls = f.tick(31)
        self.assertNotIn(self.start, calls)
        self.assertNotIn(("orchestration", "worker-stop"), calls)
        self.assertNotIn(("terminal", "read"), calls)
        self.assertFalse(f.usage_handoff.called)
        self.assertEqual(json.loads(f.lines[0].split(None, 1)[1]), [
            {"issue": 553, "dispatch": "ctx_coder", "parked": "cannot identify the Task worker role"},
        ])

    def test_recovered_pending_crash_uses_current_liveness(self):
        for verdict in ("live", "unverifiable"):
            with self.subTest(verdict=verdict), TemporaryDirectory() as tmp:
                f = Fleet(tmp, screen=CLAUDE_WORKING)
                f.liveness, f.seats = "exited", []
                self.assertNotIn(self.start, f.tick(31))
                self.assertIn("waiting for seat", f.lines[0])
                f.liveness, f.seats = verdict, ["x2"]
                self.assertNotIn(self.start, f.tick())
                self.assertFalse(f.sent())
                self.assertNotIn(self.start, f.tick(31))
                self.assertEqual(f.sent(), [("run:run", "#553: worker liveness unverifiable")]
                                 if verdict == "unverifiable" else [])

    def test_abandon_and_task_owner_must_both_confirm_the_fence(self):
        for stale_receipt in (False, True):
            with self.subTest(stale_receipt=stale_receipt), TemporaryDirectory() as tmp:
                f = Fleet(tmp, screen=CLAUDE_WORKING)
                f.liveness, f.live_handles = "unverifiable", set()
                prior = f.orca
                fenced = False

                def race(*args):
                    nonlocal fenced
                    reply = prior(*args)
                    if args[:2] == ("orchestration", "worker-abandon"):
                        fenced = True
                        if stale_receipt:
                            return dict(reply, stale=True, alreadySettled=True)
                    if fenced and args[:2] == ("orchestration", "dispatch-show"):
                        return {"dispatch": {"id": "ctx_new_owner", "status": "dispatched"}}
                    return reply

                with patch.object(f, "orca", race), self.assertRaises(sweep.OrcaError):
                    f.tick(31)
                self.assertTrue(fenced)
                self.assertNotIn(self.start, [event[:2] for event in f.events])
                self.assertFalse(f.cards)

    def test_brief_roles_identify_workers_without_role_words_in_the_task_title(self):
        for marker, role in (("worker", "coder"), ("reviewer", "reviewer")):
            for line in (f"Role: load the {marker} skill.", f"Role: ${marker}", f"/{marker}"):
                with self.subTest(line=line):
                    self.assertEqual(sweep.task_role({
                        "task_title": "#553: resume", "spec": f"Resume the task.\n{line}\nContinue from the handoff."
                    }), role)
        for line in ("Use /worker", "/reviewer-help", "Role: $worker later"):
            with self.subTest(line=line):
                self.assertIsNone(sweep.task_role({"task_title": "#553: resume", "spec": line}))

    def test_followup_appearing_during_seat_selection_defers_restart(self):
        f = self.fleet
        f.status, f.state, f.liveness, f.failure = "failed", "failed", "exited", "agent process exited"
        runtime = f.orca

        def race(*args):
            result = runtime(*args)
            if args[:2] == ("account", "list"):
                f.add_replacement("#553: resume", follow_of="ctx_coder", task_listed=False)
            return result

        with patch.object(f, "orca", race):
            try:
                f.tick(31)
            except sweep.OrcaError:
                pass
        self.assertNotIn(self.start, [event[:2] for event in f.events], f.lines)
        self.assertFalse(f.sent())

    def test_missing_repo_uses_worktree_and_conflicting_repo_defers(self):
        for spec in ("Role: load the worker skill.",
                     "/goal Implement julianthant/hr-relay#553.\n" + pick.claim_line("dot-agents", 553, "a" * 40)):
            with self.subTest(spec=spec), TemporaryDirectory() as tmp:
                f = Fleet(tmp, screen=CLAUDE_WORKING)
                f.spec = spec
                f.status, f.state, f.liveness, f.failure = "failed", "failed", "exited", "agent process exited"
                github = f.git
                f.git = lambda *args: ("https://github.com/julianthant/dot-agents.git\n"
                                      if args[-3:] == ("remote", "get-url", "origin") else github(*args))
                f.tickets_error = lambda rows=None: [f.ticket] if rows is None else [
                    dict(f.ticket, repo="dot-agents", stage="Needs you")]
                with patch.object(sweep, "github_state", return_value=[]) as agent_issues:
                    try:
                        f.tick(31)
                    except sweep.OrcaError:
                        pass
                self.assertNotIn(self.start, [event[:2] for event in f.events], f.lines)
                self.assertFalse(f.sent())
                if spec.startswith("Role:"):
                    agent_issues.assert_called_with("agent-issues")
                else:
                    agent_issues.assert_not_called()
                    self.assertIn("conflicting", f.lines[0].lower())

    def test_watch_defers_when_terminal_and_release_owners_disagree(self):
        f = self.fleet
        f.checkpoint_failure()
        f.ticket["stage"] = "Handed off"
        runtime = f.orca

        def disagreement(*args):
            reply = runtime(*args)
            if args[:2] == ("orchestration", "worker-show"):
                reply["terminalResource"] = {"ownerDispatchId": f.dispatch, "terminalHandle": f.terminal}
                reply["projection"]["resource"] = {"ownerDispatchId": "ctx_other", "releaseState": "released"}
            return reply

        with patch.object(f, "orca", disagreement), self.assertRaises(sweep.OrcaError):
            f.tick()
        self.assertNotIn(self.start, [event[:2] for event in f.events])
        self.assertIn("owner", f.lines[0])

    def test_fresh_title_refreshes_before_adopting_an_existing_candidate(self):
        f = self.fleet
        f.title, f.spec, f.started_retry = "#553 coder restart of ctx_coder", "restart brief", False
        pending_restart(f, task="task_old", retry=False, leased=True, fresh_title=f.title, fresh_spec=f.spec)
        runtime, listings = f.orca, []
        duplicate = {"id": "task_duplicate", "task_title": f.title, "spec": f.spec}

        def race(*args):
            reply = runtime(*args)
            if args[:2] == ("orchestration", "task-list"):
                listings.append(args)
                if len(listings) >= 2:
                    reply["tasks"].append(duplicate)
            return reply

        with patch.object(f, "orca", race), self.assertRaises(sweep.OrcaError):
            f.tick()
        self.assertIn("2 Tasks match", f.lines[0])
        self.assertFalse(f.sent())
        self.assertIsNotNone(f.db.execute("SELECT 1 FROM watch WHERE terminal='term_coder'").fetchone())

    def test_transcript_without_messages_is_unavailable(self):
        exact = {"dispatchId": "ctx_coder", "provider": "grok", "source": "transcript", "sourceExact": True}
        for transcript in (None, {}, {"messages": None}, {"messages": {}}, {"messages": []}):
            with self.subTest(transcript=transcript), patch.object(
                    sweep, "watch_host_call", return_value={**exact, "transcript": transcript}):
                expected = False if transcript == {"messages": []} else None
                self.assertIs(sweep.grok_turn_observed("ctx_coder"), expected)


# The Mac sees paired records and asks the worker on its execution host to hand off.
with TemporaryDirectory() as tmp:
    f = Fleet(tmp, screen=CLAUDE_WORKING)
    f.host = "Juzzark-WSL"
    f.holds.write_text(json.dumps({"term_coder": {"account": "jzaw", "label": "jzaw", "host": f.host}}))
    checked_hosts = []

    def due(cfg, host, now):
        checked_hosts.append(host)
        return [("jzaw", "term_coder", "usage handoff point")] if host == f.host else []

    f.due = due
    f.tick()
    assert set(checked_hosts) == {"local", f.host}
    assert f.sent() == [("dispatch:ctx_coder", "#553: hand off now")]
    f.checkpoint_failure()
    assert ("orchestration", "worker-start") in f.tick(1)
    assert f.usage_handoff.call_args.args[1] == f.host
    assert json.loads(f.holds.read_text())["term_restart"]["host"] == f.host
    assert f.cards[-1][0] == "Coding" and "newest handoff" in f.notes[0]

# Confirmed usage limits can rotate accounts repeatedly at the same branch HEAD.
with TemporaryDirectory() as tmp:
    f = Fleet(tmp, screen=CODEX_AT_LIMIT)
    start = ("orchestration", "worker-start")
    assert start in f.tick()
    assert json.loads(f.holds.read_text())["term_restart"]["account"] == "x2"

    f.next_start = ("ctx_restart2", "term_restart2")
    f.seats, f.screen = ["x2", "x3"], CODEX_AT_LIMIT
    assert start in f.tick(), f.lines
    assert json.loads(f.holds.read_text())["term_restart2"]["account"] == "x3"
    assert not f.db.execute("SELECT 1 FROM watch_restarts").fetchone()
    assert not f.comments and f.cards[-1][0] == "Coding"

# A checkpoint's incidental mention of limits does not bypass the same-HEAD guard.
for subject, detail in (("", "No usage limit was reached."),
                        ("Limit reached.", "The CI retry limit was reached.")):
    with TemporaryDirectory() as tmp:
        f = Fleet(tmp, screen=CLAUDE_WORKING)
        start = ("orchestration", "worker-start")
        f.checkpoint_failure(detail, subject=subject)
        assert start in f.tick()

        f.next_start = ("ctx_restart2", "term_restart2")
        f.checkpoint_failure(detail, subject=subject)
        assert start not in f.tick(), f.lines
        assert f.cards[-1][0] == "Needs you" and "restart limit" in f.lines[0]

# A reboot death is retried once per branch head, even across Dispatches.
for progressed in (False, True):
    with TemporaryDirectory() as tmp:
        f = Fleet(tmp, screen=CLAUDE_WORKING)
        f.liveness, f.live_handles = "unverifiable", set()
        assert ("orchestration", "worker-start") in f.tick()
        assert "newest handoff" in f.notes[0] and ".work/progress-553.md" in f.notes[0]
        f.next_start = ("ctx_restart2", "term_restart2")
        f.liveness, f.live_handles = "unverifiable", set()
        if progressed:
            f.head = "b" * 40
        start = ("orchestration", "worker-start")
        assert (start in f.tick()) == progressed
        assert len(f.comments) == (0 if progressed else 1)
        if not progressed:
            assert f.cards[-1][0] == "Needs you"
            assert "restart limit" in f.lines[0]
            f.tick(31)
            assert len(f.comments) == 1

# A handoff can settle successfully. Orca cannot retry its completed Task.
with TemporaryDirectory() as tmp:
    f = Fleet(tmp, screen=CLAUDE_WORKING)
    f.ticket["stage"] = "Handed off"
    f.status, f.state, f.liveness = "completed", "succeeded", "exited"
    assert ("orchestration", "worker-start") in f.tick()
    assert f.fresh_spec.startswith("/goal Implement julianthant/hr-relay#553")
    assert f.fresh_spec.endswith(f.claim_line)
    assert "newest handoff" in f.fresh_spec and ".work/progress-553.md" in f.fresh_spec
    assert f.cards[-1][0] == "Coding" and not f.notes

# A safe retry refusal gives the predecessor a fresh Task on the next pass.
with TemporaryDirectory() as tmp:
    f = Fleet(tmp, screen=CLAUDE_WORKING)
    f.status, f.state, f.liveness = "failed", "failed", "exited"
    f.start_error = sweep.StartNotApplied("Task is not startable with this retry")
    with check.assertRaises(sweep.OrcaError):
        f.tick(31)
    f.start_error = None
    assert ("orchestration", "worker-start") in f.tick()
    assert f.fresh_spec.endswith(f.claim_line) and ".work/progress-553.md" in f.fresh_spec

for status in ("dispatched", "failed"):
    with TemporaryDirectory() as tmp:
        f = Fleet(tmp, screen=CLAUDE_WORKING)
        f.status, f.liveness = status, "unverifiable"
        assert ("orchestration", "worker-start") not in f.tick()
        assert ("orchestration", "worker-start") not in f.tick(31)
        assert f.cards[-1][0] == "Needs you" and len(f.sent()) == 1 and f.sent()[0][0] == "run:run"
        f.tick(31)
        assert not f.sent()


# Only a limit dialog showing now counts: the same menu above newer healthy output is history.
CODEX_HEALTHY = ["• Kept the current model; running the tests.", "› Ask Codex to do anything",
                 "  gpt-6.2-astra medium · ~/work/repo"]
assert sweep.screen_limit([*CODEX_AT_LIMIT, *CODEX_HEALTHY], {"agent": "codex", "model": "gpt-6.2-astra"}) is None
assert sweep.screen_limit([*CODEX_AT_LIMIT[3:], ""], {"agent": "codex", "model": "gpt-6.2-astra"}) == "Approaching rate limits"
with TemporaryDirectory() as tmp:
    f = Fleet(tmp, screen=[*CODEX_AT_LIMIT, *CODEX_HEALTHY])
    calls = f.tick()
    assert ("orchestration", "worker-stop") not in calls and f.cards == [] and f.sent() == []

# A CI running worker waiting on a repair ticket keeps that blocker as its Step through a restart and a recovery.
BLOCKED = "Waiting on #1567: base CI is red"
with TemporaryDirectory() as tmp:
    f = Fleet(tmp, screen=CODEX_AT_LIMIT)
    f.ticket.update(stage="CI running", step=BLOCKED)
    assert ("orchestration", "worker-start") in f.tick()
    assert f.cards[-1][0] == "CI running" and f.steps[-1] == BLOCKED and f.ticket["step"] == BLOCKED, f.steps
with TemporaryDirectory() as tmp:
    f = Fleet(tmp, screen=CODEX_AT_LIMIT)
    f.ticket.update(stage="CI running", step=BLOCKED)
    f.seats = ["jzaw"]
    f.tick()
    assert f.cards == [("Handed off", f.ticket["agent"])]
    f.seats, f.screen = ["jzaw", "x2"], CODEX_HEALTHY
    f.tick(5)
    assert f.cards[-1][0] == "CI running" and f.steps[-1] == BLOCKED, f.steps

# A limit restart parked for a seat rechecks the live screen: a recovered worker is not stopped and gets its card back.
with TemporaryDirectory() as tmp:
    f = Fleet(tmp, screen=CODEX_AT_LIMIT)
    f.seats = ["jzaw"]
    f.tick()
    assert f.cards == [("Handed off", f.ticket["agent"])]
    f.seats, f.screen = ["jzaw", "x2"], CODEX_HEALTHY
    calls = f.tick(5)
    assert ("orchestration", "worker-stop") not in calls and ("orchestration", "worker-start") not in calls
    assert f.cards[-1][0] == "Coding" and "recovered" in f.lines[0]
    f.screen = CODEX_AT_LIMIT  # a later limit is handled afresh
    calls = f.tick(5)
    assert calls.index(("orchestration", "worker-stop")) < calls.index(("orchestration", "worker-start"))


# A Project lookup failure after the coordinator check still logs one structured watch line, then fails the sweep.
with TemporaryDirectory() as tmp:
    f = Fleet(tmp)
    f.tickets_error = sweep.OrcaError("gh: project unavailable")
    try:
        f.tick()
        raise AssertionError("watch should fail")
    except sweep.OrcaError:
        pass
    assert json.loads(f.lines[0].split(None, 1)[1]) == [{"tick": "gh: project unavailable"}]

with TemporaryDirectory() as tmp:
    root = Path(tmp)
    args = SimpleNamespace(anchor="term_anchor", run="run_live", repo_paths=[root / "hr-relay", root / "dot-agents"])
    with sqlite3.connect(root / "starts.sqlite") as db:
        db.execute("CREATE TABLE watch (run TEXT, terminal TEXT, state TEXT, PRIMARY KEY(run,terminal))")
        db.execute("""INSERT INTO watch VALUES ('run_live', 'term', '{"dispatch": "ctx_existing"}')""")

    calls = []

    def phase(name):
        def run(options, db=None):
            assert (options.anchor, options.run) == ("term_anchor", "run_live")
            if db is not None:
                assert json.loads(db.execute("SELECT state FROM watch WHERE run='run_live'").fetchone()[0]) == {
                    "dispatch": "ctx_existing"}
            assert list(sweep.pass_workers(options.run, options.workers)) == [{"dispatchId": "ctx_existing"}]
            calls.append((name, options.repo_path))
            if name == "review":
                raise sweep.OrcaError("private CLI error")
        return run

    with patch.dict(os.environ, {}, clear=True), patch.object(sweep, "SNAPSHOT", root / "issues.json"), \
            patch.object(sweep, "fleet_workers", return_value=iter([{"dispatchId": "ctx_existing"}])) as roster, \
            patch.object(sweep, "runtime", side_effect=lambda *a: (
                {"run": {"id": args.run, "coordinator_handle": args.anchor}} if a[1] == "run-show"
                else {"truncated": False, "terminals": [{"handle": args.anchor}]})), \
            patch.object(sweep, "watch_tick", phase("watch")), patch.object(sweep, "review_tick", phase("review")), \
            patch.object(sweep, "close_tick", phase("close")), patch.object(sweep, "fill_tick", phase("fill")), \
            patch.object(sweep, "full_run_tick", phase_full := Mock()), \
            patch.object(sweep, "signal_tick", phase_signal := Mock()), \
            redirect_stdout(io.StringIO()) as output:
        assert sweep.scheduled_sweep(args) == 1
        roster.assert_called_once_with(args.run, read=sweep.watch_runtime)
        phase_full.assert_called_once_with()
        phase_signal.assert_called_once()
        status = json.loads((root / "tick.json").read_text())
        assert status["lastRun"] and status["errors"] == [{"phase": "review", "error": "OrcaError"}], status
        assert "private CLI error" in output.getvalue()
        assert calls == [("watch", None), ("review", None), ("close", args.repo_paths[0]),
                         ("close", args.repo_paths[1]), ("fill", args.repo_paths[0]), ("fill", args.repo_paths[1])]
        assert [line.split(None, 2)[2] for line in output.getvalue().splitlines() if line.startswith("phase start")] == [
            '"adopt"', '"state"', '"watch"', '"review"', '"close"', '"close"', '"fill"', '"fill"', '"signal"', '"full-run"', '"retro"', '"audit"']
        calls.clear()
        other_run = {"run": {"id": "run_other", "coordinator_handle": args.anchor}}
        with patch.object(sweep, "runtime", return_value=other_run):
            assert sweep.scheduled_sweep(args) == 1
        assert calls == []
        assert json.loads((root / "tick.json").read_text())["errors"] == [{"phase": "adopt", "error": "OrcaError"}]

    import fcntl
    with (root / "fill.lock").open("a+") as lock, patch.object(sweep, "SNAPSHOT", root / "issues.json"), \
            patch.object(sweep, "supervisor") as bind, redirect_stdout(io.StringIO()):
        fcntl.flock(lock, fcntl.LOCK_EX)
        before = (root / "tick.json").read_text()
        assert sweep.scheduled_sweep(args) == 0
        bind.assert_not_called()
        assert (root / "tick.json").read_text() == before

    import install_sweep
    for repo in args.repo_paths:
        repo.mkdir()
    accounts = root / "accounts.toml"
    with patch.object(sweep, "SNAPSHOT", root / "issues.json"), patch.object(sweep, "ORCA", "orca"), \
            patch.object(install_sweep.account_usage, "ACCOUNTS", accounts), \
            patch.object(install_sweep.shutil, "which", side_effect=lambda tool: f"/cli/{tool}"):
        agent = install_sweep.launch_agent(args)
    assert agent["Label"] == "com.relay.dev-auto" and agent["StartInterval"] == 180 and agent["RunAtLoad"] is True
    assert agent["ProgramArguments"] == [sys.executable, str(sweep.HERE / "sweep.py"), "scheduled",
                                         "--anchor", args.anchor, "--run", args.run,
                                         "--repo-path", str(args.repo_paths[0].resolve()),
                                         "--repo-path", str(args.repo_paths[1].resolve())]
    assert agent["EnvironmentVariables"]["ORCA_CLI_COMMAND"] == "/cli/orca"
    assert agent["EnvironmentVariables"]["DEV_AUTO_ACCOUNTS"] == str(accounts)

# Sweep the actual runtime phases with an eligible start after close invalidates
# the issue sample. Only the poller can publish the next fresh sample.
with TemporaryDirectory() as tmp, ExitStack() as stack:
    root = Path(tmp).resolve()
    repo = root / "hr-relay"
    options = SimpleNamespace(anchor="term_anchor", run="run", repo_paths=[repo])
    candidate = rm_issue(51, "OPEN", "2026-11-23T09:00:00Z", "area / eligible",
                         cards=[rm_card("Todo", None, "Queued", "Tick")])
    candidate["body"] = ("Branch: `task/area/eligible` from development\n"
                         "Coder: codex / gpt-6.2-sol / medium\nOwned paths: `src/area`")
    heads = {"hr-relay": {"development": sha}}
    network, shared = [], []
    snapshot_path = root / "issues.json"
    closed_branch = "refs/heads/task/area/closed"
    closed_issue = rm_issue(50, "CLOSED", "2026-11-23T09:00:00Z", "area / closed")
    sample = {"open": [candidate], "closed": [closed_issue], "fetched": 100}
    snapshot_path.write_text(json.dumps(sample))

    def issue_response(url, *, timeout):
        check.assertTrue(url.endswith("/issues"), url)
        snap = json.loads(snapshot_path.read_text())
        return io.StringIO(json.dumps(sweep.github_poller.Sample(snap, snap["fetched"] or None).answer(100)))

    def consume(source, **query):
        shared.append(source)
        if source == "issues":
            return REAL_ROADMAP_READ(source, **query)
        return {"heads": heads, "full-run-admission": {
            "head": sha, "reason": "a full run is already queued or running",
        }}[source]

    real_close = sweep.close_tick

    def close_then_invalidate(*args):
        real_close(*args)
        sweep.stale_snapshot()

    def run(argv, **kw):
        if argv[0] == "gh" or "ls-remote" in argv:
            network.append(argv)
        if argv == ("gh", "api", "graphql", "-f", "query=" + sweep.ISSUES_QUERY % "", "-f", "states=OPEN"):
            result = issue_page([candidate])
        else:
            result = {
                ("remote", "get-url", "origin"): "https://github.com/julianthant/hr-relay.git",
                ("for-each-ref", "--format=%(refname:short)", "refs/heads", "refs/remotes/origin"): "",
                ("fetch", "--no-tags", "origin", "refs/heads/development:refs/remotes/origin/development"): "",
                ("ls-remote", "--heads", "origin", "refs/heads/development", "refs/heads/task/area/eligible"):
                    f"{sha} refs/heads/development",
                ("rev-parse", "--verify", "origin/development"): sha,
            }[argv[3:]]
        return subprocess.CompletedProcess(argv, 0, result, "")

    def orca(*args):
        return {("orchestration", "inbox"): {"messages": []}, ("orchestration", "task-list"): {"tasks": []},
                ("worktree", "list"): {"worktrees": [{"id": "closed-tree", "branch": closed_branch}], "truncated": False},
                ("orchestration", "run-show"): {"run": {"id": options.run, "coordinator_handle": options.anchor}},
                ("terminal", "list"): {"terminals": [{"handle": options.anchor}, {"handle": "closed-pane",
                    "worktreeId": "closed-tree", "agentIdentity": "codex", "branch": closed_branch}], "truncated": False}}[args[:2]]

    for target, name, value in ((sweep, "SNAPSHOT", snapshot_path), (sweep, "FULL_RUN_STAMP", root / "full-run.json"),
                              (sweep, "runtime", orca), (sweep, "fleet_workers", Mock(return_value=[])),
                              (sweep, "supervisor", Mock(return_value=(["--from", options.anchor], options.run))),
                              (sweep.github_poller, "read", consume), (sweep.github_poller, "urlopen", issue_response),
                              (sweep, "close_tick", close_then_invalidate), (sweep.subprocess, "run", run),
                              (pick, "HOLDS", root / "holds.json"),
                              (pick, "due", Mock(return_value=[])), (pick, "pick", Mock(return_value=(account, []))),
                              (pick.account_usage, "load_config", Mock(return_value={"local_target_tickets": 1}))):
        stack.enter_context(patch.object(target, name, value))
    launch = stack.enter_context(patch.object(sweep, "launch"))
    wait = stack.enter_context(patch.object(sweep.time, "sleep", side_effect=lambda _: snapshot_path.write_text(json.dumps(sample))))
    output = stack.enter_context(redirect_stdout(io.StringIO()))
    check.assertEqual(sweep.scheduled_sweep(options), 0, output.getvalue())
    wait.assert_called_once()
    launch.assert_called_once()
    check.assertIn('"host": "local", "active": 0, "target": 1', output.getvalue())
    check.assertNotIn("ticket target reached", output.getvalue())
    check.assertEqual(shared, ["issues", "issues", "issues", "issues", "heads", "full-run-admission"])
    check.assertEqual(network, [
        ("gh", "api", "graphql", "-f", "query=" + sweep.ISSUES_QUERY % "", "-f", "states=OPEN"),
        ("git", "-C", str(repo), "ls-remote", "--heads", "origin", "refs/heads/development",
         "refs/heads/task/area/eligible"),
    ])

print("ok")


# A dry run spends the remaining local ticket first and spills the next one to
# the remote host. At the remote target another ticket must remain queued.
with TemporaryDirectory() as tmp, ExitStack() as stack:
    root = Path(tmp)
    args = SimpleNamespace(repo_path=root, dry_run=True, issue=None, holds=root / "holds.json")
    work = [dict(base, base="origin/main", number=n, branch=f"task/test/{n}", paths=[str(n)]) for n in range(1, 4)]
    stack.enter_context(patch.object(sweep, "tickets", return_value=work))
    stack.enter_context(patch.object(sweep, "command", side_effect=["git@github.com:julianthant/hr-relay.git", ""]))
    stack.enter_context(patch.object(pick.account_usage, "load_config", return_value={
        "local_target_tickets": 1, "hosts": {"Juzzark-WSL": {"target_tickets": 1}}}))
    stack.enter_context(patch.object(pick.account_usage, "host_checkout", return_value="/remote/relay"))
    stack.enter_context(patch.object(sweep, "inventory", return_value=set()))
    stack.enter_context(patch.object(pick, "pick", side_effect=lambda cfg, a, m, e, host, now, holds:
                                    (dict(account, host=host), [])))
    with redirect_stdout(io.StringIO()) as result:
        sweep.fill_tick(args)
    starts = [line for line in result.getvalue().splitlines() if "would start" in line]
    assert len(starts) == 2 and '"host": "local"' in starts[0] and '"host": "Juzzark-WSL"' in starts[1]

# Host targets alone never enter the timed seat-wait queue. Actual seat refusals still do.
for target, expected in ((0, "ticket target reached"), (1, "no seat")):
    with TemporaryDirectory() as tmp:
        args = SimpleNamespace(repo_path=Path(tmp), dry_run=False, issue=None, holds=Path(tmp) / "holds.json")
        pending = dict(base, number=57, base="origin/main", body="Tier: backend", stage="Queued")
        picker = Mock(return_value=(None, ["full"]))
        with (patch.object(sweep, "command", side_effect=["git@github.com:julianthant/hr-relay.git", ""]),
              patch.object(pick.account_usage, "load_config", return_value={"local_target_tickets": target}),
              patch.object(sweep, "inventory", return_value=set()), patch.object(sweep, "seat_wait") as wait,
              patch.object(pick, "pick", picker)):
            decision = sweep.fill_tick(args, issues=[pending], heads={"hr-relay": {"main": "sha"}}, emit=Mock())
        assert decision == {57: expected}
        if target:
            wait.assert_called_once()
            assert picker.call_count == 4
        else:
            wait.assert_not_called()
            picker.assert_not_called()

# The named seat can disappear after planning. The locked start picks the next seat and publishes the route it ran.
with TemporaryDirectory() as tmp, ExitStack() as stack:
    root = Path(tmp)
    opts = SimpleNamespace(anchor="term_fallback", run="run", repo_paths=[root])
    planned = dict(base, number=57, repo="dot-agents", base="origin/main", sha="sha", body="Tier: backend",
                   route=("codex", "gpt-6.2-sol", "high", None))
    settings, edits, starts, sends, send_attempts, start_attempts, specs = [], [], [], [], [], [], []
    run_state = {"owner": opts.anchor}
    fenced = {"ok": False, "error": {"code": "consumer_fenced", "message": "Nothing changed.",
                                     "data": {"effectsApplied": False}}}

    def prepare(_, route):
        run_state["owner"] = "term_fill"
        settings.append(route)

    def rpc(*args):
        if args[:2] == ("orchestration", "send"):
            sender = option(args, "--from")
            send_attempts.append((sender, option(args, "--retry-request")))
            if sender == "term_watch":
                run_state["owner"] = "term_replacement"
            if sender != run_state["owner"]:
                return fenced
            sends.append(sender)
            return {"ok": True, "result": {"delivery": "queued"}}
        if args[:2] == ("orchestration", "worker-start"):
            assert args[args.index("--agent") + 1:args.index("--full")] == (
                "claude", "--model", "claude-opus-5-5", "--effort", "medium")
            assert settings == [("claude", "claude-opus-5-5", "medium", None)]
            sender = option(args, "--from")
            start_attempts.append((sender, option(args, "--retry-request")))
            if sender == "term_fill":
                run_state["owner"] = "term_final"
            if sender != run_state["owner"]:
                return fenced
            starts.append(sender)
            return {"ok": True, "result": full_start("start", "term")}
        if args[:2] == ("orchestration", "task-create"):
            spec = option(args, "--spec")
            specs.append(spec)
            return {"ok": True, "result": {"task": {"id": "task", "spec": spec}}}
        result = {
            ("orchestration", "run-show"): {"run": {"id": "run", "coordinator_handle": run_state["owner"]}},
            ("terminal", "list"): {"terminals": [{"handle": run_state["owner"]}], "truncated": False},
            ("worktree", "create"): {"worktree": {"id": "wt", "path": str(root), "branch": planned["branch"]}},
            ("account", "list"): {"claude": {"activeAccountId": "seat"}},
            ("orchestration", "dispatch-show"): {"dispatch": {"id": "start"}},
            ("orchestration", "worker-show"): {
                "dispatch": {"id": "start", "taskId": "task", "runId": "run", "assigneeHandle": "term"},
                "worker": {"state": "ready", "worktreeId": "wt"}},
        }[args[:2]]
        return {"ok": True, "result": result}

    def watch_with_takeover(args, db):
        actor, _ = sweep.supervisor(args)
        run_state["owner"] = "term_watch"
        # Unkeyed, like watch's own sends: the scheduled runtime keys it once for both attempts.
        sweep.runtime("orchestration", "send", *actor, "--to", "dispatch:coder",
                     "--subject", "hand off now", "--body", "Please hand off.")

    def fill_with_takeover(args):
        sweep.launch(root, planned, "local", args, root / "holds.json", claim)

    def run_command(args, **kwargs):
        assert args[0] == sweep.ORCA
        response = rpc(*args[1:])
        return subprocess.CompletedProcess(args, 0 if response["ok"] else 1, json.dumps(response), "")

    command = sweep.command
    def cmd(*args):
        if args[0] == sweep.ORCA:
            return command(*args)
        if args[0] == "gh":
            edits.append(args)
            return ""
        if "--show-current" in args:
            return planned["branch"]
        return "sha" if "rev-parse" in args else ""
    slots = Mock(side_effect=[(None, ["capacity full"]), (account, [])])
    stack.enter_context(patch.dict(sweep.os.environ, {}, clear=True))
    stack.enter_context(patch.object(sweep, "SNAPSHOT", root / "issues.json"))
    stack.enter_context(patch.object(sweep.subprocess, "run", side_effect=run_command))
    stack.enter_context(patch.object(sweep, "command", cmd))
    stack.enter_context(patch.object(sweep, "worker_settings", side_effect=prepare))
    stack.enter_context(patch.object(sweep, "project_fields", return_value=("p", [("agent", None)], ("s", "waiting"))))
    stack.enter_context(patch.object(pick, "pick", slots))
    stack.enter_context(patch.object(pick, "STATE", root))
    stack.enter_context(patch.object(pick, "live_handles", return_value=set()))
    stack.enter_context(patch.object(pick.account_usage, "load_config", return_value={}))
    stack.enter_context(patch.object(sweep, "watch_tick", side_effect=watch_with_takeover))
    stack.enter_context(patch.object(sweep, "fill_tick", side_effect=fill_with_takeover))
    for phase in ("review_tick", "close_tick", "signal_tick", "full_run_tick", "retro_tick", "audit_tick"):
        stack.enter_context(patch.object(sweep, phase))
    output = stack.enter_context(redirect_stdout(io.StringIO()))
    CLAIMS.clear()
    claim = fake_claim(None, planned["repo"], planned["number"], starter="tick")
    status = sweep.scheduled_sweep(opts)
    actual = status, starts, sends, start_attempts, send_attempts
    assert actual == (0, ["term_final"], ["term_replacement"],
                      [(sender, claim["request"]) for sender in ("term_fill", "term_final")],
                      [(sender, send_attempts[0][1]) for sender in ("term_watch", "term_replacement")]), (actual, output.getvalue())
    assert send_attempts[0][1], send_attempts
    assert len(specs) == 1
    assert specs[0].startswith("/goal Implement julianthant/dot-agents#57")
    assert specs[0].splitlines()[1:3] == ["Role: $worker", "/worker"]
    assert specs[0].splitlines()[-1] == "Claim: julianthant/dot-agents refs/claims/57 claim-57"
    assert edits[0][-1] == "coder claude/claude-opus-5-5/medium @example"
    assert edits[-1][-1].removeprefix("body=").splitlines()[0] == (
        "Route: claude/claude-opus-5-5/medium (fallback from codex/gpt-6.2-sol/high: capacity full)")

# Fill recovers a remote worker before its Dispatch is visible to dispatch-show.
def remote_start(root, stack, has_receipt, repo="hr-relay"):
    host = "Juzzark-WSL"
    dot = repo == "dot-agents"
    checkout = Path("/remote") / repo
    work = dict(base, repo=repo, number=99, sha="abc", base="origin/main")
    wt = {"id": "wsl-tree", "branch": work["branch"], "head": "abc", "path": "/remote/worktree"}
    dispatch = {"id": "ctx", "taskId": "task", "runId": "run"}
    mirror = {"dispatch": dispatch, "worker": {"dispatchId": "ctx", "state": "ready", "stage": "server_record",
                                               "agentTerminalHandle": None, "worktreeId": None}, "terminal": None}
    server = {"environmentId": "env_wsl", "name": host, "asOf": "2026-11-23T18:00:00Z"}
    listed = False
    execution_worktree = "other-tree" if has_receipt and not dot else wt["id"]
    starts = []

    def home_rpc(*args):
        if args[:2] == ("orchestration", "worker-start"):
            starts.append(args)
            assert args[args.index("--on") + 1] == host
            assert args[args.index("--worktree") + 1] == "path:/remote/worktree"
            assert args[args.index("--retry-request") + 1] == CLAIMS[99]["request"]
            # Orca replays the start by its request; the replay carries the completed receipt.
            return full_start("ctx", "wsl-term") if has_receipt or len(starts) > 1 else {"dispatchId": "ctx"}
        if args[:2] == ("orchestration", "worker-list"):
            assert "--include-remote" in args and args[args.index("--run") + 1] == "run"
            if listed and "--cursor" not in args:
                return {"workers": [{"dispatchId": "other", "taskId": "other", "server": server}],
                        "page": {"hasMore": True, "nextCursor": "next"}}
            if listed:
                assert args[args.index("--cursor") + 1] == "next"
            return {"workers": [{"dispatchId": "ctx", "taskId": "task", "workerState": "ready", "server": server}]
                    if listed else [], "page": {"hasMore": False}}
        if args[:2] == ("orchestration", "worker-show"):
            assert args == ("orchestration", "worker-show", "--dispatch", "ctx", "--full")
            return mirror
        if args[:2] == ("orchestration", "task-create"):
            return {"task": {"id": "task", "spec": option(args, "--spec")}}
        return {"dispatch-show": {"dispatch": None}}[args[1]]

    def remote_rpc(target, *args):
        assert target == host
        if args[:2] == ("worktree", "create"):
            assert args[args.index("--repo") + 1] == "path:" + str(checkout)
            return {"worktree": wt}
        if args[:2] == ("worktree", "show"):
            assert args == ("worktree", "show", "--worktree", "id:wsl-tree")
            return {"worktree": wt}
        assert args[:2] == ("terminal", "read") and "wsl-term" in args
        return {"terminal": {"tail": ["ready"]}}

    def remote_command(target, path, argv):
        assert target == host
        if argv[0] == "git":
            assert path == checkout
            return {"fetch": "", "ls-remote": "abc refs/heads/main", "rev-parse": "abc",
                    "for-each-ref": "", "branch": work["branch"]}[argv[3]]
        assert str(path) == wt["path"]
        assert tuple(argv[1:]) == ("orchestration", "worker-show", "--dispatch", "ctx", "--full",
                                   "--environment", "local", "--json")
        return json.dumps({"ok": True, "result": {
            "dispatch": dict(dispatch, runId="wsl-run", assigneeHandle="wsl-term"),
            "worker": {"dispatchId": "ctx", "state": "ready", "stage": "input_accepted",
                       "agentTerminalHandle": "wsl-term", "worktreeId": execution_worktree},
            "terminal": {"handle": "wsl-term", "worktreeId": wt["id"]},
            "observation": {"agentWait": None, "exactWorker": True, "status": "live"},
        }})

    stack.enter_context(patch.object(sweep, "runtime", side_effect=home_rpc))
    stack.enter_context(patch.object(sweep, "supervisor", return_value=([], "run")))
    stack.enter_context(patch.object(sweep, "project_fields", return_value=("p", [], ("field", "waiting"))))
    stack.enter_context(patch.object(pick.account_usage, "remote_output", side_effect=remote_command))
    stack.enter_context(patch.object(pick.account_usage, "host_orca", side_effect=remote_rpc))
    active = ["before"]
    def remote_account(target, *args):
        if args[0] == "list":
            return {"codex": {"activeAccountId": active[0]}}
        active[0] = args[-1]
        return {}
    select = stack.enter_context(patch.object(pick.account_usage, "remote_account", side_effect=remote_account))
    stack.enter_context(patch.object(sweep, "remote_tree_settings"))

    def count_workers(path, tickets, name, emit, target, counts):
        assert name == repo
        assert path == (root if target == "local" else checkout)
        counts[target] = 1 if target == "local" else 0
        if target == host and starts:
            for t in tickets:
                t["tree"] = wt
        return set()

    stack.enter_context(patch.object(sweep, "inventory", side_effect=count_workers))
    stack.enter_context(patch.object(pick.account_usage, "load_config", return_value={
        "local_target_tickets": 1, "hosts": {host: {"target_tickets": 1}}} if dot else {}))
    registered = stack.enter_context(patch.object(pick.account_usage, "host_checkout", return_value=str(checkout)))
    stack.enter_context(patch.object(sweep, "command", side_effect=lambda *argv: {
        "remote": f"git@github.com:julianthant/{repo}.git", "for-each-ref": "",
        "ls-remote": "abc refs/heads/main"}.get(argv[3], "") if argv[0] == "git" else ""))
    args = SimpleNamespace(repo_path=root, issue=99, dry_run=False, holds=root / "holds.json")
    picker = stack.enter_context(patch.object(pick, "pick", return_value=(dict(account, host=host), [])))
    stack.enter_context(patch.object(pick, "STATE", root))
    CLAIMS.clear()
    if dot:
        stack.enter_context(patch.object(sweep, "tickets", return_value=[work]))
        sweep.fill_tick(args, issues=[work])
        registered.assert_called_once_with(host, repo)
        assert all(call.args[4] == host for call in picker.call_args_list)
    elif has_receipt:
        with check.assertRaisesRegex(sweep.OrcaError, "unverified worker"):
            sweep.launch(checkout, work, host, args, args.holds, fake_claim(None, "hr-relay", 99, starter="tick", run="run", host=host))
        execution_worktree = wt["id"]
    else:
        with check.assertRaisesRegex(sweep.OrcaError, "start receipt unavailable"):
            sweep.launch(checkout, work, host, args, args.holds, fake_claim(None, "hr-relay", 99, starter="tick", run="run", host=host))
    listed = True
    with redirect_stdout(io.StringIO()) as output:
        sweep.fill_tick(args, issues=[dict(work, agent=None)])
    assert "pending" not in output.getvalue(), output.getvalue()
    # A lost receipt is replayed by its claim's request on the same seat; a recorded one is not asked again.
    assert len(starts) == (1 if has_receipt else 2) and len({a[-1] for a in starts}) == 1
    assert [call.args for call in select.call_args_list if call.args[1] == "select"] == [
        (host, "select", "--agent", "codex", "--account", "seat"),
        (host, "select", "--agent", "codex", "--account", "before")] * len(starts)
    assert json.loads(args.holds.read_text())["wsl-term"]["host"] == host


for has_receipt, repo in ((True, "hr-relay"), (False, "hr-relay"), (True, "dot-agents")):
    with TemporaryDirectory() as tmp, ExitStack() as stack:
        remote_start(Path(tmp).resolve(), stack, has_receipt, repo)


# Launchd uses the current coordinator across a takeover and leaves Run mail unread.
with TemporaryDirectory() as tmp, ExitStack() as stack:
    root = Path(tmp)
    args = SimpleNamespace(anchor="term_fallback", run="run_live", repo_paths=[root])
    terminals = [args.anchor, "term_operator", "term_replacement"]
    run_state = {"owner": args.anchor}
    calls, actors = [], []

    (root / "anchor.json").write_text(json.dumps({"run": args.run, "anchor": args.anchor}))

    def coordinator_rpc(*argv):
        calls.append(argv)
        match argv:
            case ("orchestration", "run-show", "--id", "run_live", "--full"):
                return {"run": {"id": "run_live", "coordinator_handle": run_state["owner"]}}
            case ("terminal", "list", "--limit", "10000"):
                return {"terminals": [{"handle": handle} for handle in terminals], "truncated": False}
            case ("orchestration", "run-use", "--id", "run_live", "--from", "term_fallback"):
                run_state["owner"] = args.anchor
                return {"runId": args.run}
            case ("orchestration", "inbox", "--terminal", "run:run_live", "--limit", "10000", "--full"):
                return {"messages": []}
            case ("orchestration", "task-list", *_):
                return {"tasks": []}
        raise AssertionError(argv)

    def fill_with_coordinator(opts):
        actor, run = sweep.supervisor(opts)
        assert run == args.run
        actors.append(actor)

    for target, name, value in ((sweep, "SNAPSHOT", root / "issues.json"), (sweep, "runtime", coordinator_rpc),
                                (sweep, "tickets", Mock(return_value=[])), (sweep, "fill_tick", fill_with_coordinator)):
        stack.enter_context(patch.object(target, name, value))
    for phase in ("watch_tick", "close_tick", "signal_tick", "full_run_tick", "retro_tick", "audit_tick"):
        stack.enter_context(patch.object(sweep, phase))
    stack.enter_context(patch.dict(sweep.os.environ, {}, clear=True))
    output = stack.enter_context(redirect_stdout(io.StringIO()))
    for owner in ("term_operator", "term_replacement"):
        run_state["owner"] = owner
        assert sweep.scheduled_sweep(args) == 0, output.getvalue()
    assert actors == [["--from", handle, "--run", args.run] for handle in ("term_operator", "term_replacement")]
    assert not any(argv[1] == "inbox" for argv in calls)
    assert not {argv[1] for argv in calls} & {"check", "create", "run-use"}
    assert json.loads((root / "anchor.json").read_text())["anchor"] == args.anchor
    assert json.loads((root / "run.json").read_text()) == {"run": args.run}
    terminals.remove(run_state["owner"])
    assert sweep.scheduled_sweep(args) == 0, output.getvalue()
    assert actors[-1] == ["--from", args.anchor, "--run", args.run]
    assert [argv[1] for argv in calls].count("run-use") == 1
    assert not {argv[1] for argv in calls} & {"check", "create"}

# launchd can recover a closed anchor and uses the saved replacement on the next invocation.
def check_anchor(scenario):
    import fcntl

    with TemporaryDirectory() as tmp, ExitStack() as stack:
        root = Path(tmp).resolve()
        args = SimpleNamespace(anchor="term_old", run="run_live", repo_paths=[root])
        owner = "term_other" if scenario == "other-owner" else "term_old"
        terminals = {"term_other"} if scenario == "other-owner" else set()
        if scenario in ("live-unbound", "stale-owner"):
            terminals.add("term_old")
        if scenario == "live-unbound":
            owner = None
        if scenario == "stale-owner":
            owner = "term_gone"  # the Run still names the anchor's handle from before the Orca restart
            (root / "anchor.json").write_text(json.dumps({"run": args.run, "anchor": args.anchor}))
        new = "term_old" if scenario == "stale-owner" else "term_new"
        calls, watched = [], []
        fail_bind = scenario in ("bind-interrupted", "bind-receipt-lost")
        operator_waiting = False

        def operator_can_bind():
            with (root / "run-bind.lock").open("a+") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return False
                return True

        def take_over():
            nonlocal owner
            owner = "term_other"
            terminals.add(owner)

        def rpc(*args):
            nonlocal owner, fail_bind, operator_waiting
            verb = args[:2]
            calls.append(args)
            if verb == ("orchestration", "run-show"):
                return {"run": {"id": "run_live", "coordinator_handle": owner}}
            if verb == ("terminal", "list"):
                return {"terminals": [{"handle": h} for h in terminals], "truncated": False}
            if verb == ("terminal", "create"):
                assert args[2:4] == ("--worktree", f"path:{root}")
                terminals.add("term_new")
                if scenario == "owner-raced":
                    assert operator_can_bind(), "fallback held the bind lock during terminal preparation"
                    assert sweep.main(["bind-run", "--run", "run_live"]) == 0
                return {"terminal": {"handle": "term_new"}}
            if verb == ("orchestration", "run-use"):
                if args[2:] == ("--id", "run_live"):
                    assert not operator_can_bind(), "operator did not hold the lock through run-use"
                    take_over()
                    return {"runId": "run_live"}
                assert args[2:] == ("--id", "run_live", "--from", new)
                if scenario == "bind-operator":
                    # The operator arrives after the fallback's final read and before Orca writes.
                    operator_waiting = not operator_can_bind()
                    if not operator_waiting:
                        take_over()
                if scenario == "bind-refused-takeover":
                    take_over()
                    raise sweep.OrcaError("fallback bind refused")
                if fail_bind:
                    fail_bind = False
                    if scenario == "bind-receipt-lost":
                        owner = "term_new"
                    raise sweep.OrcaError("interrupted bind")
                owner = new
                return {"runId": "run_live"}
            raise AssertionError(args)

        stack.enter_context(patch.dict(sweep.os.environ, {}, clear=True))
        stack.enter_context(patch.object(sweep, "SNAPSHOT", root / "issues.json"))
        stack.enter_context(patch.object(sweep, "runtime", side_effect=rpc))
        stack.enter_context(patch.object(sweep, "watch_tick", side_effect=lambda opts, db: watched.append(opts.anchor)))
        for phase in ("review_tick", "close_tick", "fill_tick", "signal_tick", "full_run_tick"):
            stack.enter_context(patch.object(sweep, phase))
        output = stack.enter_context(redirect_stdout(io.StringIO()))
        if scenario == "bind-operator":
            assert sweep.scheduled_sweep(args) == 0, output.getvalue()
            if operator_waiting:
                assert sweep.main(["bind-run", "--run", args.run]) == 0
            assert owner == "term_other", "fallback overwrote the operator at the bind boundary"
            assert watched == ["term_new"]
            assert sweep.scheduled_sweep(args) == 0, output.getvalue()
            assert watched == ["term_new", "term_other"]
            assert sum(call[:2] == ("orchestration", "run-use") for call in calls) == 2
        elif scenario == "bind-refused-takeover":
            assert sweep.scheduled_sweep(args) == sweep.scheduled_sweep(args) == 0, output.getvalue()
            assert watched == ["term_other", "term_other"]
            assert sum(call[:2] == ("orchestration", "run-use") for call in calls) == 1
        elif scenario in ("other-owner", "owner-raced"):
            assert sweep.scheduled_sweep(args) == sweep.scheduled_sweep(args) == 0, output.getvalue()
            assert watched == ["term_other", "term_other"]
            assert [call for call in calls if call[:2] == ("orchestration", "run-use")] == (
                [("orchestration", "run-use", "--id", "run_live")] if scenario == "owner-raced" else [])
            assert sum(call[:2] == ("terminal", "create") for call in calls) == (scenario == "owner-raced")
        else:
            if scenario.startswith("bind-"):
                assert sweep.scheduled_sweep(args) == 1 and not watched
            assert sweep.scheduled_sweep(args) == sweep.scheduled_sweep(args) == 0
            assert watched == [new, new]
            assert sum(call[:2] == ("terminal", "create") for call in calls) == (new == "term_new")
            assert sum(call[:2] == ("orchestration", "run-use") for call in calls) == (
                2 if scenario == "bind-interrupted" else 1)


# stale-*: the Run still names a terminal missing from the live inventory.
for scenario in ("closed", "other-owner", "owner-raced", "bind-operator", "bind-refused-takeover",
                 "bind-interrupted", "bind-receipt-lost", "live-unbound", "stale-pane", "stale-owner"):
    check_anchor(scenario)

with TemporaryDirectory() as tmp:
    from urllib.error import HTTPError
    from urllib.request import urlopen
    import roadmap

    root = Path(tmp)
    state = root / "state"
    state.mkdir()
    with patch.object(sweep, "SNAPSHOT", state / "issues.json"), roadmap.make_server(root, "127.0.0.1", 0) as server:
        serving = threading.Thread(target=server.serve_forever, daemon=True)
        serving.start()
        url = f"http://127.0.0.1:{server.server_port}/run"
        try:
            with check.assertRaises(HTTPError) as unavailable:
                urlopen(url, timeout=5)
            with unavailable.exception as response:
                assert response.code == 503
            (state / "run.json").write_text('{"run": "run_published", "anchor": "term_private"}')
            with urlopen(url, timeout=5) as response:
                assert json.load(response) == {"run": "run_published"}
                assert response.headers["Cache-Control"] == "no-store"
        finally:
            server.shutdown()

# The tick dispatches the development full run at most every 20 minutes and never twice at once.
with TemporaryDirectory() as tmp:
    stamp = Path(tmp) / "full-run.json"
    sent = []

    def lines(now, reason=None):
        out = io.StringIO()

        def read(source, **query):
            sent.append((source, query))
            if source == "heads":
                return {"hr-relay": {"development": "a" * 40}}
            assert source == "full-run-admission", source
            return {"head": "a" * 40, "reason": reason}

        def write(*args):
            assert args == dispatch, args
            sent.append(args)

        with (patch.object(sweep, "FULL_RUN_STAMP", stamp), patch.object(sweep, "command", write),
              patch.object(sweep.github_poller, "read", side_effect=read), redirect_stdout(out)):
            sweep.full_run_tick(now)
        return out.getvalue()

    admission = ("full-run-admission", {})
    dispatch = ("gh", "workflow", "run", "full.yml", "-R", "julianthant/hr-relay", "--ref", "development")
    assert "dispatched" in lines(10_000)
    assert sent == [admission, ("heads", {}), dispatch]
    sent.clear()
    assert "within 20 minutes" in lines(10_000 + 1199) and sent == []
    assert "dispatched" in lines(10_000 + 1200)
    sent.clear()
    assert "already queued or running" in lines(20_000, "a full run is already queued or running")
    assert sent == [admission]


def check_full_run_admission(head, busy, expected, real_run_at="1970-01-01T07:00:00Z", rerun=False, moved_to=None):
    old_head = "a" * 40
    now = 30_000
    recent = {"id": 41, "run_attempt": 1, "head_sha": old_head, "event": "workflow_dispatch",
              "status": "completed", "conclusion": "failure", "created_at": real_run_at}
    no_op = dict(recent, id=42, conclusion="success", created_at="1970-01-01T08:00:00Z")
    started = {"name": "Start the full run", "conclusion": "success"}
    latest = dict(recent, run_attempt=2, conclusion="cancelled") if rerun else recent
    poller = sweep.github_poller.Poller(clock=lambda: now)
    poller.set("heads", {"hr-relay": {"development": head}})
    root = "repos/julianthant/hr-relay/actions"
    responses = {
        f"{root}/workflows/full.yml/runs?branch=development&per_page=100": {"workflow_runs": [no_op, latest]},
        f"{root}/runs?per_page=100&status=queued": {
            "workflow_runs": [{"head_branch": "task/other", "status": "queued"}] if busy else [],
        },
        f"{root}/runs?per_page=100&status=in_progress": {"workflow_runs": []},
        f"{root}/runs/41/attempts/1": recent,
    }
    for run in (no_op, latest, recent):
        ran = (run["id"], run["run_attempt"]) == (41, 1)
        responses[f"{root}/runs/{run['id']}/attempts/{run['run_attempt']}/jobs?per_page=100"] = {"jobs": [
            {"name": "decide", "steps": [started if ran else dict(started, conclusion="skipped")]},
            {"name": "full", "conclusion": "failure" if ran else "skipped"},
        ]}

    def read(source, **query):
        if source == "heads":
            return {"hr-relay": {"development": moved_to or head}}
        assert source == "full-run-admission", (source, query)
        return roadmap.full_run_admission(poller)["data"]

    def poll(endpoint, etag):
        return 200, None, json.dumps(responses[endpoint])

    with (TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as output,
          patch.object(sweep, "FULL_RUN_STAMP", Path(tmp) / "full-run.json"),
          patch.object(sweep, "command", return_value="") as command,
          patch.object(sweep.github_poller, "read", side_effect=read),
          patch.object(poller.rest, "poll", side_effect=poll)):
        for _ in range(10):
            if roadmap.full_run_admission(poller)["data"] is not None:
                break
            poller.poll_details()
        sweep.full_run_tick(now)
    check.assertEqual(command.call_count, int(expected == "dispatched"), output.getvalue())
    assert expected in output.getvalue(), output.getvalue()


class FullRunAdmission(TestCase):
    def assert_skips_without_dispatch(self, reason, **read_result):
        with (TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as output,
              patch.object(sweep.github_poller, "read", **read_result) as read,
              patch.object(sweep, "command") as command):
            stamp = Path(tmp) / "full-run.json"
            with patch.object(sweep, "FULL_RUN_STAMP", stamp):
                sweep.full_run_tick(30_000)
            self.assertFalse(stamp.exists())
        read.assert_called_once_with("full-run-admission")
        command.assert_not_called()
        self.assertIn(f'"skipped: {reason}"', output.getvalue())

    def test_pending_admission_leaves_the_stamp_and_workflow_untouched(self):
        self.assert_skips_without_dispatch("roadmap full-run-admission lookup pending", return_value=None)

    def test_unavailable_admission_leaves_the_stamp_and_workflow_untouched(self):
        self.assert_skips_without_dispatch("roadmap server unavailable",
                                           side_effect=sweep.github_poller.Unavailable("roadmap server unavailable"))

    def test_same_head_already_failed_its_full_run(self):
        check_full_run_admission("a" * 40, False, "already failed its full run")

    def test_cancelled_rerun_preserves_an_earlier_terminal_attempt(self):
        check_full_run_admission("a" * 40, False, "already failed its full run", rerun=True)

    def test_new_head_with_idle_ci_dispatches(self):
        check_full_run_admission("b" * 40, False, "dispatched")

    def test_head_that_moves_during_admission_is_rechecked_next_sweep(self):
        check_full_run_admission("b" * 40, False, "development moved during the admission check", moved_to="c" * 40)

    def test_new_head_with_busy_ci_and_recent_full_run_skips(self):
        check_full_run_admission("b" * 40, True, "started in the last 6 hours")

    def test_busy_ci_dispatches_after_six_hours_even_with_recent_noop(self):
        check_full_run_admission("b" * 40, True, "dispatched", real_run_at="1970-01-01T02:00:00Z")

# Run fill against a real detached checkout and an Orca receipt with a pasted, unrun Grok prompt.
with TemporaryDirectory() as tmp, ExitStack() as stack:
    root = Path(tmp).resolve()
    checkout = root / "checkout"
    git = ("git", "-C", str(checkout))
    checkout.mkdir()
    subprocess.check_output((*git, "init", "-b", "development"), stderr=subprocess.STDOUT)
    subprocess.check_output((*git, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                             "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-m", "base"))
    head = subprocess.check_output((*git, "rev-parse", "HEAD"), text=True).strip()
    subprocess.check_call((*git, "update-ref", "refs/remotes/origin/development", head))
    ticket = dict(research_ticket, status="Todo", item="test-card")
    grok = dict(id="grok-seat", label="Grok", agent="grok", host="local", enabled=True, home="", slots=1)
    mail, operations, edits, tasks, notices = [], [], [], set(), set()
    transcript = [{"role": "user", "blocks": [{"type": "text"}]}]

    def command(*argv):
        if "get-url" in argv:
            return "https://github.com/julianthant/hr-relay.git"
        if "ls-remote" in argv:
            return f"{head}\trefs/heads/development\n"
        if "fetch" in argv:
            return ""
        if argv[:3] == ("gh", "project", "item-edit"):
            edits.append(argv[-1])
            return ""
        assert argv[0] == "git", argv
        return subprocess.check_output(argv, text=True, stderr=subprocess.STDOUT)

    def orca(*argv):
        operations.append(argv[:2])
        match argv[:2]:
            case "worktree", "list":
                return {"worktrees": [], "truncated": False}
            case "terminal", "list":
                return {"terminals": [], "truncated": False}
            case "worktree", "show":
                path = argv[-1].removeprefix("path:")
                return {"worktree": {"id": "research-tree", "path": path, "branch": "", "isMainWorktree": False}}
            case "orchestration", "task-create":
                assert argv[argv.index("--task-title") + 1] == "#762 research"
                assert "Work read-only from this detached origin/development checkout" in argv[argv.index("--spec") + 1]
                assert "worker_done" in argv[argv.index("--spec") + 1]
                tasks.add(option(argv, "--retry-request"))
                return {"task": {"id": "research-task"}}
            case "orchestration", "worker-start":
                path = argv[argv.index("--worktree") + 1].removeprefix("path:")
                assert command("git", "-C", path, "branch", "--show-current") == ""
                assert command("git", "-C", path, "rev-parse", "HEAD").strip() == head
                assert argv[argv.index("--agent"):argv.index("--effort")+2] == (
                    "--agent", "grok", "--model", "grok-4.7", "--effort", "xhigh")
                assert "--on" not in argv and "--keep-open" not in argv
                return dict(full_start("research-dispatch", "research-pane"), turnStart="unsupported")
            case "orchestration", "dispatch-show":
                assert argv[argv.index("--task") + 1] == "research-task"
                return {"dispatch": {"id": "research-dispatch"}}
            case "orchestration", "worker-show":
                return {"dispatch": {"id": "research-dispatch", "taskId": "research-task", "runId": "run",
                                     "assigneeHandle": "research-pane", "status": "dispatched"},
                        "worker": {"worktreeId": "research-tree", "state": "ready"}}
            case "orchestration", "worker-read":
                return {"dispatchId": "research-dispatch", "provider": "grok", "source": "transcript",
                        "sourceExact": True, "transcript": {"messages": transcript}}
            case "orchestration", "send":
                assert argv[argv.index("--to") + 1] == "run:run"
                assert "no observed Grok turn" in option(argv, "--body")
                notices.add(option(argv, "--retry-request"))
                return {"messageId": "need-input"}
            case "orchestration", "inbox":
                return {"messages": mail}
            case "orchestration", "task-list":
                return {"tasks": [{"title": "#762 research", "id": "research-task"}]}
        raise AssertionError(argv)

    stack.enter_context(patch.object(sweep, "SNAPSHOT", root / "issues.json"))
    stack.enter_context(patch.object(sweep, "tickets", return_value=[ticket]))
    stack.enter_context(patch.object(sweep.github_poller, "read",
                                    return_value={"hr-relay": {"development": head}}))
    stack.enter_context(patch.object(sweep, "supervisor", return_value=([], "run")))
    stack.enter_context(patch.object(sweep, "project_fields", return_value=(
        "project", [("status", "progress"), ("stage", "coding"), ("agent", None)], ("stage", "needs-you"))))
    stack.enter_context(patch.object(sweep, "command", side_effect=command))
    stack.enter_context(patch.object(sweep, "runtime", side_effect=orca))
    stack.enter_context(patch.object(pick, "mac_host", side_effect=lambda host: host == "local"))
    stack.enter_context(patch.object(pick.account_usage, "load_config", return_value={"account": [grok]}))
    stack.enter_context(patch.object(pick.account_usage, "orca_usage", return_value={
        ("grok", None): (1, [(84, None, "weekly")])}))
    stack.enter_context(redirect_stdout(io.StringIO()))
    args = SimpleNamespace(repo_path=checkout, dry_run=False, holds=root / "holds.json", issue=None, coder=None)
    CLAIMS.clear()
    assert sweep.fill_tick(args) == {762: None}
    assert edits == ["needs-you"]
    ticket["stage"] = "Needs you"  # the snapshot holds the card write
    sweep.fill_tick(args)
    # The resumed claim replays the notice by its request: Orca keeps one message.
    assert edits == ["needs-you"] and operations.count(("orchestration", "send")) == 2 and len(notices) == 1
    transcript.append({"role": "assistant", "blocks": [{"type": "text"}]})
    sweep.fill_tick(args)
    assert edits == ["needs-you", "progress", "coding", "research grok-4.7 xhigh @Grok"]
    ticket.update(agent="research grok-4.7 xhigh @Grok", status="In Progress", stage="Coding")
    sweep.review_tick(args, db)
    sweep.fill_tick(args)
    assert operations.count(("orchestration", "worker-start")) == 1
    assert len(tasks) == 1
    assert len(list((root / "research").glob("issue-762-*"))) == 1
    assert json.loads(args.holds.read_text())["research-pane"]["account"] == "grok-seat"

class TicketRulesAcceptance(TestCase):
    def fill_with_shared_paths(self, tmp, *, rival_live=False, ceiling=True, inventory_delay=False):
        root = Path(tmp)
        args = SimpleNamespace(repo_path=root, dry_run=False, issue=None, holds=root / "holds.json")
        first, second = [dict(base, number=n, branch=f"task/a/lane{n}", base="origin/main", agent=None)
                         for n in (51, 52)]
        fetched = False
        operations = []
        CLAIMS.clear()
        self.addCleanup(CLAIMS.clear)

        def git(*argv):
            verb = argv[3]
            operations.append(verb)
            nonlocal fetched
            if verb == "remote":
                return "https://github.com/julianthant/hr-relay.git"
            if verb == "for-each-ref":
                return ""
            if verb == "fetch":
                fetched = True
                return ""
            if verb == "ls-remote":
                return "abc refs/heads/main"
            if verb == "rev-parse":
                return "abc"
            if verb == "ls-tree":
                if not fetched:
                    raise sweep.OrcaError("unknown origin/main")
                return sweep.CEILINGS
            if verb == "show":
                return json.dumps({"files": {"src/a/long.ts": 2338} if ceiling else {}})
            raise AssertionError(argv)

        def scan(path, items, repo, emit, host, counts):
            if rival_live or (51 in CLAIMS and not inventory_delay):
                items[0].update(live=True, busy=True)
            return set()

        with (patch.object(sweep, "command", side_effect=git),
              patch.object(sweep, "tickets", side_effect=lambda fresh=False: [dict(first), dict(second)]),
              patch.object(sweep, "inventory", side_effect=scan),
              patch.object(sweep, "supervisor", return_value=([], "own")),
              patch.object(pick, "pick", return_value=(account, [])),
              patch.object(sweep, "launch") as launch, redirect_stdout(io.StringIO())):
            decisions = sweep.fill_tick(args)
        return [call.args[1]["number"] for call in launch.call_args_list], decisions, operations

    def test_refresh_refuses_shared_over_ceiling_file_before_second_claim(self):
        for inventory_delay in (False, True):
            with self.subTest(inventory_delay=inventory_delay), TemporaryDirectory() as tmp:
                starts, decisions, _ = self.fill_with_shared_paths(tmp, inventory_delay=inventory_delay)
                self.assertEqual(starts, [51])
                self.assertEqual(decisions[52], "live #51 owns over-ceiling src/a/long.ts")
                self.assertEqual(set(CLAIMS), {51})

    def test_fetches_new_base_before_reading_size_guard(self):
        with TemporaryDirectory() as tmp:
            starts, _, operations = self.fill_with_shared_paths(tmp, rival_live=True, ceiling=False)
        self.assertEqual(starts, [52])
        self.assertLess(operations.index("fetch"), operations.index("ls-tree"))

    def test_audit_uses_and_removes_detached_development_worktree(self):
        # The deepening audit: one read-only session every three days while the cleanup Area is open, one file per
        # top-level src/ directory of hr-relay at origin/development; it opens no tickets.
        with TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            sh = lambda *a, cwd=root: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)
            for name in ("hr-relay", "dot-agents"):
                sh("init", "--quiet", "--bare", "-b", "development", f"julianthant/{name}.git")
                sh("clone", "--quiet", f"julianthant/{name}.git", name)
            for area in ("backend", "frontend"):
                (root / "hr-relay/src" / area).mkdir(parents=True)
                (root / "hr-relay/src" / area / "a.ts").write_text("x\n")
            (root / "hr-relay/README.md").write_text("x\n")
            sh("add", ".", cwd=root / "hr-relay")
            sh("-c", "user.name=t", "-c", "user.email=t@t", "commit", "--quiet", "-m", "src", cwd=root / "hr-relay")
            sh("push", "--quiet", "origin", "HEAD:development", cwd=root / "hr-relay")
            (root / "hr-relay/README.md").write_text("local branch\n")
            sh("checkout", "-b", "different", cwd=root / "hr-relay")
            sh("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-am", "local", cwd=root / "hr-relay")
            starts, open_areas = [], []
            worker_state = {"dispatch": {"id": "ctx_audit", "runId": "run_fleet", "status": "dispatched"},
                            "projection": {"liveness": {"verdict": "live"}}}
            stack.enter_context(patch.object(sweep, "inspect_worker", return_value=worker_state))
            stack.enter_context(patch.object(sweep, "AUDIT_STAMP", root / "state/deepening.json"))
            (root / "state").mkdir()
            stack.enter_context(patch.object(sweep, "tickets", side_effect=lambda: [{"area": a} for a in open_areas]))
            stack.enter_context(patch.object(sweep, "supervisor", return_value=(["--from", "term_anchor"], "run_fleet")))
            stack.enter_context(patch.object(sweep.fleet_seat.account_usage, "load_config", return_value={}))
            def start(cfg, role, issue, host, route, **kw):
                kw.get("before_start", lambda *_: None)(None, route, None)
                starts.append(dict(role=role, issue=issue, **kw))
                return dict(dispatch="ctx_audit", route=route)

            start_mock = stack.enter_context(patch.object(sweep.fleet_seat, "start", side_effect=start))
            output = stack.enter_context(redirect_stdout(io.StringIO()))
            (root / "no-origin").mkdir()
            sh("init", "--quiet", "no-origin")
            checkouts = [root / "no-origin", root / "dot-agents", root / "hr-relay"]
            open_areas[:] = ["Foundation"]
            sweep.audit_tick(None, checkouts, NOW := 1_800_000_000)
            check.assertEqual(starts, [])
            check.assertIn("no open issue in Simplify the core", output.getvalue())
            open_areas.append("Simplify the core")
            out = root / "state/deepening/2027-01-15"

            def fenced(*args, **kw):
                kw["before_start"](None, None, None)
                raise sweep.RunSenderFenced("coordinator changed")

            start_mock.side_effect = fenced
            with self.assertRaises(sweep.RunSenderFenced):
                sweep.audit_tick(None, checkouts, NOW)
            self.assertEqual(list(out.iterdir()), [])
            start_mock.side_effect = start
            sweep.audit_tick(None, checkouts, NOW)
            check.assertEqual([(s["role"], s["issue"]) for s in starts], [("research", None)])
            worker = starts[0]["worker_args"]
            spec = worker[worker.index("--spec") + 1]
            check.assertTrue(out.is_dir())
            check.assertIn(f"write {out}/<area>.md", spec)
            check.assertIn("Areas: backend, frontend.", spec)
            check.assertIn(f"read src/<area> and write {out}/<area>.md", spec)
            check.assertIn("open no issues or tickets", spec)
            path = Path(worker[worker.index("--worktree") + 1].removeprefix("path:"))
            check.assertNotEqual(path, root / "hr-relay")
            development_sha = sh("rev-parse", "origin/development", cwd=root / "hr-relay").stdout.decode().strip()
            check.assertEqual(sh("rev-parse", "HEAD", cwd=path).stdout.decode().strip(), development_sha)
            check.assertIn(development_sha, spec)
            check.assertEqual(sh("branch", "--show-current", cwd=path).stdout, b"")
            sweep.audit_tick(None, checkouts, NOW + 1)
            check.assertTrue(path.exists())
            worker_state["dispatch"]["status"] = "completed"
            worker_state["projection"]["liveness"]["verdict"] = "exited"
            sweep.audit_tick(None, checkouts, NOW + 3 * 24 * 3600 - 1)
            check.assertFalse(path.exists())
            check.assertEqual(len(starts), 1)
            sweep.audit_tick(None, checkouts, NOW + 3 * 24 * 3600)
            check.assertEqual(len(starts), 2)

suite = TestSuite(TestLoader().loadTestsFromTestCase(case)
                  for case in (SweepCleanPassAcceptance, WatchAcceptance, TicketRulesAcceptance, FullRunAdmission))
if not TextTestRunner(verbosity=2).run(suite).wasSuccessful():
    sys.exit(1)
