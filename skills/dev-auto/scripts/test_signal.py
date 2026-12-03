import argparse
import io
import json
import re
import subprocess
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, TextTestRunner, defaultTestLoader
from unittest.mock import patch

import sweep

URL = "https://github.com/julianthant/hr-relay/actions/runs/{}"
SWEEP = 180  # launchd StartInterval


def harness(tmp):
    """Drive signal_tick and full_run_tick the way the sweep does, against fake GitHub and seat."""
    root = Path(tmp)
    state = argparse.Namespace(attempts={}, starts=[], detail_reads=[], fail=None, dispatched="", tasks=[],
                               lookups=[], start_stamps=[], signal_log=[], malformed_reply=None,
                               opts=argparse.Namespace(anchor="term_anchor", run="run_fleet"))

    def read(source, **query):
        assert "id" not in query, "run detail must not come from the roadmap's on-demand cache"
        if source == "full-run-admission":
            return {"head": "a" * 40, "reason": None}
        if source == "heads":
            return {"hr-relay": {"development": "a" * 40}}
        return []

    def command(*args):
        if args[:3] == ("gh", "workflow", "run"):
            return state.dispatched
        assert args[:2] == ("gh", "api"), args
        run, attempt = re.fullmatch(r"repos/julianthant/hr-relay/actions/runs/(\d+)/attempts/(\d+)", args[2]).groups()
        state.detail_reads.append((int(run), int(attempt)))
        if int(run) not in state.attempts:
            raise sweep.OrcaError("gh api failed: HTTP 404")
        return json.dumps(state.attempts[int(run)][int(attempt)])

    def runtime(*args):
        assert args[:2] == ("orchestration", "task-list") and "--run" in args, args
        state.lookups.append(args)
        if state.malformed_reply is not None:
            if isinstance(state.malformed_reply, Exception):
                raise state.malformed_reply
            return state.malformed_reply
        return {"tasks": [{"task_title": title} for title in state.tasks]}

    def start(cfg, role, issue, host, route, **kw):
        state.starts.append(dict(role=role, issue=issue, host=host, route=route, **kw))
        state.start_stamps.append(state.pending())
        assert kw.get("retry_request") is None
        if state.fail:
            error, state.fail = state.fail, None
            if error == "lost":  # Orca started the Task, then the receipt was lost
                args = kw["worker_args"]
                state.tasks.append(args[args.index("--task-title") + 1])
                raise subprocess.TimeoutExpired("orca", 900)
            raise error
        return dict(label="Seat", route=route, dispatch="ctx_signal", terminal="term_signal")

    def tick_once(now, dispatched=""):
        state.dispatched = dispatched
        output = io.StringIO()
        with (patch.object(sweep, "FULL_RUN_STAMP", root / "full-run.json"),
              patch.object(sweep.fleet_seat, "HOLDS", root / "holds.json"),
              patch.object(sweep.github_poller, "read", side_effect=read), patch.object(sweep, "command", command),
              patch.object(sweep, "runtime", runtime),
              patch.object(sweep, "supervisor", return_value=(["--from", "term_anchor", "--run", "run_fleet"], "run_fleet")),
              patch.object(sweep.fleet_seat, "start", side_effect=start),
              patch.object(sweep.fleet_seat.account_usage, "load_config", return_value={}),
              redirect_stdout(output)):
            try:
                sweep.signal_tick(state.opts, root / "hr-relay")
            except sweep.OrcaError:
                pass  # scheduled_sweep logs a failed step and runs the next one
            sweep.full_run_tick(now + 100_000)  # well past the zero "last dispatch" of an empty stamp
        state.signal_log.extend(json.loads(line.partition(" ")[2])
                                for line in output.getvalue().splitlines() if line.startswith("signal "))

    state.tick, state.root = tick_once, root
    state.pending = lambda: json.loads((root / "full-run.json").read_text()).get("pending", [])
    return state


def attempt(status, conclusion=None):
    return {"status": status, "conclusion": conclusion}


def spec_of(started):
    args = started["worker_args"]
    return args[args.index("--spec") + 1]


# A red dispatched run starts one signal worker; a second tick starts none; a green run starts none.
with TemporaryDirectory() as tmp:
    h = harness(tmp)
    h.tick(10_000, dispatched=URL.format(111) + "\n")
    assert h.pending() == [{"run": 111}]
    h.attempts[111] = {1: attempt("in_progress")}
    h.tick(10_000 + SWEEP)
    assert h.starts == []
    h.attempts[111] = {1: attempt("completed", "failure")}
    h.tick(10_000 + 2 * SWEEP)
    assert len(h.starts) == 1, h.starts
    started = h.starts[0]
    assert started["role"] == "research" and started["issue"] is None and started["host"] == "local"
    assert started["route"] == tuple(sweep.fleet_seat.LIM["chains"]["loop_worker"][0].split("/"))
    assert started["candidates"] == sweep.fleet_seat.routes_for("loop_worker", started["route"])
    assert started["worker_args"][:4] == ["--from", "term_anchor", "--run", "run_fleet"]
    assert started["worker_args"][-2:] == ["--worktree", "path:" + str(h.root / "hr-relay")]
    assert "signal" in spec_of(started) and "111 attempt 1" in spec_of(started) and "julianthant/hr-relay" in spec_of(started)
    assert spec_of(started).splitlines()[1:3] == ["/signal", "Role: $signal"]
    h.tick(10_000 + 3 * SWEEP)
    assert len(h.starts) == 1, "a second tick must not start another signal worker"
    h.tick(20_000, dispatched=URL.format(222))
    h.attempts[222] = {1: attempt("completed", "success")}
    h.tick(20_000 + SWEEP)
    h.tick(30_000, dispatched="")
    h.tick(30_000 + SWEEP)
    assert len(h.starts) == 1 and h.pending() == []

# Finding 1: at the sweep's 180 s cadence every tick reads the exact run straight from GitHub, so the
# roadmap's 60 s on-demand eviction cannot keep it pending; completion is seen on the very next sweep.
with TemporaryDirectory() as tmp:
    h = harness(tmp)
    h.tick(0, dispatched=URL.format(5))
    h.attempts[5] = {1: attempt("queued")}
    for n in range(1, 4):
        h.tick(n * SWEEP)
    h.attempts[5] = {1: attempt("completed", "failure")}
    h.tick(4 * SWEEP)
    assert h.detail_reads == [(5, 1)] * 4 and len(h.starts) == 1, (h.detail_reads, h.starts)

# Finding 2a: a red run whose start fails stays pending across the next dispatch, beside the new run.
with TemporaryDirectory() as tmp:
    h = harness(tmp)
    h.tick(0, dispatched=URL.format(301))
    h.attempts[301] = {1: attempt("completed", "failure")}
    h.fail = sweep.fleet_seat.NoSeat(["busy"])
    h.tick(sweep.FULL_RUN_SECONDS, dispatched=URL.format(302))
    assert [e["run"] for e in h.pending()] == [301, 302] and len(h.starts) == 1
    h.attempts[302] = {1: attempt("in_progress")}
    h.tick(sweep.FULL_RUN_SECONDS + SWEEP)
    assert len(h.starts) == 2 and "301 attempt 1" in spec_of(h.starts[1])
    assert [e["run"] for e in h.pending()] == [302]

# Finding 2b: a start that takes effect but returns no receipt is never started again: the next sweep finds
# its deterministic Task title in task-list and settles the run.
with TemporaryDirectory() as tmp:
    h = harness(tmp)
    h.tick(0, dispatched=URL.format(401))
    h.attempts[401] = {1: attempt("completed", "failure")}
    h.fail = "lost"
    h.tick(SWEEP)
    assert h.tasks == ["signal 401 attempt 1"]
    assert h.pending() == [{"run": 401, "starting": True, "task_title": h.tasks[0]}]
    h.tick(2 * SWEEP)
    h.tick(3 * SWEEP)
    assert len(h.starts) == 1 and h.pending() == []

# Finding 2c: each pending run is isolated: a persistent 404 on the first entry stays pending and logged,
# and a later red entry still signals.
with TemporaryDirectory() as tmp:
    h = harness(tmp)
    h.tick(0, dispatched=URL.format(601))
    h.tick(sweep.FULL_RUN_SECONDS, dispatched=URL.format(602))
    h.attempts[602] = {1: attempt("completed", "failure")}
    h.tick(sweep.FULL_RUN_SECONDS + SWEEP)
    h.tick(sweep.FULL_RUN_SECONDS + 2 * SWEEP)
    assert len(h.starts) == 1 and "602 attempt 1" in spec_of(h.starts[0])
    assert [e["run"] for e in h.pending()] == [601]

# Finding 3: a manual rerun reuses the run id; the sweep judges and briefs only the attempt it dispatched.
with TemporaryDirectory() as tmp:
    h = harness(tmp)
    h.tick(0, dispatched=URL.format(501))
    h.attempts[501] = {1: attempt("completed", "failure"), 2: attempt("completed", "success")}
    h.tick(SWEEP)
    assert h.detail_reads == [(501, 1)] and len(h.starts) == 1 and "/attempts/1" in spec_of(h.starts[0])
    h2 = harness(tmp + "/green")
    Path(tmp, "green").mkdir()
    h2.tick(0, dispatched=URL.format(502))
    h2.attempts[502] = {1: attempt("completed", "success"), 2: attempt("completed", "failure")}
    h2.tick(SWEEP)
    assert h2.starts == [] and h2.pending() == []

# Finding 4: the skill keys a group by the shared source, traced past test frames, and matches a Bug by its
# stated coverage, so one regression across two test files is one group and joins the Bug that covers it.
skill = (Path(__file__).resolve().parents[2] / "signal/SKILL.md").read_text()
assert "not the test name" in skill
views = re.findall(r"gh run view[^`\n]*", skill)
assert len(views) >= 4 and all("--attempt 1" in v for v in views), views
assert re.search(r"(?s)test file.{0,200}trace", skill), "the key must trace past a test-file frame"
assert re.search(r"(?s)stated coverage", skill) and "#1350" in skill


class SignalStartRecovery(TestCase):
    def test_known_no_start_reconciles_before_retrying(self):
        for error in (sweep.fleet_seat.NoSeat(["busy"]), sweep.StartNotApplied("refused")):
            with self.subTest(error=type(error).__name__), TemporaryDirectory() as tmp:
                h = harness(tmp)
                h.tick(0, dispatched=URL.format(701))
                h.attempts[701] = {1: attempt("completed", "failure")}
                h.fail = error
                h.tick(SWEEP)
                h.tick(2 * SWEEP)
                self.assertEqual(len(h.lookups), 1)
                self.assertEqual(len(h.starts), 2)
                self.assertEqual(h.start_stamps, [[{
                    "run": 701, "starting": True, "task_title": "signal 701 attempt 1",
                }]] * 2)
                self.assertEqual(h.pending(), [])

    def test_ambiguous_start_waits_for_its_task(self):
        with TemporaryDirectory() as tmp:
            h = harness(tmp)
            h.tick(0, dispatched=URL.format(702))
            h.attempts[702] = {1: attempt("completed", "failure")}
            h.fail = subprocess.TimeoutExpired("orca", 900)
            h.tick(SWEEP)
            h.tick(2 * SWEEP)
            self.assertEqual(len(h.starts), 1)
            self.assertEqual([entry["run"] for entry in h.pending()], [702])
            args = h.starts[0]["worker_args"]
            h.tasks.append(args[args.index("--task-title") + 1])
            h.tick(3 * SWEEP)
            self.assertEqual(len(h.starts), 1)
            self.assertEqual(h.pending(), [])

    def test_malformed_task_list_keeps_later_runs_moving(self):
        for reply in ({"tasks": None}, {"tasks": [None]}, {"tasks": [{}]}, {"tasks": {}}, [],
                      {"tasks": [], "truncated": True}, AttributeError("invalid envelope")):
            with self.subTest(reply=reply), TemporaryDirectory() as tmp:
                h = harness(tmp)
                h.tick(0, dispatched=URL.format(703))
                h.attempts[703] = {1: attempt("completed", "failure")}
                h.fail = subprocess.TimeoutExpired("orca", 900)
                h.tick(sweep.FULL_RUN_SECONDS, dispatched=URL.format(704))
                h.attempts[704] = {1: attempt("completed", "failure")}
                h.malformed_reply = reply
                h.tick(sweep.FULL_RUN_SECONDS + SWEEP)
                self.assertEqual(len(h.starts), 2)
                self.assertIn("704 attempt 1", spec_of(h.starts[-1]))
                self.assertEqual([entry["run"] for entry in h.pending()], [703])
                reason = ("malformed signal task-list envelope" if isinstance(reply, AttributeError)
                          else "malformed or incomplete signal task-list reply")
                self.assertIn({"run": 703, "reason": reason}, h.signal_log)

    def test_reconciliation_uses_the_saved_title(self):
        with TemporaryDirectory() as tmp:
            h = harness(tmp)
            h.tick(0, dispatched=URL.format(705))
            path = h.root / "full-run.json"
            stamp = json.loads(path.read_text())
            stamp["pending"][0].update(starting=True, task_title="previous signal task title")
            path.write_text(json.dumps(stamp))
            h.tasks.append("previous signal task title")
            h.tick(SWEEP)
            self.assertEqual(h.starts, [])
            self.assertEqual(h.detail_reads, [])
            self.assertEqual(h.pending(), [])


if not TextTestRunner().run(defaultTestLoader.loadTestsFromTestCase(SignalStartRecovery)).wasSuccessful():
    raise SystemExit(1)

print("test_signal ok")
