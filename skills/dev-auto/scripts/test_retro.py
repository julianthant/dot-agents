import argparse
import io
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
        self.starts, self.fail = [], None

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
              patch.object(tick.fleet_seat.account_usage, "load_config", return_value={}),
              redirect_stdout(io.StringIO())):
            try:
                tick.retro_tick(opts, self.root / "hr-relay", now)
            except (tick.OrcaError, tick.fleet_seat.NoSeat):
                pass  # scheduled_tick logs a failed step and runs the next one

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


if not TextTestRunner().run(defaultTestLoader.loadTestsFromTestCase(WeeklyRetro)).wasSuccessful():
    raise SystemExit(1)

print("test_retro ok")
