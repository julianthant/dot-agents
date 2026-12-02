import argparse
import io
import json
import subprocess
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, TextTestRunner, defaultTestLoader
from unittest.mock import patch

import tick

DAY = 24 * 3600
NOW = 1_800_000_000


class WeeklyRetro(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.starts, self.fail, self.config = [], None, {}

    def tick(self, now):
        def start(cfg, role, issue, host, route, **kw):
            self.starts.append(dict(role=role, issue=issue, host=host, route=route, **kw))
            if self.fail:
                error, self.fail = self.fail, None
                raise error
            return dict(label="Seat", route=route, dispatch="ctx_retro", terminal="term_retro")

        opts = argparse.Namespace(anchor="term_anchor", run="run_fleet")
        with (patch.object(tick, "RETRO_STAMP", self.root / "retro.json"),
              patch.object(tick, "supervisor", return_value=(["--from", "term_anchor", "--run", "run_fleet"], "run_fleet")),
              patch.object(tick.fleet_seat, "start", side_effect=start),
              patch.object(tick.fleet_seat.account_usage, "load_config", side_effect=self.load_config),
              redirect_stdout(io.StringIO())):
            try:
                tick.retro_tick(opts, self.root / "hr-relay", now)
            except (tick.OrcaError, tick.fleet_seat.NoSeat):
                pass  # scheduled_tick logs a failed step and runs the next one

    def load_config(self):
        if isinstance(self.config, BaseException):
            raise self.config
        return self.config

    def spec(self, n):
        args = self.starts[n]["worker_args"]
        return args[args.index("--spec") + 1]

    def test_one_retro_worker_a_week(self):
        self.tick(NOW)
        self.assertEqual(len(self.starts), 1)
        start = self.starts[0]
        self.assertEqual((start["role"], start["issue"], start["host"]), ("research", None, "local"))
        self.assertEqual(start["route"], tuple(tick.fleet_seat.LIM["chains"]["loop_worker"][0].split("/")))
        args = start["worker_args"]
        self.assertIn("retro skill", args[args.index("--spec") + 1])
        self.assertTrue(args[args.index("--task-title") + 1].startswith("retro "))
        for later in (180, DAY, 7 * DAY - 1):
            self.tick(NOW + later)
        self.assertEqual(len(self.starts), 1)
        self.tick(NOW + 7 * DAY)
        self.assertEqual(len(self.starts), 2)

    def test_refused_start_retries_next_sweep(self):
        for error in (tick.fleet_seat.NoSeat(["busy"]), tick.StartNotApplied("refused")):
            self.fail = error
            self.tick(NOW)
        self.tick(NOW + 180)
        self.tick(NOW + 360)
        self.assertEqual(len(self.starts), 3)

    def test_unconfirmed_start_is_not_repeated(self):
        self.fail = subprocess.TimeoutExpired("orca", 900)
        with self.assertRaises(subprocess.TimeoutExpired):
            self.tick(NOW)
        self.tick(NOW + 180)
        self.assertEqual(len(self.starts), 1)

    def test_bad_config_fails_the_phase_and_keeps_the_week(self):
        self.config = SystemExit("account x: agent sdk needs key_file")
        # The harness swallows OrcaError; call retro_tick directly to see SystemExit become one.
        with (patch.object(tick, "RETRO_STAMP", self.root / "retro.json"),
              patch.object(tick.fleet_seat.account_usage, "load_config", side_effect=self.load_config),
              redirect_stdout(io.StringIO()), self.assertRaisesRegex(tick.OrcaError, "retro account config")):
            tick.retro_tick(argparse.Namespace(), self.root, NOW)
        self.assertFalse((self.root / "retro.json").exists())
        self.tick(NOW + 180)
        self.config = {}
        self.tick(NOW + 360)
        self.assertEqual(len(self.starts), 1)

    def test_supervisor_failure_keeps_the_week(self):
        with (patch.object(tick, "RETRO_STAMP", self.root / "retro.json"),
              patch.object(tick, "supervisor", side_effect=tick.OrcaError("no anchor")),
              patch.object(tick.fleet_seat.account_usage, "load_config", return_value={}),
              redirect_stdout(io.StringIO()), self.assertRaises(tick.OrcaError)):
            tick.retro_tick(argparse.Namespace(), self.root, NOW)
        self.tick(NOW + 180)
        self.assertEqual(len(self.starts), 1)

    def test_previous_issue_reaches_the_next_brief(self):
        self.tick(NOW)
        self.assertIn("no previous retro issue", self.spec(0))
        stamp = self.root / "retro.json"
        stamp.write_text(json.dumps({**json.loads(stamp.read_text()), "issue": 91}))  # the worker records its issue
        self.tick(NOW + 7 * DAY)
        self.assertIn("previous retro issue is julianthant/dot-agents#91", self.spec(1))
        self.assertEqual(json.loads(stamp.read_text())["issue"], 91)


if not TextTestRunner().run(defaultTestLoader.loadTestsFromTestCase(WeeklyRetro)).wasSuccessful():
    raise SystemExit(1)

print("test_retro ok")
