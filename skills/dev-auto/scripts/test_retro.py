import argparse
import io
import json
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, TextTestRunner, defaultTestLoader
from unittest.mock import Mock, patch

import sweep

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "retro" / "scripts"))
import retro  # noqa: E402

DAY = 24 * 3600
NOW = 1_800_000_000


class WeeklyRetro(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.starts, self.fail, self.config, self.caught = [], None, {}, None
        self.supervisor = Mock(return_value=(["--from", "term_anchor", "--run", "run_fleet"], "run_fleet"))

    def tick(self, now):
        def start(cfg, role, issue, host, route, **kw):
            self.starts.append(dict(role=role, issue=issue, host=host, route=route, **kw))
            if self.fail:
                error, self.fail = self.fail, None
                raise error
            return dict(label="Seat", route=route, dispatch="ctx_retro", terminal="term_retro")

        opts = argparse.Namespace(anchor="term_anchor", run="run_fleet")
        with (patch.object(sweep, "RETRO_STAMP", self.root / "retro.json"),
              patch.object(sweep, "supervisor", self.supervisor),
              patch.object(sweep.fleet_seat, "start", side_effect=start),
              patch.object(sweep.fleet_seat.account_usage, "load_config", side_effect=self.load_config),
              redirect_stdout(io.StringIO())):
            try:
                sweep.retro_tick(opts, self.root / "hr-relay", now)
            except (sweep.OrcaError, sweep.fleet_seat.NoSeat) as e:
                self.caught = e  # scheduled_sweep logs a failed step and runs the next one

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
        self.assertEqual(start["route"], tuple(sweep.fleet_seat.LIM["chains"]["loop_worker"][0].split("/")))
        args = start["worker_args"]
        self.assertIn("retro skill", args[args.index("--spec") + 1])
        self.assertEqual(self.spec(0).splitlines()[1:3], ["/retro", "Role: $retro"])
        self.assertTrue(args[args.index("--task-title") + 1].startswith("retro "))
        for later in (180, DAY, 7 * DAY - 1):
            self.tick(NOW + later)
        self.assertEqual(len(self.starts), 1)
        self.tick(NOW + 7 * DAY)
        self.assertEqual(len(self.starts), 2)

    def test_refused_start_retries_next_sweep(self):
        for error in (sweep.fleet_seat.NoSeat(["busy"]), sweep.StartNotApplied("refused")):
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
        for n, error in enumerate((ValueError("accounts.toml: bad row"), SystemExit("account x: agent sdk needs key_file"))):
            self.config = error
            self.tick(NOW + n * 180)
            self.assertRegex(str(self.caught), "retro account config")
            self.assertFalse((self.root / "retro.json").exists())
        self.supervisor.assert_not_called()
        self.assertEqual(self.starts, [])
        self.config = {}
        self.tick(NOW + 360)
        self.assertEqual(len(self.starts), 1)

    def test_supervisor_failure_keeps_the_week(self):
        with (patch.object(sweep, "RETRO_STAMP", self.root / "retro.json"),
              patch.object(sweep, "supervisor", side_effect=sweep.OrcaError("no anchor")),
              patch.object(sweep.fleet_seat.account_usage, "load_config", return_value={}),
              redirect_stdout(io.StringIO()), self.assertRaises(sweep.OrcaError)):
            sweep.retro_tick(argparse.Namespace(), self.root, NOW)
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


def issue(n, closed=None, comments=0, author="julianthant", body="", pr=False):
    item = {"number": n, "title": f"t{n}", "closed_at": closed, "comments": comments, "user": {"login": author},
            "body": body, "html_url": f"https://github.com/o/r/issues/{n}"}
    return {**item, "pull_request": {}} if pr else item


class RetroReads(TestCase):
    """The skill's scans read REST listings, never the search API."""

    def fake(self, routes):
        def gh(*args):
            self.assertNotIn("search", " ".join(args))
            if args[1] == "graphql":
                query = args[-1]
                if "items(first" in query:
                    self.assertIn("--paginate", args)
                    return routes["repos"]
                if "fields(first" in query:
                    return routes["fields"]
                return routes[("graphql", args[args.index("-F") + 5])]
            if "per_page=" in args[-1]:
                self.assertIn("--paginate", args)
            return routes[args[-1]]
        return patch.object(retro, "gh", side_effect=gh)

    def test_findings_read_every_page_by_closed_time(self):
        start, end = "2026-11-24T00:00:00Z", "2026-12-01T00:00:00Z"
        page1 = [issue(n, "2026-11-25T10:00:00Z", 1) for n in range(1, 101)]
        page2 = [issue(101, "2026-11-30T23:59:59Z", 2), issue(102, "2026-12-01T00:00:00Z", 1),
                 issue(103, "2026-11-23T23:59:59Z", 1), issue(104, "2026-11-26T00:00:00Z", 1, pr=True),
                 issue(105, "2026-11-26T00:00:00Z", 0)]
        comments = {f"repos/o/r/issues/{n}/comments?per_page=100": [[{"body": "Retro: none"}]] for n in range(1, 101)}
        comments["repos/o/r/issues/101/comments?per_page=100"] = [
            [{"body": "lgtm"}] * 100, [{"body": "REVIEW VERDICT: FIX abc\n1. bug"}, {"body": "Retro: lint x"}]]
        routes = {f"repos/o/r/issues?state=closed&since={start}&per_page=100": [page1, page2], **comments}
        with self.fake(routes):
            found = retro.findings("o/r", start, end)
        self.assertEqual([f["number"] for f in found], [*range(1, 102)])
        self.assertEqual(found[-1]["comments"], ["REVIEW VERDICT: FIX abc\n1. bug", "Retro: lint x"])

    def test_repos_reach_past_the_first_thousand_items(self):
        def page(names):
            return {"data": {"user": {"projectV2": {"items": {"nodes": [
                {"content": None if n is None else {"repository": {"nameWithOwner": n}}} for n in names]}}}}}
        pages = [page(["o/a"] * 100) for _ in range(10)] + [page([None, "o/late"])]
        with self.fake({"repos": pages}):
            self.assertEqual(retro.repos(), ["o/a", "o/late"])

    def test_filed_trusts_only_the_exact_marker_from_the_operator(self):
        marker = "Retro-source: julianthant/dot-agents#91 item 2"

        def item(project=5, owner="julianthant", **values):
            nodes = [{}, *({"name" if k == "Area" else "date": v, "field": {"name": k}} for k, v in values.items())]
            return {"data": {"repository": {"issue": {"projectItems": {"nodes": [
                {"project": {"number": project, "owner": {"login": owner}}, "fieldValues": {"nodes": nodes}}]}}}}}
        routes = {
            "repos/julianthant/dot-agents/issues/91": {"created_at": "2026-11-24T00:00:00Z"},
            "fields": {"data": {"user": {"projectV2": {"fields": {"nodes": [
                {"name": "Title"}, {"name": "Area"}, {"name": "Start"}, {}]}}}}},
            "repos/o/r/issues?state=all&creator=julianthant&since=2026-11-24T00:00:00Z&per_page=100": [[
                issue(7, body=f"Now\n{marker}"), issue(8, author="stranger", body=marker),
                issue(9, body=f"see {marker} later"), issue(10, body=marker + "0"), issue(11, body=marker, pr=True),
                issue(12, body=f"x\n{marker}"), issue(13, body=marker)]],
            ("graphql", "n=7"): item(Area="Fleet", Start="2026-12-01"),
            ("graphql", "n=12"): item(owner="stranger", Area="Fleet", Start="2026-12-01"),
            ("graphql", "n=13"): item(Start="2026-12-01"),  # restarted after item-add, before Area was set
        }
        with self.fake(routes):
            found = retro.filed("o/r", 91, 2)
        self.assertEqual([(f["number"], f["missing"]) for f in found],
                         [(7, []), (12, ["Project 5", "Area", "Start"]), (13, ["Area"])])

    def test_skill_never_uses_search(self):
        skill = (Path(retro.__file__).parents[1] / "SKILL.md").read_text()
        self.assertNotIn("--search", skill)
        self.assertNotIn("item-list", skill)
        self.assertIn("scripts/retro.py repos", skill)
        self.assertIn("empty `missing`", skill)
        self.assertIn("scripts/retro.py findings", skill)
        self.assertIn("scripts/retro.py filed", skill)


if not TextTestRunner().run(defaultTestLoader.loadTestsFromTestCase(RetroReads)).wasSuccessful():
    raise SystemExit(1)

if not TextTestRunner().run(defaultTestLoader.loadTestsFromTestCase(WeeklyRetro)).wasSuccessful():
    raise SystemExit(1)

print("test_retro ok")
