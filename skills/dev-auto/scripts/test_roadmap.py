import json
import os
import re
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from shutil import copy2
import subprocess
import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import github_poller
import sweep
import roadmap
import seat as pick

# Replies as `gh api -i` prints them (headers trimmed to the ones read); a 304 exits 1 with an empty body.
R304 = 'HTTP/2.0 304 Not Modified\r\nEtag: "{tag}"\r\nX-Ratelimit-Remaining: 3992\r\n\r\n'
R200 = 'HTTP/2.0 200 OK\r\nCache-Control: private, max-age=60, s-maxage=60\r\nEtag: W/"{tag}"\r\n\r\n{body}'
SINCE = "2026-11-23T13:00:00Z"
COMMAND = sweep.command  # the real one, run over a faked gh process
READINESS = roadmap.readiness
REAL_PULL_REQUESTS = roadmap.pull_requests
RUNS = {repo: f"repos/{github_poller.OWNER}/{repo}/actions/runs?per_page=100" for repo in github_poller.REPOS}
SEARCH = "search/issues?per_page=1&q=repo%3Ajulianthant%2Fhr-relay+is%3Apr+is%3Amerged+base%3Adevelopment+merged%3A%3E2026-11-23"


def issue(n, stage):
    return {"number": n, "title": f"lane / {n}", "issueType": {"name": "Task"}, "state": "OPEN", "stateReason": None,
            "body": "Coder: codex / gpt-6.2-sol / medium", "blocking": {"nodes": [], "totalCount": 0},
            "assignees": {"totalCount": 0}, "closedByPullRequestsReferences": {"totalCount": 0},
            "milestone": None, "labels": {"nodes": [], "totalCount": 0}, "parent": None, "subIssues": {"totalCount": 0},
            "subIssuesSummary": None, "blockedBy": {"nodes": [], "totalCount": 0}, "updatedAt": "2026-11-23T12:00:00Z",
            "projectItems": {"totalCount": 1, "nodes": [{"id": f"item{n}", "project": {"number": 5, "owner": {"login": "julianthant"}},
                                        "status": {"name": "In Progress"}, "agent": None,
                                        "stage": stage and {"name": stage}, "area": None}]}}


FIELDS = {"Status": {"id": "f_status", "name": "Status", "options": [{"id": "o_done", "name": "Done"}]},
          "Agent": {"id": "f_agent", "name": "Agent"},
          "Agent state": {"id": "f_stage", "name": "Agent state",
                          "options": [{"id": "o_coding", "name": "Coding"}, {"id": "o_review", "name": "Reviewing"}]},
          "Area": {"id": "f_area", "name": "Area", "options": [{"id": "o_tick", "name": "Tick"}]},
          "Lease": {"id": "f_lease", "name": "Lease"}, "Step": {"id": "f_step", "name": "Step"}}
GITHUB = {"pipeline": {"devPrs": []}, "milestones": ["Staging cut"]}
REST = {
    "releases?per_page=1": [{"tag_name": "v1", "published_at": SINCE}],
    "compare/staging...development?per_page=1": {"ahead_by": 8},
    "compare/main...development?per_page=1": {"ahead_by": 9},
    "milestones?state=open&per_page=50": [{"title": "Staging cut"}],
}


class Roadmap(unittest.TestCase):
    def test_open_stream_emits_after_a_sweep_write_and_cached_source_changes(self):
        self.live_card(step="Before the edit")
        self.warm()
        stop = Event()
        stream = roadmap.BoardStream()
        watcher = self.poller.schedule(stop, 0.1, roadmap.board_observer(self.poller, stream))
        with roadmap.make_server(sweep.SNAPSHOT.parent, "127.0.0.1", 0, self.poller, stream) as server:
            serving = Thread(target=server.serve_forever, daemon=True)
            serving.start()
            try:
                def receive(response):
                    for line in iter(response.readline, b""):
                        if line.startswith(b"data: "):
                            self.assertEqual(response.readline(), b"\n")
                            return json.loads(line[6:])
                    self.fail("roadmap stream disconnected")

                url = f"http://127.0.0.1:{server.server_port}/events"
                with urlopen(url, timeout=2) as response:
                    self.assertEqual(response.headers.get_content_type(), "text/event-stream")
                    initial = receive(response)
                    self.assertEqual(initial["issues"][0]["now"]["step"], "Before the edit")

                    self.edit("f_step", "--text", "Written through")
                    edited = receive(response)
                    self.assertEqual(edited["issues"][0]["now"]["step"], "Written through")
                    self.assertEqual(edited["issues"][1], initial["issues"][1])

                    agent = issue(8, "Coding")
                    agent["projectItems"]["nodes"][0]["agent"] = {"text": "coder model"}
                    self.poller.set("agent-issues", [agent])
                    self.assertEqual(receive(response)["agentIssues"][0]["n"], 8)

                    self.poller.set("prs", {"devPrs": [{"n": 13, "head": "task/example", "issues": [], "checks": "green"}]})
                    self.assertEqual(receive(response)["pipeline"]["devPrs"][0]["checks"], "green")

                    meta = {"id": "proj", "fields": {"Area": {"options": [{"name": "Fleet"}]}}}
                    self.poller.set("project", meta)
                    self.assertEqual(receive(response)["areas"], ["Fleet"])

                    sweep.edit_snapshot(lambda snap: {**snap, "open": snap["open"][:1], "closed": [
                        dict(snap["open"][1], state="CLOSED", stateReason="COMPLETED")]})
                    self.assertTrue(receive(response)["issues"][1]["done"])

                with urlopen(url, timeout=2) as response:
                    self.assertTrue(receive(response)["issues"][1]["done"])
            finally:
                stop.set()
                watcher.join(5)
                server.shutdown()
                serving.join(5)
        self.assertEqual(self.sent, [])

    def test_status_is_available_without_requesting_a_refresh(self):
        with roadmap.make_server(sweep.SNAPSHOT.parent, "127.0.0.1", 0) as server:
            serving = Thread(target=server.serve_forever, daemon=True)
            serving.start()
            try:
                with urlopen(f"http://127.0.0.1:{server.server_port}/status", timeout=5) as response:
                    status = json.load(response)
                self.assertIn("sources", status)
                self.assertIn("callsLastHour", status)
                with self.assertRaises(HTTPError) as error:
                    urlopen(Request(f"http://127.0.0.1:{server.server_port}/status",
                                    headers={"Host": "unknown.example"}), timeout=5)
                self.assertEqual(error.exception.code, 400)
                error.exception.close()
            finally:
                server.shutdown()
                serving.join(5)

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name)
        for target, name in ((sweep, "SNAPSHOT"), (sweep, "PROJECT_CACHE"), (roadmap, "STATE")):
            p = patch.object(target, name, d / {"SNAPSHOT": "issues.json", "PROJECT_CACHE": "project.json",
                                                 "STATE": "roadmap.json"}[name])
            p.start()
            self.addCleanup(p.stop)
        sweep.SNAPSHOT.write_text(json.dumps({"fetched": time.time(), "read": time.time(), "closed_full": time.time(),
                                             "open": [issue(1, "Queued"), issue(2, None)], "closed": []}))
        sweep.PROJECT_CACHE.write_text(json.dumps({"id": "proj", "fields": FIELDS}))
        self.replies, self.sent = {}, []
        self.prs = {"devPrs": [], "stagingPr": [], "agentPrs": []}
        # Any GitHub read outside the conditional polls fails the test unless it expects one.
        self.reads = []
        for target, name in ((sweep, "command"), (roadmap, "github_query")):
            p = patch.object(target, name, side_effect=lambda *a: self.reads.append(a) or self.answer(a))
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(roadmap.subprocess, "run", side_effect=self.gh_api)
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(roadmap, "readiness", return_value={})
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(roadmap, "pull_requests", side_effect=lambda: self.prs)
        p.start()
        self.addCleanup(p.stop)
        self.now = time.time()
        self.poller = github_poller.Poller(clock=lambda: self.now)
        self.poller.set("project", {"id": "proj", "fields": FIELDS})

    def answer(self, a):
        raise AssertionError(f"unexpected GitHub read {a}")

    def gh_api(self, argv, **kw):
        if argv[0] == "git":
            return subprocess.CompletedProcess(argv, 0, getattr(self, "heads", ""), "")
        self.sent.append(argv)
        reply = self.replies.get(argv[-1], R304.format(tag="cached"))
        return subprocess.CompletedProcess(argv, 1 if reply.startswith("HTTP/2.0 304") else 0, reply, "")

    def warm(self):
        if not roadmap.STATE.exists():
            roadmap.STATE.write_text(json.dumps(GITHUB))

    def runs(self, *runs):
        self.replies[RUNS["hr-relay"]] = R200.format(tag="runs", body=json.dumps({"workflow_runs": runs}))

    def prepare(self):
        for path, body in REST.items():
            self.replies.setdefault(f"repos/{roadmap.REPO}/{path}", R200.format(tag="cached", body=json.dumps(body)))
        for path in RUNS.values():
            self.replies.setdefault(path, R200.format(tag="runs", body='{"workflow_runs":[]}'))
        self.replies.setdefault(SEARCH, R200.format(tag="search", body='{"total_count":7}'))
        self.poller.set("heads", roadmap.branch_heads())
        self.poller.set("prs", roadmap.pull_requests())
        opened = json.loads(sweep.SNAPSHOT.read_text())["open"]
        with (patch.object(sweep, "issue_nodes", side_effect=lambda state, *_, **kw: opened if state == "OPEN" else []),
              patch.object(sweep, "issue_page", return_value={"nodes": [], "pageInfo": {"hasNextPage": False}})):
            roadmap.poll_issues(self.poller)

    def full(self):
        self.prepare()
        self.poller.poll_runs()
        self.poller.set("pipeline", roadmap.pipeline(self.poller))
        return roadmap.publish_board(self.poller, None)

    def edit(self, field, *value, item="item1"):
        with patch.object(sweep.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "{}", "")):
            COMMAND("gh", "project", "item-edit", "--project-id", "proj", "--id", item, "--field-id", field, *value)

    def test_legacy_lease_is_ignored_by_the_roadmap_card(self):
        self.edit("f_lease", "--number", "1795389500")
        self.edit("f_lease", "--clear", item="item2")
        self.warm()
        rows = self.full()["issues"]
        self.assertTrue(all("lease" not in row for row in rows))

    def test_ready_rows_match_fill_dry_run_and_held_rows_explain_why(self):
        self.warm()
        bug, blocked, full, later, missing = [issue(n, "Queued") for n in range(1, 6)]
        for n in (bug, blocked, full, later, missing):
            n["projectItems"]["nodes"][0]["status"]["name"] = "Todo"
        bug["issueType"]["name"] = "Bug"
        blocked["blockedBy"] = {"totalCount": 1, "nodes": [{"number": 1, "state": "OPEN"}]}
        later["milestone"] = {"title": "Later"}
        missing["title"] = "missing / base"
        snap = json.loads(sweep.SNAPSHOT.read_text())
        snap["open"] = [bug, blocked, full, later, missing]
        sweep.SNAPSHOT.write_text(json.dumps(snap))
        self.heads = "abc refs/heads/feature/lane\n"

        def refs(argv):
            return {"remote": "https://github.com/julianthant/hr-relay.git",
                    "for-each-ref": "", "ls-remote": "abc refs/heads/feature/lane"}[argv[3]]

        def seat(*args, holds):
            return (None, ["capacity"]) if holds else ({"id": "seat", "label": "seat"}, [])

        with (patch.object(roadmap, "readiness", READINESS), patch.object(self, "answer", side_effect=refs),
              patch.object(sweep, "github_state", side_effect=lambda source: {
                  "issues": snap, "heads": {"hr-relay": {"feature/lane": "abc"}}}[source]),
              patch.object(Path, "home", return_value=sweep.SNAPSHOT.parent),
              patch.object(sweep, "inventory", return_value=set()),
              patch.object(pick.account_usage, "load_config", return_value={}),
              patch.object(pick, "pick", side_effect=seat)):
            rows = self.full()["issues"]
            self.assertEqual(roadmap.render()["issues"], rows)
            with redirect_stdout(StringIO()) as output:
                sweep.fill(SimpleNamespace(repo_path=Path("/fixture"), issue=None, dry_run=True, holds=None))
        starts = [json.loads(line.split("would start ", 1)[-1])["issue"]
                  for line in output.getvalue().splitlines() if "would start " in line]
        self.assertEqual(starts, [1])
        self.assertEqual([r["n"] for r in rows if r["ready"]], starts)
        self.assertEqual({r["n"]: r["holdReason"] for r in rows},
                         {1: None, 2: "blocked by #1", 3: "no seat", 4: "needs operator",
                          5: "base missing on origin"})

    def test_tick_edits_reach_the_roadmap_without_a_github_read(self):
        self.warm()
        self.edit("f_stage", "--single-select-option-id", "o_coding")
        self.edit("f_agent", "--text", "coder m e @a")
        self.edit("f_stage", "--clear", item="item2")
        rows = {r["n"]: r for r in roadmap.render()["issues"]}
        self.assertEqual((rows[1]["agent"], rows[1]["who"], rows[2]["agent"]), ("Coding", "coder m e @a", None))
        self.assertEqual(self.reads, [])
        self.assertGreater(json.loads(sweep.SNAPSHOT.read_text())["fetched"], 0)  # still fresh: no refetch owed

    def test_local_render_with_stale_snapshot_and_cold_caches_stays_offline(self):
        snap = json.loads(sweep.SNAPSHOT.read_text())
        sweep.SNAPSHOT.write_text(json.dumps({**snap, "fetched": 0}))
        sweep.PROJECT_CACHE.unlink()
        with (patch.object(roadmap, "readiness", READINESS),
              patch.object(roadmap.subprocess, "run", side_effect=AssertionError("unexpected subprocess")),
              patch.object(roadmap, "pull_requests", side_effect=AssertionError("unexpected PR query"))):
            data = roadmap.render()
        self.assertEqual({r["n"] for r in data["issues"]}, {1, 2})
        self.assertIsNone(data["githubFetchedAt"])
        self.assertEqual(self.reads, [])

    def test_each_render_reads_the_latest_tick_even_when_github_is_unchanged(self):
        self.warm()
        self.assertIsNone(roadmap.render()["tick"])
        status = {"lastRun": SINCE, "errors": [{"phase": "watch", "error": "OrcaError"}]}
        sweep.SNAPSHOT.with_name("tick.json").write_text(json.dumps(status))
        self.assertEqual(roadmap.render()["tick"], status)
        status["errors"] = []
        sweep.SNAPSHOT.with_name("tick.json").write_text(json.dumps(status))
        self.assertEqual(roadmap.render()["tick"], status)
        self.assertEqual(self.reads, [])

    def live_card(self, *, phase="Coding", agent="coder gpt-6.2-sol medium @seat", step=None):
        snap = json.loads(sweep.SNAPSHOT.read_text())
        item = snap["open"][0]["projectItems"]["nodes"][0]
        item.update(stage={"name": phase}, agent={"text": agent} if agent else None,
                    step={"text": step} if step else None)
        sweep.SNAPSHOT.write_text(json.dumps(snap))

    def test_project_step_reaches_the_worker_row_with_a_plain_state(self):
        self.warm()
        self.live_card()
        self.edit("f_step", "--text", "Writing the evidence-replay test")
        row = roadmap.render()["issues"][0]
        self.assertEqual(row["now"]["step"], "Writing the evidence-replay test")
        self.assertEqual(row["agentLabel"], "Writing code")
        self.assertEqual(row["agent"], "Coding")
        self.assertEqual(roadmap.AGENT_LABELS, {
            "Queued": "Waiting to start", "Coding": "Writing code", "CI running": "Waiting for CI",
            "Reviewing": "In review", "Fixing": "Fixing review findings", "Needs you": "Waiting for the operator",
            "Handed off": "Handed off", "Merging": "Merging",
        })

    def test_current_head_drives_draft_review_and_merge(self):
        sha, old = "a" * 40, "b" * 40
        ticket = issue(1422, "Reviewing")
        branch = "task/lane/regression"
        ticket["body"] += f"\nBranch: {branch}. PR into development."
        snap = {"open": [ticket]}
        pr = {"n": 1591, "head": branch, "sha": sha, "checks": "green", "draft": True, "issues": [1422]}
        ci = {"head_sha": sha, "status": "completed", "conclusion": "success"}
        state = {"heads": {"hr-relay": {branch: sha}}, "pipeline": {"devPrs": [pr]},
                 "task_runs": {"hr-relay": {branch: ci}}, "reviews": {"hr-relay": {}}}

        def live():
            return roadmap.now_rows(snap, state)[ticket["number"]]

        self.assertEqual(live()["checkpoints"], ["done", "done", "pending", "pending"])
        self.assertEqual(live()["status"], "Waiting for review request")
        ticket["number"] = 1425
        ticket["projectItems"]["nodes"][0]["stage"] = {"name": "Coding"}
        state["reviews"]["hr-relay"]["1425"] = {"sha": old, "state": "PUSH"}
        self.assertEqual(live()["stage"], 2)
        state["reviews"]["hr-relay"]["1425"] = {"sha": sha, "state": "PUSH"}
        self.assertEqual(live()["checkpoints"], ["done", "done", "done", "pending"])
        state["reviews"]["hr-relay"]["1425"]["state"] = "FIX"
        self.assertEqual((live()["checkpoints"][2], live()["status"]), ("failed", "Fixing"))

        state["reviews"]["hr-relay"]["1425"]["state"] = "PUSH"
        state["pipeline"]["fullRun"] = {"conclusion": "failure", "url": "https://github.com/example/actions/runs/12"}
        pr["draft"] = False
        ticket["projectItems"]["nodes"][0]["stage"] = {"name": "Needs you"}
        self.assertEqual(live()["checkpoints"], ["done", "done", "done", "active"])
        self.assertEqual(live()["status"], "Ready to merge")
        self.assertFalse(live()["warning"])
        pr["checks"] = "failing"
        self.assertEqual(live()["checkpoints"], ["done", "done", "done", "pending"])
        self.assertEqual(live()["status"], "PR checks failing")
        self.assertTrue(live()["warning"])
        pr["checks"] = "green"
        state["heads"]["hr-relay"][branch] = old
        self.assertEqual(live()["checkpoints"], ["done", "active", "pending", "pending"])
        state["heads"]["hr-relay"][branch] = sha
        pr["merged"] = True
        self.assertEqual((live()["checkpoints"], live()["status"]), (["done"] * 4, "Done"))

    def test_board_poll_uses_trusted_head_comments_without_reading_pr_files(self):
        sha = "a" * 40
        branch = "task/lane/1"
        self.heads = f"{sha} refs/heads/{branch}\n"
        self.prs["devPrs"] = [{"n": 77, "head": branch, "sha": sha, "issues": [1],
                               "draft": False, "checks": "green"}]
        self.runs({"head_branch": branch, "head_sha": sha, "event": "push", "status": "completed",
                   "path": ".github/workflows/development.yml", "conclusion": "success"})
        root = f"repos/{roadmap.REPO}"
        comments = f"{root}/issues/1/comments?per_page=100&page=1"
        paths = f"{root}/pulls/77/files?per_page=100&page=1"

        def reply(path, content):
            self.replies[path] = R200.format(tag=str(content), body=json.dumps(content))

        reply(comments, [
            {"id": 1, "author_association": "OWNER", "body": f"Review request: {sha}"},
            {"id": 2, "author_association": "COLLABORATOR", "body": f"REVIEW VERDICT: PUSH {sha}\nFindings"},
            {"id": 3, "author_association": "NONE", "body": f"REVIEW VERDICT: FIX {sha}"},
        ])
        reply(paths, [{"filename": "docs/renamed.md", "previous_filename": "src/old.md"}])
        full = {"conclusion": "failure", "url": "https://github.com/example/actions/runs/12"}
        self.prepare()
        self.poller.set("agent-issues", [])
        self.poller.poll_runs()
        with patch.object(roadmap, "executed_full_run", return_value=full):
            initial = roadmap.publish_board(self.poller, None)
            self.assertEqual(initial["issues"][0]["now"]["stage"], 2)
            self.poller.poll_details()
            data = roadmap.publish_board(self.poller, None)
        row = data["issues"][0]["now"]
        self.assertEqual(row["checkpoints"], ["done", "done", "done", "active"])
        self.assertEqual(row["status"], "Ready to merge")
        self.assertFalse(row["warning"])
        self.assertEqual(data["pipeline"]["fullRun"], full)
        self.assertNotIn(paths, [argv[-1] for argv in self.sent])
        self.assertEqual(roadmap.render()["issues"][0]["now"], row)

    def test_a_red_task_ci_stays_red_when_the_card_phase_changes(self):
        self.heads = "abcdef0 refs/heads/task/lane/1\n"
        self.runs({"head_branch": "task/lane/1", "head_sha": "abcdef0", "event": "push",
                   "path": ".github/workflows/development.yml", "status": "completed", "conclusion": "failure"})
        self.prs = {"devPrs": [{"n": 637, "head": "task/lane/1", "sha": "abcdef0", "checks": "failing", "issues": [1]}]}
        self.full()
        for phase, step in (
            ("Fixing", "Fixing failing CI on abcdef0"),
            ("CI running", "Waiting on #1567: development is red"),
            ("Needs you", "Waiting for your decision: which interface to use"),
        ):
            with self.subTest(phase=phase):
                self.live_card(phase=phase, step=step)
                live = roadmap.render()["issues"][0]["now"]
                self.assertEqual((live["stage"], live["status"], live["warning"]), (1, "CI failed", True))
                self.assertEqual(live["step"], step)

    def test_dot_agents_worker_uses_its_own_card_even_with_an_hr_relay_issue_at_the_same_number(self):
        self.prepare()
        card = issue(1, "Coding")
        card["issueType"] = None
        card["projectItems"]["nodes"][0].update(step={"text": "Updating the fleet roadmap."},
                                                      agent={"text": "coder gpt-6.2-sol medium"})
        self.poller.set("agent-issues", [card])
        data = roadmap.publish_board(self.poller, None)
        agent, = data["agentIssues"]
        self.assertEqual((agent["n"], agent["repo"], agent["now"]["step"]),
                         (1, "dot-agents", "Updating the fleet roadmap."))
        self.assertEqual(agent["now"]["who"], [{"role": "coder", "model": "gpt-6.2-sol", "host": "host unknown"}])
        self.assertIsNone(data["issues"][0]["now"])

    def test_roadmap_projects_live_workers_from_agent_and_stage(self):
        self.warm()
        self.live_card(phase="Reviewing", agent="coder gpt-6.2-sol medium @a · reviewer claude/claude-opus-5-5/medium @b")
        sweep.SNAPSHOT.with_name("starts.sqlite").write_text("stale SQLite data")
        with patch.object(sweep, "runtime", side_effect=AssertionError("render called Orca")):
            live = roadmap.render()["issues"][0]["now"]
        self.assertEqual((live["stage"], live["status"], live["warning"]), (0, "Coding", False))
        self.assertEqual(live["who"], [
            {"role": "coder", "model": "gpt-6.2-sol", "host": "seat a"},
            {"role": "reviewer", "model": "claude-opus-5-5", "host": "seat b"},
        ])

    def block_ticket(self, *blockers):
        snap = json.loads(sweep.SNAPSHOT.read_text())
        snap["open"][0]["blockedBy"] = {"nodes": list(blockers), "totalCount": len(blockers)}
        sweep.SNAPSHOT.write_text(json.dumps(snap))

    def test_a_parked_ticket_keeps_its_review_stage(self):
        self.block_ticket({"number": 653, "state": "OPEN"}, {"number": 654, "state": "CLOSED"},
                          {"number": 655, "state": "OPEN"})
        self.heads = "green refs/heads/task/lane/1\n"
        self.runs({"head_branch": "task/lane/1", "head_sha": "green", "event": "push",
                   "path": ".github/workflows/development.yml", "status": "completed", "conclusion": "success"})
        self.full()
        self.live_card(phase="Merging", agent=None)
        live = roadmap.render()["issues"][0]["now"]
        self.assertEqual((live["stage"], live["status"], live["warning"]), (2, "Parked on #653, #655", False))

    def test_a_parked_ticket_with_failed_task_ci_still_warns(self):
        self.block_ticket({"number": 653, "state": "OPEN"})
        self.heads = "red refs/heads/task/lane/1\n"
        self.runs({"head_branch": "task/lane/1", "head_sha": "red", "event": "push",
                   "path": ".github/workflows/development.yml",
                   "status": "completed", "conclusion": "failure"})
        self.full()
        self.live_card(agent=None)
        live = roadmap.render()["issues"][0]["now"]
        self.assertEqual((live["stage"], live["status"], live["warning"]), (1, "Parked on #653 · CI failed", True))

    def test_a_parked_ticket_with_failed_pr_checks_has_no_merge_checkpoint_without_review(self):
        self.block_ticket({"number": 653, "state": "OPEN"})
        self.prs = {"devPrs": [{"n": 637, "head": "task/lane/1", "sha": "abcdef0", "checks": "failing", "issues": [1]}]}
        self.full()
        self.live_card(agent=None)
        live = roadmap.render()["issues"][0]["now"]
        self.assertEqual((live["stage"], live["status"], live["warning"]),
                         (1, "Parked on #653", False))

    def test_a_blocked_ticket_with_a_working_coder_still_shows_activity(self):
        self.block_ticket({"number": 653, "state": "OPEN"})
        self.warm()
        self.live_card()
        live = roadmap.render()["issues"][0]["now"]
        self.assertEqual((live["status"], live["warning"]), ("Coding", False))

    def test_exact_head_ci_selects_the_checkpoint_independent_of_card_phase(self):
        green = {"head_branch": "task/lane/1", "head_sha": "new", "event": "push",
                 "path": ".github/workflows/development.yml", "status": "completed", "conclusion": "success"}
        cases = (
            ("Fixing", green, "coder gpt-6.2-sol medium @a", (2, "Waiting for review request", False)),
            ("Fixing", dict(green, status="in_progress", conclusion=None), None, (1, "Waiting for CI", False)),
            ("Needs you", None, None, (1, "Waiting for CI", False)),
            ("Needs you", dict(green, conclusion="failure"), None, (1, "CI failed", True)),
            ("Reviewing", green, None, (2, "Waiting for review request", False)),
        )
        self.heads = "new refs/heads/task/lane/1\n"
        for phase, run, agent, expected in cases:
            with self.subTest(phase=phase, run=run):
                self.runs(*([run] if run else []))
                self.full()
                self.live_card(phase=phase, agent=agent)
                live = roadmap.render()["issues"][0]["now"]
                self.assertEqual((live["stage"], live["status"], live["warning"]), expected)

    def test_a_red_pr_without_task_ci_does_not_jump_to_merge(self):
        self.warm()
        state = json.loads(roadmap.STATE.read_text())
        state["pipeline"]["devPrs"] = [{"n": 637, "head": "task/other", "sha": "abcdef0", "checks": "failing", "issues": [2]}]
        roadmap.STATE.write_text(json.dumps(state))
        live = roadmap.render()["issues"][1]["now"]
        self.assertEqual((live["stage"], live["status"], live["who"]), (1, "Waiting for CI", []))

    def test_active_runs_lookup_includes_other_branches(self):
        root = f"repos/{github_poller.OWNER}/hr-relay/actions"
        run = {"id": 7, "head_branch": "task/example", "status": "queued"}
        path = f"{root}/runs?per_page=100&status=queued"
        self.replies[path] = R200.format(tag="active", body=json.dumps({"workflow_runs": [run]}))
        query = {"repo": "hr-relay", "status": "queued"}
        with self.assertRaisesRegex(ValueError, "provide only a queued or in_progress status"):
            self.poller.read("runs", dict(query, status="completed"))
        with self.assertRaisesRegex(ValueError, "provide only a queued or in_progress status"):
            self.poller.read("runs", dict(query, page="2"))
        self.assertIsNone(self.poller.read("runs", query)["data"])
        self.poller.poll_details()
        response = self.poller.read("runs", query)
        self.assertFalse(response["stale"])
        self.assertEqual([(row["id"], row["head_branch"]) for row in response["data"]], [(7, "task/example")])

    def test_full_run_admission_resolves_across_sweep_intervals_from_a_cold_cache(self):
        sha = "a" * 40
        root = f"repos/{github_poller.OWNER}/hr-relay/actions"
        jobs_path = f"{root}/runs/17/attempts/1/jobs?per_page=100"
        run = {"id": 17, "run_attempt": 1, "head_sha": sha, "status": "completed",
               "event": "workflow_dispatch", "conclusion": "success"}
        self.replies.update({
            f"{root}/workflows/full.yml/runs?branch=development&per_page=100": R200.format(
                tag="runs", body=json.dumps({"workflow_runs": [run]})),
            jobs_path: R200.format(
                tag="jobs", body=json.dumps({"jobs": [{"name": "full", "conclusion": "success"}]})),
        })
        with roadmap.make_server(sweep.SNAPSHOT.parent, "127.0.0.1", 0, self.poller) as server:
            url = f"http://127.0.0.1:{server.server_port}/full-run-admission"
            serving = Thread(target=server.serve_forever, daemon=True)
            serving.start()
            try:
                for expected_requests in (0, 1, 3):
                    self.poller.set("heads", {"hr-relay": {"development": sha}})
                    with urlopen(url, timeout=5) as response:
                        result = json.load(response)
                    self.assertFalse(result["stale"])
                    self.assertEqual(len(self.sent), expected_requests)
                    if expected_requests < 3:
                        self.assertIsNone(result["data"])
                        self.now += 180
                        self.poller.poll_details()
                self.assertIn("already passed its full run 17", result["data"]["reason"])
                self.now += 15
                self.poller.poll_details()
                self.assertNotIn(jobs_path, self.poller.demand)
                self.assertEqual(sum(call[-1] == jobs_path for call in self.sent), 1)
            finally:
                server.shutdown()
                serving.join(5)

    def test_run_lookup_by_id_and_attempt_reads_the_requested_attempt(self):
        root = f"repos/{github_poller.OWNER}/hr-relay/actions"
        path = f"{root}/runs/17/attempts/1"
        self.replies[path] = R200.format(tag="first", body=json.dumps(
            {"id": 17, "run_attempt": 1, "conclusion": "failure"}))
        query = {"repo": "hr-relay", "id": "17", "attempt": "1"}
        with self.assertRaisesRegex(ValueError, "run attempt must be decimal"):
            self.poller.read("runs", dict(query, attempt="latest"))
        self.assertIsNone(self.poller.read("runs", query)["data"])
        self.poller.poll_details()
        data = self.poller.read("runs", query)["data"]
        self.assertEqual((data["id"], data["run_attempt"], data["conclusion"]), (17, 1, "failure"))

    def test_task_ci_uses_only_the_pushed_head_from_the_latest_poll(self):
        self.heads = "new refs/heads/task/lane/1\n"
        run = {"head_branch": "task/lane/1", "head_sha": "old", "event": "push", "path": ".github/workflows/development.yml",
               "status": "completed", "conclusion": "success"}
        self.runs(run)
        self.full()
        self.live_card(phase="Reviewing", agent=None)
        live = roadmap.render()["issues"][0]["now"]
        self.assertEqual((live["stage"], live["status"]), (1, "Waiting for CI"))
        self.runs(dict(run, head_sha="new", conclusion="failure"), run)
        self.assertEqual(roadmap.render()["issues"][0]["now"], live)
        live = self.full()["issues"][0]["now"]
        self.assertEqual((live["stage"], live["status"], live["warning"]), (1, "CI failed", True))
        self.assertEqual(roadmap.render()["issues"][0]["now"], live)

    def test_a_close_time_edit_reaches_the_cached_closed_card(self):
        snap = json.loads(sweep.SNAPSHOT.read_text())
        done = dict(issue(3, "Reviewing"), state="CLOSED", stateReason="COMPLETED")
        sweep.SNAPSHOT.write_text(json.dumps({**snap, "closed": [done]}))
        self.warm()
        self.edit("f_stage", "--clear", item="item3")
        rows = {r["n"]: r for r in roadmap.render()["issues"]}
        self.assertEqual((rows[3]["agent"], self.reads), (None, []))
        self.assertGreater(json.loads(sweep.SNAPSHOT.read_text())["fetched"], 0)

    def test_an_edit_the_snapshot_cannot_place_marks_it_stale(self):
        self.edit("f_stage", "--single-select-option-id", "o_coding", item="elsewhere")
        self.assertEqual(json.loads(sweep.SNAPSHOT.read_text())["fetched"], 0)
        sweep.SNAPSHOT.write_text(json.dumps({**json.loads(sweep.SNAPSHOT.read_text()), "fetched": 1}))
        self.edit("f_unknown", "--text", "x")
        self.assertEqual(json.loads(sweep.SNAPSHOT.read_text())["fetched"], 0)

    def test_failed_poll_keeps_the_last_published_data(self):
        self.full()
        directory = sweep.SNAPSHOT.parent
        roadmap.render(directory)
        saved = (directory / "data.json").read_bytes()
        self.replies[RUNS["hr-relay"]] = "HTTP/2.0 403 Forbidden\r\n\r\n"
        previous = self.poller.pages["hr-relay"]
        with self.assertRaisesRegex(github_poller.Unavailable, "GitHub REST request returned 403"):
            self.poller.poll_runs()
        self.assertEqual(self.poller.pages["hr-relay"], previous)
        self.assertEqual((directory / "data.json").read_bytes(), saved)

    def test_board_publishes_even_when_pipeline_fails_from_startup(self):
        self.prepare()
        self.poller.poll_runs()
        del self.replies[f"repos/{roadmap.REPO}/releases?per_page=1"]
        with self.assertRaises(ValueError):
            roadmap.pipeline(self.poller)
        status = {"lastRun": SINCE, "errors": []}
        sweep.SNAPSHOT.with_name("tick.json").write_text(json.dumps(status))
        directory = sweep.SNAPSHOT.parent
        self.live_card()
        roadmap.publish_board(self.poller, directory)
        data = json.loads((directory / "data.json").read_text())
        self.assertIsNotNone(data["githubFetchedAt"])
        self.assertEqual(data["issues"][0]["now"]["status"], "Coding")
        self.assertEqual(data["tick"], status)

        self.poller.pages["hr-relay"] = github_poller.Sample([], self.poller.clock() - 61)
        data = roadmap.publish_board(self.poller, directory)
        self.assertEqual(data["issues"][0]["now"]["status"], "Coding")
        self.assertEqual(data["tick"], status)
        self.assertTrue(self.poller.status()["sources"]["runs:hr-relay"]["stale"])

    def test_polling_reuses_etags_and_local_renders_keep_the_github_timestamp(self):
        full = {"head_branch": "development", "event": "workflow_dispatch", "status": "in_progress",
                "conclusion": None, "created_at": SINCE, "head_sha": "abc", "html_url": "https://example.com/run",
                "path": ".github/workflows/full.yml"}
        self.runs(dict(full, event="push", head_sha="other"), full)
        self.prs["devPrs"] = [{"n": 7, "head": "task/example", "issues": [], "checks": "running"}]
        self.prepare()
        self.poller.poll_runs()
        self.poller.set("pipeline", roadmap.pipeline(self.poller))
        roadmap.publish_board(self.poller, None)
        self.sent.clear()
        self.replies.clear()
        self.now += 30
        self.poller.poll_runs()
        self.poller.set("pipeline", roadmap.pipeline(self.poller))
        self.poller.set("prs", {**self.prs, "devPrs": [dict(self.prs["devPrs"][0], checks="failing")]})
        second = roadmap.publish_board(self.poller, None)
        self.assertEqual(len(self.sent), 7)
        self.assertTrue(all("-H" in argv for argv in self.sent))
        self.assertEqual(second["pipeline"]["release"], {"tagName": "v1", "publishedAt": SINCE})
        self.assertEqual(second["pipeline"]["mergedSinceRelease"], 7)
        self.assertEqual(second["pipeline"]["devPrs"][0]["checks"], "failing")
        self.assertEqual(second["milestones"], ["Staging cut"])
        self.assertEqual(roadmap.render()["githubFetchedAt"], second["githubFetchedAt"])

    def test_full_run_is_the_newest_run_whose_full_job_ran(self):
        # Operator 2026-11-30: a run whose `decide` job skipped tested nothing, so it never replaces the last result.
        root = f"repos/{github_poller.OWNER}/hr-relay/actions"
        history = []

        def run(i, sha, full):
            history.insert(0, {"id": i, "run_attempt": 1, "head_branch": "development", "event": "workflow_dispatch",
                               "status": "completed", "conclusion": "success", "created_at": f"2026-11-30T1{i}:00:00Z",
                               "head_sha": sha, "html_url": f"https://example.com/{i}", "path": ".github/workflows/full.yml"})
            self.replies[f"{root}/workflows/full.yml/runs?branch=development&per_page=100"] = R200.format(
                tag=f"full{i}", body=json.dumps({"workflow_runs": history}))
            jobs = [{"name": "decide", "conclusion": "success"}, {"name": "full", "conclusion": full}]
            self.replies[f"{root}/runs/{i}/attempts/1/jobs?per_page=100"] = R200.format(
                tag=f"jobs{i}", body=json.dumps({"jobs": jobs}))

        def full_run():
            for _ in range(3):
                roadmap.publish_board(self.poller, None)
                self.now += 15
                self.poller.poll_details()
            found = roadmap.publish_board(self.poller, None)["pipeline"]["fullRun"]
            return found and (found["headSha"], found["conclusion"])

        self.prepare()
        run(1, "green", "success")
        run(2, "later", "skipped")
        self.assertEqual(full_run(), ("green", "success"))  # skipped after green
        run(3, "red", "failure")  # the workflow reports success; the full job failed
        run(4, "later", "skipped")
        run(5, "later", "skipped")
        self.assertEqual(full_run(), ("red", "failure"))  # skipped after red
        run(6, "fixed", "success")
        self.assertEqual(full_run(), ("fixed", "success"))

    def test_ten_readers_share_one_request_and_the_server_refuses_writes(self):
        sha = "a" * 40
        self.runs({"id": 1, "head_sha": sha, "head_branch": "task/lane/1", "status": "in_progress"})
        self.prepare()
        self.poller.poll_runs()
        with roadmap.make_server(sweep.SNAPSHOT.parent, "127.0.0.1", 0, self.poller) as server:
            base = f"http://127.0.0.1:{server.server_port}"
            serving = Thread(target=server.serve_forever, daemon=True)
            serving.start()
            try:
                for _ in range(10):
                    with urlopen(f"{base}/runs?repo=hr-relay&sha={sha}", timeout=5) as response:
                        result = json.load(response)
                    self.assertFalse(result["stale"])
                    self.assertEqual(result["data"][0]["head_sha"], sha)
                with self.assertRaises(HTTPError) as error:
                    urlopen(Request(base + "/refresh", method="POST"), timeout=5)
                self.assertEqual(error.exception.code, 501)
                error.exception.close()
            finally:
                server.shutdown()
                serving.join(5)
        self.assertEqual(sum(argv[-1] == RUNS["hr-relay"] for argv in self.sent), 1)

    def test_worker_reads_share_one_batched_pr_and_issue_refresh(self):
        pr_path = "/prs?repo=dot-agents&number=21"
        issue_path = "/issue?repo=dot-agents&number=12"
        comments = "/comments?repo=dot-agents&number=12&page=2"
        endpoint = "repos/julianthant/dot-agents/issues/12/comments?per_page=100&page=2"
        comment = {"id": 100, "body": "Review request: " + "a" * 40,
                   "html_url": "https://example.com/100", "author_association": "OWNER"}
        self.replies[endpoint] = R200.format(tag="comments", body=json.dumps([comment]))
        self.poller.set("agent-issues", [issue(12, "Reviewing")])
        closer = {"number": 21, "repository": {"nameWithOwner": "julianthant/dot-agents"}}
        observed = []

        def query(text, *, allow_missing):
            observed.append(text)
            self.assertTrue(allow_missing)
            self.assertIn("pullRequest(number:21)", text)
            self.assertIn("isRequired(pullRequestNumber:21)", text)
            self.assertIn("issue(number:12)", text)
            checks = {"pageInfo": {"hasNextPage": False}, "nodes": [
                {"name": "required", "state": "FAILURE", "required": True, "url": "https://example.com/1"},
                {"name": "optional", "conclusion": "FAILURE", "required": False, "url": "https://example.com/2"},
                {"name": "pending", "conclusion": None, "required": True, "url": None},
            ]}
            merged = len(observed) > 1
            pr = {"state": "MERGED" if merged else "OPEN", "headRefOid": "a" * 40,
                  "mergeStateStatus": "UNKNOWN" if merged else "BLOCKED",
                  "autoMergeRequest": None if merged else {"enabledAt": SINCE},
                  "mergeCommit": {"oid": "b" * 40} if merged else None,
                  "commits": {"nodes": [{"commit": {"statusCheckRollup": {"contexts": checks}}}]}}
            ticket = {"state": "CLOSED" if merged else "OPEN", "timelineItems": {"nodes": [{"closer": closer}]}}
            return {"item0": {"row": pr}, "item1": {"row": ticket}, "item2": {"row": None}}

        with roadmap.make_server(sweep.SNAPSHOT.parent, "127.0.0.1", 0, self.poller) as server:
            serving = Thread(target=server.serve_forever, daemon=True)
            serving.start()
            def get(path):
                with urlopen(f"http://127.0.0.1:{server.server_port}{path}", timeout=5) as response:
                    return json.load(response)
            try:
                for path in (pr_path, issue_path, "/prs?repo=hr-relay&number=999", comments):
                    self.assertEqual(get(path), {"data": None, "ageSeconds": None, "stale": True})
                self.assertEqual(get("/agent-issues?number=12")["data"]["number"], 12)
                self.assertEqual(self.sent, [])
                self.poller.poll_numbered(lambda keys: roadmap.numbered_details(query, keys))
                self.poller.poll_details()
                for _ in range(10):
                    result = get(pr_path)
                    self.assertFalse(result["stale"])
                    self.assertEqual(result["data"]["headRefOid"], "a" * 40)
                    self.assertEqual(result["data"]["state"], "OPEN")
                    self.assertTrue(result["data"]["requiredChecksComplete"])
                    self.assertEqual([(c["name"], c["outcome"]) for c in result["data"]["requiredChecks"]],
                                     [("required", "FAILURE"), ("pending", None)])
                self.assertEqual(get(issue_path)["data"], {"state": "OPEN", "closedByPullRequest": None})
                self.assertEqual(get(comments)["data"], [comment])
                self.assertEqual([argv[-1] for argv in self.sent], [endpoint])
                self.assertEqual(len(observed), 1)
                self.poller.poll_numbered(lambda keys: roadmap.numbered_details(query, keys))
                self.assertEqual(get(pr_path)["data"]["mergeCommit"], {"oid": "b" * 40})
                self.assertEqual(get(issue_path)["data"], {"state": "CLOSED", "closedByPullRequest": closer})
                self.now += github_poller.STALE_SECONDS + 1
                self.assertTrue(get(pr_path)["stale"])
                self.assertTrue(get("/agent-issues?number=12")["stale"])
                with self.assertRaises(HTTPError) as error:
                    get("/prs?repo=other&number=21")
                self.assertEqual(error.exception.code, 400)
                error.exception.close()
            finally:
                server.shutdown()
                serving.join(5)

    def test_older_run_is_refreshed_by_id_and_failed_jobs_are_shared(self):
        sha = "b" * 40
        run = {"id": 7, "head_sha": sha, "head_branch": "task/lane/7", "status": "in_progress"}
        self.runs(run)
        self.prepare()
        self.poller.poll_runs()
        self.runs()
        self.poller.poll_runs()
        query = {"repo": "hr-relay", "sha": sha}
        self.assertIsNone(self.poller.read("runs", query)["data"])
        path = "repos/julianthant/hr-relay/actions/runs/7"
        self.replies[path] = R200.format(tag="old", body=json.dumps(dict(run, status="completed", conclusion="failure")))
        self.poller.poll_details()
        self.assertEqual(self.poller.read("runs", query)["data"][0]["conclusion"], "failure")
        job_query = {"repo": "hr-relay", "id": "7", "attempt": "1"}
        self.assertIsNone(self.poller.read("jobs", job_query)["data"])
        job_path = f"{path}/attempts/1/jobs?per_page=100"
        self.replies[job_path] = R200.format(tag="jobs", body='{"jobs":[{"name":"Checks","conclusion":"failure"}]}')
        self.poller.poll_details()
        for _ in range(10):
            self.assertEqual(self.poller.read("jobs", job_query)["data"]["jobs"][0]["name"], "Checks")
        self.assertEqual(sum(argv[-1] == path for argv in self.sent), 1)
        self.assertEqual(sum(argv[-1] == job_path for argv in self.sent), 1)

    def test_failed_job_logs_span_pages_and_are_empty_for_a_green_attempt(self):
        root = "repos/julianthant/hr-relay/actions"
        path = f"{root}/runs/7/attempts/2/jobs?per_page=100"
        green_path = f"{root}/runs/7/attempts/1/jobs?per_page=100"
        green = [{"id": i, "conclusion": "success"} for i in range(1, 99)]
        failed = [
            {"id": 99, "name": "Checks", "conclusion": "failure", "html_url": "https://example.com/99"},
            {"id": 100, "name": "Build", "conclusion": "timed_out", "html_url": "https://example.com/100"},
            {"id": 101, "name": "Browser", "conclusion": "startup_failure", "html_url": "https://example.com/101"},
        ]
        for endpoint, jobs, total in (
            (path, green + failed[:2], 101),
            (f"{path}&page=2", failed[2:], 101),
            (green_path, green, len(green)),
        ):
            self.replies[endpoint] = R200.format(tag="jobs", body=json.dumps({"total_count": total, "jobs": jobs}))
        expected = []
        for job in failed:
            tail = [f"{job['name']} error"]
            self.replies[f"{root}/jobs/{job['id']}/logs"] = R200.format(tag="log", body=json.dumps(tail))
            expected.append({"job": job, "tail": tail})

        query = {"repo": "hr-relay", "id": "7", "attempt": "2"}
        green_query = dict(query, attempt="1")
        self.assertIsNone(roadmap.failed_job_log(self.poller, query)["data"])
        self.assertIsNone(roadmap.failed_job_log(self.poller, green_query)["data"])
        self.poller.poll_details()
        self.assertEqual(roadmap.failed_job_log(self.poller, green_query),
                         {"data": [], "ageSeconds": 0, "stale": False})
        self.assertIsNone(roadmap.failed_job_log(self.poller, query)["data"])
        self.poller.poll_details()
        self.assertIsNone(roadmap.failed_job_log(self.poller, query)["data"])
        self.now += 5
        self.poller.poll_details()
        self.assertEqual(roadmap.failed_job_log(self.poller, query),
                         {"data": expected, "ageSeconds": 5, "stale": False})

    def test_failed_job_log_keeps_early_failure_context_and_dedupes_tail_overlap(self):
        root = "repos/julianthant/hr-relay/actions"
        jobs = {"total_count": 1, "jobs": [{"id": 42, "conclusion": "failure"}]}
        self.replies[f"{root}/runs/7/attempts/1/jobs?per_page=100"] = R200.format(
            tag="jobs", body=json.dumps(jobs))
        lines = [f"Build output {i} {'x' * 100}" for i in range(400)]
        lines[99] = "\x1b[31mFAIL\x1b[39m source-size-ceilings.test.ts"
        lines[100] = "\x1b[31m\x1b[1mAssertionError\x1b[22m: source.ts is too large\x1b[39m"
        lines[110] = "\x1b[32mExpected\x1b[39m at most 400 lines"
        lines[120] = "source.ts \x1b[31mexceeds\x1b[39m the limit"
        lines[130] = "\x1b[31mError\x1b[39m: architecture check failed"
        lines[319] = "##[error]Architecture checks failed"
        self.replies[f"{root}/jobs/42/logs"] = R200.format(tag="log", body="\n".join(lines))
        rest = roadmap.RoadmapRest(clock=lambda: self.now, run=self.gh_api)
        poller = github_poller.Poller(clock=lambda: self.now, rest=rest)
        query = {"repo": "hr-relay", "id": "7", "attempt": "1"}

        roadmap.failed_job_log(poller, query)
        poller.poll_details()
        roadmap.failed_job_log(poller, query)
        poller.poll_details()

        result = roadmap.failed_job_log(poller, query)
        self.assertFalse(result["stale"])
        self.assertEqual(result["data"][0]["tail"],
                         lines[96:104] + lines[107:114] + lines[117:124] + lines[127:134] + lines[316:])

    def test_failed_job_log_caps_early_context_and_restores_the_clipped_line(self):
        path = "repos/julianthant/hr-relay/actions/jobs/42/logs"
        early = [f"FAIL check {i}" for i in range(250)]
        rest = roadmap.RoadmapRest(clock=lambda: self.now, run=self.gh_api)
        for last in ("\x1b[31mError\x1b[39m: " + "x" * 24_000, "Detail: " + "x" * 24_000):
            with self.subTest(prefix=last[:24]):
                self.replies[path] = R200.format(tag="log", body="\n".join(early + [last, "Done"]))
                status, _, body = rest.poll(path)
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body), early[-200:] + [last, "Done"])

    def test_failed_job_logs_flag_truncation_without_requesting_the_extra_tail(self):
        root = "repos/julianthant/hr-relay/actions"
        path = f"{root}/runs/7/attempts/1/jobs?per_page=100"
        green = [{"id": i, "conclusion": "success"} for i in range(1, 81)]
        failed = [{"id": i, "conclusion": "failure"} for i in range(81, 102)]
        self.replies[path] = R200.format(
            tag="jobs", body=json.dumps({"total_count": 101, "jobs": green + failed[:20]}))
        self.replies[f"{path}&page=2"] = R200.format(
            tag="jobs", body=json.dumps({"total_count": 101, "jobs": failed[20:]}))
        for job in failed[:20]:
            self.replies[f"{root}/jobs/{job['id']}/logs"] = R200.format(tag="log", body='["failed"]')

        query = {"repo": "hr-relay", "id": "7", "attempt": "1"}
        self.assertIsNone(roadmap.failed_job_log(self.poller, query)["data"])
        self.poller.poll_details()
        self.assertIsNone(roadmap.failed_job_log(self.poller, query)["data"])
        self.poller.poll_details()
        result = roadmap.failed_job_log(self.poller, query)
        self.assertEqual([entry["job"]["id"] for entry in result["data"]], list(range(81, 101)))
        self.assertTrue(result["truncated"])
        self.assertFalse(result["stale"])
        self.assertNotIn(f"{root}/jobs/101/logs", self.poller.demand)

    def test_twenty_due_job_lookups_are_refreshed_in_one_pass(self):
        now = time.time()
        self.poller.clock = lambda: now
        queries = [{"repo": "hr-relay", "id": str(i), "attempt": "2"} for i in range(1, 21)]
        for query in queries:
            path = f"repos/julianthant/hr-relay/actions/runs/{query['id']}/attempts/2/jobs?per_page=100"
            self.replies[path] = R200.format(tag=query["id"], body='{"jobs":[]}')
            self.assertIsNone(self.poller.read("jobs", query)["data"])
        for _ in range(4):
            self.poller.poll_details()
            for query in queries:
                answer = self.poller.read("jobs", query)
                self.assertEqual(answer["data"], {"jobs": []})
                self.assertFalse(answer["stale"])
            now += 30
        self.assertEqual(len(self.sent), 80)

    def test_budget_slowdown_floor_and_304(self):
        clock = [100]
        rest = github_poller.Rest(clock=lambda: clock[0])
        before = len(self.sent)
        for remaining, slow in ((1500, 1), (999, 2), (499, 4), (249, 8), (100, 8)):
            self.replies["endpoint"] = (f"HTTP/2.0 304 Not Modified\r\nX-Ratelimit-Remaining: {remaining}\r\n"
                                        "X-Ratelimit-Reset: 200\r\n\r\n")
            self.assertEqual(rest.poll("endpoint", '"tag"'), (304, '"tag"', ""))
            self.assertEqual(rest.slowdown(), slow)
        with self.assertRaises(github_poller.Unavailable):
            rest.poll("endpoint")
        self.assertEqual((len(self.sent) - before, rest.budget()["limitedUntil"]), (5, 200))
        self.assertEqual(rest.budget()["notModifiedLastHour"], 5)
        clock[0] = 3701
        self.assertEqual((rest.budget()["callsLastHour"], rest.slowdown()), (0, 1))

    def test_graphql_tracks_real_points_and_reserves_quota_for_writes(self):
        now = 100
        sent = []

        def upstream(argv, **kw):
            sent.append(argv)
            body = json.dumps({"data": {"thing": 1, "rateLimit": {"cost": 4}}})
            return subprocess.CompletedProcess(argv, 0, f"HTTP/2 200 OK\nX-RateLimit-Resource: graphql\n"
                f"X-RateLimit-Remaining: {999 if len(sent) == 1 else 100}\nX-RateLimit-Reset: 200\n\n{body}", "")

        graphql = github_poller.GraphQL(clock=lambda: now, run=upstream)
        self.assertEqual(graphql.query("query { thing }")["thing"], 1)
        self.assertIn("rateLimit { cost }", sent[0][-1])
        self.assertEqual(graphql.slowdown(), 2)
        graphql.query("query { thing }")
        with self.assertRaises(github_poller.Unavailable):
            graphql.query("query { thing }")
        self.assertEqual((len(sent), graphql.budget()["pointsLastHour"], graphql.budget()["limitedUntil"]), (2, 8, 200))
        now = 200
        self.assertEqual(graphql.slowdown(), 1)

    def test_graphql_schedule_keeps_sweep_reads_fresh_for_two_hours(self):
        """schedule_graphql's jobs on the test clock at two seconds per GitHub request, 400 open and 400 closed issues,
        an uneven spend history and, at 1,000 s, a burst of 400 recently updated closed issues. The third closed-rebuild
        page times out after ten seconds. PR and Project reads run between the issue refresh's pages, as the poller's
        threads do."""
        start = int(self.now)
        self.now = start
        opened = [issue(n, None) for n in range(1, 401)]
        closed = [dict(issue(n, None), state="CLOSED") for n in range(401, 801)]
        agents = [issue(1, "Coding")]
        stamp = lambda at: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))
        # The closed rebuild is due at once, while the burst still fills the window.
        snap = {"fetched": start, "read": start, "closed_full": start - 600, "open": opened, "closed": closed}
        sweep.SNAPSHOT.write_text(json.dumps(snap))
        self.poller.samples["issues"] = github_poller.Sample(snap, start)
        self.poller.set("project", {"id": "proj", "fields": FIELDS})
        jobs, running, rebuild = [], [], []

        def advance(until):
            while self.now < until:
                self.now += 1
                if self.now == start + 1000:
                    for row in closed:
                        row["updatedAt"] = stamp(self.now)
                status = self.poller.status()
                for source in ("issues", "project"):
                    self.assertLess(status["sources"][source]["ageSeconds"], 50, (source, self.now - start))
                if self.now - start >= 3600:
                    self.assertLess(status["graphql"]["pointsLastHour"], 1500, self.now - start)

        def upstream(argv, **_):
            query = next(arg for arg in argv if arg.startswith("query="))
            options = dict(arg.split("=", 1) for arg in argv if "=" in arg and not arg.startswith("query="))
            connections = 0
            data = {}
            if match := re.search(r"issues\(first:(\d+)", query):
                if options["states"] == "CLOSED" and "since" not in options:
                    rebuild.append(options.get("endCursor"))
                    if len(rebuild) == 3:
                        advance(self.now + 10)
                        raise subprocess.TimeoutExpired(argv, 10)
                size = int(match[1])
                rows = (agents if 'name:"dot-agents"' in query else opened if options["states"] == "OPEN" else
                        sorted((row for row in closed if row["updatedAt"] >= options.get("since", "")),
                               key=lambda row: row["updatedAt"], reverse=True))
                begin = int(options.get("endCursor", 0))
                end = begin + size
                data["repository"] = {"issues": {"nodes": rows[begin:end], "pageInfo": {
                    "hasNextPage": end < len(rows), "endCursor": str(end)}}}
                connections += 1 + 4 * size
            if "pullRequests(" in query:
                data.update(relay={"dev": {"nodes": []}, "staging": {"nodes": []}}, agents={"task": {"nodes": []}})
                connections += sum(1 + 4 * int(size) for size in re.findall(r"pullRequests\(first: (\d+)", query))
            if "projectV2(" in query:
                data["user"] = {"projectV2": {"id": "proj", "fields": {"nodes": list(FIELDS.values())}}}
                connections += 1
            # GitHub's charge, matching the measured 1 point per 37-row page, 4 per PR query and 1 per Project query.
            data["rateLimit"] = {"cost": max(1, (connections + 50) // 100)}
            advance(self.now + 2)
            return subprocess.CompletedProcess(argv, 0, 'HTTP/2 200 OK\n\n' + json.dumps({"data": data}), "")

        graphql = self.poller.graphql = github_poller.GraphQL(clock=lambda: self.now, run=upstream)
        # Uneven history: a 2,000-point burst 50 minutes ago and 400 points spread over the hour.
        graphql.calls.extend([(start - 3000, 200, 2000)] + [(start - 3600 + 9 * (k + 1), 200, 2) for k in range(200)])
        query = graphql.query

        def run(job):
            running.append(job)
            began = self.now
            try:
                job["operation"]()
                ok = True
            except github_poller.Unavailable:
                ok = False
            running.pop()
            every = job["interval"] * (job["budget"].slowdown() if job["budget"] else 1)
            job["log"].append((began - start, ok, every))
            job["due"] = began + max(every, self.now - began)

        def interleaved(*args, **options):
            try:
                return query(*args, **options)
            finally:
                if running == [issues]:
                    for job in (prs, project):
                        if job["due"] <= self.now:
                            run(job)

        graphql.query = interleaved
        self.poller.schedule = lambda stop, interval, operation, budget=None: jobs.append(
            {"due": start, "interval": interval, "operation": operation, "budget": budget, "log": []})
        roadmap.schedule_graphql(self.poller, None)
        prs, project, issues, numbered = jobs
        self.assertEqual((project["budget"], issues["budget"]), (None, None))
        with (patch.object(sweep.time, "time", side_effect=lambda: self.now),
              patch.object(roadmap, "pull_requests", REAL_PULL_REQUESTS)):
            while self.now < start + 7200:
                job = min(jobs, key=lambda job: job["due"])
                advance(job["due"])
                run(job)
        # Required reads never fail; PR reads pause and slow while the burst is in the window, then recover.
        self.assertTrue(all(ok for _, ok, _ in project["log"] + issues["log"]))
        self.assertFalse(prs["log"][0][1])
        self.assertGreater(prs["log"][0][2], roadmap.PRS_INTERVAL)
        self.assertEqual(prs["log"][-1][1:], (True, roadmap.PRS_INTERVAL))
        snap = self.poller.samples["issues"].data
        self.assertEqual((len(snap["open"]), len(snap["closed"])), (400, 400))
        self.assertEqual({row["updatedAt"] for row in snap["closed"]}, {stamp(start + 1000)})
        self.assertNotIn("closed_delta", snap)
        self.assertEqual(rebuild[:4], [None, "37", "74", "74"])
        self.assertEqual(self.poller.samples["agent-issues"].data, agents)

    def test_project_read_is_not_held_behind_a_timed_out_pr_read(self):
        waiting, release, failures = Event(), Event(), []

        def upstream(argv, **_):
            if "pullRequests(" in next(arg for arg in argv if arg.startswith("query=")):
                waiting.set()
                release.wait(5)
                self.now += 10
                raise subprocess.TimeoutExpired(argv, 10)
            data = {"user": {"projectV2": {"id": "proj", "fields": {"nodes": list(FIELDS.values())}}},
                    "rateLimit": {"cost": 1}}
            return subprocess.CompletedProcess(argv, 0, 'HTTP/2 200 OK\n\n' + json.dumps({"data": data}), "")

        def prs():
            try:
                REAL_PULL_REQUESTS(self.poller.graphql.query)
            except subprocess.TimeoutExpired as e:
                failures.append(e)

        self.poller.graphql = github_poller.GraphQL(clock=lambda: self.now, run=upstream)
        self.poller.samples["project"] = github_poller.Sample({"id": "proj", "fields": FIELDS}, self.now - 44)
        reading = Thread(target=prs)
        reading.start()
        try:
            self.assertTrue(waiting.wait(5))
            # The Project read comes due while the PR read is still waiting on GitHub, and publishes at once.
            roadmap.poll_project(self.poller)
            self.assertEqual(self.poller.status()["sources"]["project"]["ageSeconds"], 0)
        finally:
            release.set()
            reading.join(5)
        self.assertEqual(len(failures), 1)
        self.assertEqual(self.poller.status()["sources"]["project"]["ageSeconds"], 10)
        self.assertEqual(self.poller.graphql.budget()["callsLastHour"], 2)

    def test_issue_refresh_publishes_before_the_optional_rebuild(self):
        published = self.now
        seen = []

        def rebuild(query):
            # A rebuild page that times out: the clock moves on and nothing is rebuilt.
            seen.append(self.poller.samples["issues"].at)
            self.now += 10

        with (patch.object(sweep, "refresh_snapshot", return_value={"fetched": published, "open": [], "closed": []}),
              patch.object(sweep, "issue_nodes", return_value=[]),
              patch.object(sweep, "rebuild_closed", side_effect=rebuild)):
            roadmap.poll_issues(self.poller)
        self.assertEqual(seen, [published])
        self.assertEqual(self.poller.samples["issues"].at, published)

    def test_invalidated_issue_snapshot_has_no_fresh_timestamp(self):
        sweep.stale_snapshot()
        with roadmap.make_server(sweep.SNAPSHOT.parent, "127.0.0.1", 0, self.poller) as server:
            serving = Thread(target=server.serve_forever, daemon=True)
            serving.start()
            try:
                with urlopen(f"http://127.0.0.1:{server.server_port}/issues?number=1", timeout=5) as response:
                    answer = json.load(response)
                self.assertEqual(answer["data"]["number"], 1)
                self.assertTrue(answer["stale"])
                self.assertIsNone(answer["ageSeconds"])
            finally:
                server.shutdown()
                serving.join(5)

    def test_rolling_caps_apply_even_when_github_has_quota(self):
        rest = github_poller.Rest(clock=lambda: 100)
        rest.hourly_limit = 2
        self.replies["endpoint"] = R200.format(tag="a", body="{}")
        for _ in range(2):
            rest.poll("endpoint")
        with self.assertRaises(github_poller.Unavailable):
            rest.poll("endpoint")
        self.assertEqual((len(self.sent), rest.budget()["pointsLastHour"]), (2, 2))

        graphql = github_poller.GraphQL(clock=lambda: 100, run=lambda argv, **_: subprocess.CompletedProcess(
            argv, 0, 'HTTP/2 200 OK\n\n{"data":{"rateLimit":{"cost":4}}}', ""))
        graphql.hourly_limit = 14
        for _ in range(2):
            graphql.query("query { thing }")
        with self.assertRaises(github_poller.Unavailable):
            graphql.query("query { thing }")
        self.assertEqual((graphql.budget()["callsLastHour"], graphql.budget()["pointsLastHour"]), (2, 8))

    def test_twice_slower_run_polls_stay_fresh_without_dot_agents_waiters(self):
        self.prepare()
        start = self.now
        for endpoint in RUNS.values():
            response = self.replies[endpoint].replace("\r\n\r\n", "\r\nX-RateLimit-Remaining: 999\r\n"
                                                      f"X-RateLimit-Reset: {int(start) + 3600}\r\n\r\n")
            self.replies[endpoint] = response
        for elapsed in range(0, 120, 10):
            self.now = start + elapsed
            self.poller.poll_runs()
            self.assertEqual(self.poller.rest.slowdown(), 2)
            # Read just before the next scheduled pass, when both pages are oldest.
            self.now = start + elapsed + 9
            status = self.poller.status()["sources"]
            self.assertFalse(status["runs:hr-relay"]["stale"])
            self.assertFalse(status["runs:dot-agents"]["stale"])
        self.assertEqual([sum(argv[-1] == endpoint for argv in self.sent) for endpoint in RUNS.values()], [12, 3])

    def test_virtual_heavy_ci_hour_counts_every_poll_as_http_200(self):
        now = 1_000
        start = now
        counts = {}
        waiters = {(repo, f"{i + 10:040x}") for repo in github_poller.REPOS for i in range(5)}

        def upstream(argv, **_):
            path = argv[-1]
            counts[path] = counts.get(path, 0) + 1
            repo = next((repo for repo, url in RUNS.items() if url == path), None)
            if repo:
                tag = f"{repo}-{now}"
                payload = {"workflow_runs": [{"id": i, "head_sha": sha, "status": "in_progress"}
                                             for i, (name, sha) in enumerate(sorted(waiters), 1) if name == repo]}
            else:
                tag = "release"
                name = path.split("/", 3)[-1]
                payload = ({"total_count": 7} if path == SEARCH else
                           [] if name == "releases?per_page=1" else
                           {"commit": {"committer": {"date": SINCE}}} if name == "commits/main" else REST[name])
            return subprocess.CompletedProcess(argv, 0, R200.format(tag=tag, body=json.dumps(payload)), "")

        poller = github_poller.Poller(clock=lambda: now, rest=github_poller.Rest(clock=lambda: now, run=upstream))
        for elapsed in range(0, 3600, 5):
            now = start + elapsed
            poller.poll_runs()
            poller.poll_details()
            if elapsed % 120 == 0:
                roadmap.pipeline(poller)
            for repo, sha in waiters:
                answer = poller.read("runs", {"repo": repo, "sha": sha, "waiting": "1"})
                self.assertFalse(answer["stale"])
                self.assertEqual(answer["data"][0]["head_sha"], sha)
        self.assertEqual([counts[endpoint] for endpoint in RUNS.values()], [720, 720])
        self.assertEqual(sum(counts.values()) - 1440, 180)
        status = poller.status()
        self.assertEqual((status["callsLastHour"], status["pointsLastHour"], status["notModifiedLastHour"]), (1620, 1620, 0))
        print("Heavy CI fixture, 10 waiting workers over 1 virtual hour: 1620 REST GETs, all HTTP 200.")

    def test_ci_wait_fails_closed_on_stale_and_unreachable(self):
        scripts = Path(sweep.__file__).parent
        install = sweep.SNAPSHOT.parent / "wsl"
        install.mkdir()
        for filename in ("ci-wait", "github_poller.py"):
            copy2(scripts / filename, install / filename)
        script = install / "ci-wait"
        command = [sys.executable, script, "--repo", "hr-relay", "a" * 40]

        def wait(url):
            with subprocess.Popen(command, text=True, stderr=subprocess.PIPE,
                                  env={**os.environ, "ROADMAP_URL": url}) as process:
                _, stderr = process.communicate(timeout=10)
                self.assertNotEqual(process.returncode, 0)
                return stderr

        with roadmap.make_server(sweep.SNAPSHOT.parent, "127.0.0.1", 0, self.poller) as server:
            base = f"http://127.0.0.1:{server.server_port}"
            self.poller.pages["hr-relay"] = github_poller.Sample([], time.time() - 61)
            serving = Thread(target=server.serve_forever, daemon=True)
            serving.start()
            try:
                self.assertIn("runs data is stale", wait(base))
            finally:
                server.shutdown()
                serving.join(5)
        self.assertIn("roadmap server unavailable", wait(base))

    def test_ci_wait_refuses_a_ref_from_another_checkout(self):
        script = Path(sweep.__file__).with_name("ci-wait")
        with TemporaryDirectory() as checkout:
            def run(argv, **env):  # setUp patches subprocess.run
                with subprocess.Popen(argv, cwd=checkout, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      env={**os.environ, **env}) as process:
                    out, err = process.communicate(timeout=10)
                    return process.returncode, out, err

            def git(*args):
                code, out, err = run(["git", *args])
                self.assertEqual(code, 0, err)
                return out
            git("init", "-q")
            git("remote", "add", "origin", f"https://github.com/{github_poller.OWNER}/hr-relay.git")
            git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "--allow-empty", "-m", "c")

            def wait(ref):
                code, _, err = run([sys.executable, script, ref], ROADMAP_URL="http://127.0.0.1:9")
                return code, err

            code, stderr = wait("b" * 40)
            self.assertEqual(code, 2, stderr)
            self.assertIn("is not in this hr-relay checkout", stderr)
            code, stderr = wait(git("rev-parse", "HEAD").strip())
            self.assertEqual(code, 2, stderr)
            self.assertIn("roadmap server unavailable", stderr)

    def test_a_nonrequired_failing_check_does_not_mark_the_pr_failing(self):
        pr = {"number": 1, "title": "PR", "headRefName": "task/lane/a", "headRefOid": "sha", "autoMergeRequest": None,
              "isDraft": False, "updatedAt": SINCE, "closingIssuesReferences": {"nodes": []},
              "baseRef": {"refUpdateRule": {"requiredStatusCheckContexts": ["tests"]}},
              "commits": {"nodes": [{"commit": {"statusCheckRollup": {"contexts": {"nodes": [
                  {"name": "tests", "conclusion": "SUCCESS"},
                  {"name": "GitGuardian Security Checks", "conclusion": "FAILURE"}]}}}}]}}
        graph = {"relay": {"dev": {"nodes": [pr]}, "staging": {"nodes": []}}, "agents": {"task": {"nodes": []}}}
        with patch.object(roadmap, "pull_requests", REAL_PULL_REQUESTS), patch.object(roadmap, "github_query", return_value=graph):
            self.assertEqual(roadmap.pull_requests()["devPrs"][0]["checks"], "green")
            pr["baseRef"]["refUpdateRule"]["requiredStatusCheckContexts"] = []
            self.assertEqual(roadmap.pull_requests()["devPrs"][0]["checks"], "green")
            pr["commits"]["nodes"][0]["commit"]["statusCheckRollup"]["contexts"]["nodes"][0]["conclusion"] = "FAILURE"
            self.assertEqual(roadmap.pull_requests()["devPrs"][0]["checks"], "failing")

    def test_ci_wait_reports_an_unlisted_run_then_uses_the_requested_attempt(self):
        spec = spec_from_loader("ci_wait", SourceFileLoader("ci_wait", str(Path(sweep.__file__).with_name("ci-wait"))))
        client = module_from_spec(spec)
        spec.loader.exec_module(client)
        sha = "a" * 40
        for repo, workflow, event, conclusion in (("hr-relay", "development.yml", "push", "success"),
                ("dot-agents", "tests.yml", "pull_request", "cancelled")):
            with self.subTest(repo=repo):
                now = 0
                calls = []
                output = StringIO()
                wrong_event = "pull_request" if event == "push" else "push"
                old = {"head_sha": sha, "path": workflow, "event": event, "status": "completed",
                       "conclusion": "success", "id": 1, "run_attempt": 1, "html_url": "old"}
                target = dict(old, id=2, run_attempt=2, conclusion=conclusion, html_url="current")

                def read(source, **query):
                    calls.append((source, query))
                    if source == "jobs":
                        return {"jobs": [{"name": "Checks", "conclusion": "cancelled"}]}
                    if now <= 180:
                        return [dict(target, event=wrong_event)]
                    self.assertIn("no " + event + " run listed after 3 minutes", output.getvalue())
                    return [dict(target, event=wrong_event, id=3), old, target]

                def sleep(seconds):
                    nonlocal now
                    now += seconds

                with (patch.object(client, "read", side_effect=read), patch.object(client, "sleep", sleep),
                      patch.object(client, "monotonic", lambda: now), redirect_stdout(output), redirect_stderr(output)):
                    self.assertEqual(client.wait(repo, sha), int(conclusion != "success"))
                self.assertIn(f"{sha} {conclusion} current", output.getvalue())
                self.assertEqual(output.getvalue().count("after 3 minutes"), 1)
                self.assertEqual(calls[0], ("runs", {"repo": repo, "sha": sha, "event": event,
                                                    "workflow": workflow, "waiting": "1"}))
                self.assertEqual([query for source, query in calls if source == "jobs"],
                                 [] if conclusion == "success" else [{"repo": repo, "id": 2, "attempt": 2}])

    def test_ci_wait_accepts_issue_without_renewing_a_lease(self):
        spec = spec_from_loader("ci_wait", SourceFileLoader("ci_wait", str(Path(sweep.__file__).with_name("ci-wait"))))
        client = module_from_spec(spec)
        spec.loader.exec_module(client)
        now = 0
        sha = "a" * 40

        def read(source, **query):
            self.assertEqual(source, "runs")
            if now > 1200:
                return [{"head_sha": sha, "path": "tests.yml", "event": "pull_request", "status": "completed",
                         "conclusion": "success", "id": 1, "html_url": "current"}]
            return []

        def sleep(seconds):
            nonlocal now
            now += seconds

        with (patch.object(client, "read", side_effect=read), patch.object(client, "sleep", sleep),
              patch.object(client, "monotonic", lambda: now),
              patch.object(client, "lease_writer", side_effect=AssertionError("Project heartbeat"), create=True) as lease,
              patch.object(sys, "argv", ["ci-wait", sha, "--repo", "dot-agents", "--issue", "66"]),
              redirect_stdout(StringIO()), redirect_stderr(StringIO())):
            self.assertEqual(client.main(), 0)
        lease.assert_not_called()


if __name__ == "__main__":
    unittest.main()
