import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread
import unittest
from urllib.error import HTTPError
from urllib.request import urlopen

DEV_AUTO = Path(__file__).resolve().parents[1]
HOOKS = DEV_AUTO.parents[1] / "hooks"
sys.path.insert(0, str(DEV_AUTO / "scripts"))

import github_poller
import roadmap


class HookTest(unittest.TestCase):
    def check(self, command, worker=True):
        registration = json.loads((HOOKS / "ci-wait.json").read_text())
        self.assertEqual(registration["hooks"]["PreToolUse"][0]["matcher"], "Bash")
        with tempfile.TemporaryDirectory() as path:
            orca = Path(path) / "orca"
            orca.write_text('#!/bin/sh\nprintf \'%s\\n\' \'{"result":{"workers":'
                            '[{"terminal":"worker","outcome":"in_progress"}]}}\'\n')
            orca.chmod(0o755)
            result = subprocess.run(
                [sys.executable, str(HOOKS / "ci-wait.py")],
                input=json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash",
                                  "tool_input": {"command": command}}),
                capture_output=True,
                check=True,
                text=True,
                env={**os.environ, "ORCA_CLI_COMMAND": str(orca),
                     "ORCA_TERMINAL_HANDLE": "worker" if worker else "operator"},
            )
        if not result.stdout:
            return ""
        decision = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual(decision["permissionDecision"], "deny")
        return decision["permissionDecisionReason"]

    def test_worker_reads_point_to_the_roadmap(self):
        for command, route in (
            ("gh run view 123", "/runs?repo="),
            ("gh issue view 131", "/agent-issues?number="),
            ("git status && /usr/bin/gh pr checks 42", "/prs?repo="),
            ("gh run list -w full.yml -b development", "/full-runs"),
            ("gh api repos/julianthant/dot-agents/actions/runs/42/jobs | jq .", "/jobs?repo="),
            ("gh api repos/julianthant/dot-agents/actions/jobs/42/logs", "/failed-job-log?repo="),
            ("gh api -X GET repos/julianthant/dot-agents/actions/runs -f per_page=50", "/runs?repo="),
            ("gh api --method POST graphql -f 'query={viewer{login}}'", "/status"),
            ("gh api graphql -f 'query=query mutation { viewer { login } }'", "/status"),
            ("gh api graphql -f 'query=query Read { viewer { login } } mutation Edit { change { id } }'"
             " -f operationName=Read", "/status"),
            ("gh api graphql -f 'query=query Read { viewer { login } } # mutation Edit'", "/status"),
            ("gh api -XPOST -XGET repos/julianthant/dot-agents/issues/2/comments", "/comments?repo="),
            ("gh pr edit 12 --body 'run view'\ncommand gh run view 123", "/runs?repo="),
            ("for id in 1 2; do gh run view \"$id\"; done", "/runs?repo="),
            ("run_id=$(gh run list)", "/runs?repo="),
        ):
            with self.subTest(command=command):
                reason = self.check(command)
                self.assertIn(route, reason)
                self.assertEqual(len(reason.splitlines()), 1)

    def test_writes_and_other_commands_pass(self):
        for command in (
            "gh pr create --title 'gh run view 123'",
            "gh issue comment 131 --body 'gh api graphql'",
            "gh -R o/r pr merge 12 --auto",
            "gh project item-edit --id 12",
            "gh api -X POST repos/o/r/issues/2/comments -f 'body=read'",
            "gh api --method=PATCH repos/o/r/pulls/12 --input body.json",
            "gh api -XPUT repos/o/r/pulls/12/merge",
            "gh api repos/o/r/issues/2/labels --method DELETE",
            "gh auth git-credential get",
            "git -c credential.helper='/usr/bin/gh auth git-credential' push",
            "echo gh run view 123",
        ):
            with self.subTest(command=command):
                self.assertEqual(self.check(command), "")
        self.assertEqual(self.check("gh issue view 131", worker=False), "")
        self.assertIn("ci-wait", self.check("gh run watch 1", worker=False))

    def test_implicit_post_pr_comment_and_graphql_mutations_pass(self):
        with tempfile.TemporaryDirectory() as path:
            document = Path(path) / "edit.graphql"
            document.write_text("fragment Result on Item { id }\nmutation Edit { change { ...Result } }")
            body = Path(path) / "body.json"
            body.write_text(json.dumps({"query": "query Read { viewer { login } } "
                                       "mutation Edit { change { id } }", "operationName": "Edit"}))
            for command in (
                "gh api repos/o/r/issues/3/comments -F body=@f",
                "gh api repos/o/r/issues --raw-field=title=New",
                "gh api repos/o/r/issues --input payload.json",
                "gh pr comment 123 --body-file reply.md",
                "gh api graphql -f 'query=mutation { change { id } }'",
                f"gh api graphql -F query=@{document}",
                f"gh api graphql --input {body}",
            ):
                with self.subTest(command=command):
                    self.assertEqual(self.check(command), "")

    def test_heredoc_content_does_not_hide_shell_reads(self):
        for command in (
            "cat <<'DOC'\nThe user's note.\nDOC\ngh run view 123",
            "gh run view 123 && cat <<'DOC'\nThe user's note.\nDOC",
            "cat <<'FIRST' <<-\\SECOND\nA user's note.\nFIRST\n\tAnother's note.\n\tSECOND\ngh run view 123",
            "cat <<DOC\nThe user's note $(gh run view 123)\nDOC",
            "echo '<<DOC'\ngh run view 123\nDOC",
            "echo <<< 'A user’s note'\ngh run view 123",
        ):
            with self.subTest(command=command):
                self.assertIn("/runs?repo=", self.check(command))

    def test_heredoc_literal_text_does_not_block_writes(self):
        for delimiter in ("'DOC'", '"DOC"', "\\DOC", "D'OC'"):
            with self.subTest(delimiter=delimiter):
                self.assertEqual(self.check(f"gh issue comment 131 --body-file - <<{delimiter}\n"
                                            "The user's example follows.\n"
                                            "gh run view 123\n"
                                            "$(gh issue view 131)\nDOC"), "")


class RoadmapReadsTest(unittest.TestCase):
    def test_full_runs_and_failed_log_share_the_roadmap_poller(self):
        root = "repos/julianthant/hr-relay/actions"
        full = f"{root}/workflows/full.yml/runs?branch=development&per_page=100"
        jobs = f"{root}/runs/12/attempts/2/jobs?per_page=100"
        log = f"{root}/jobs/24/logs"
        later_log = f"{root}/jobs/25/logs"
        replies = {
            full: json.dumps({"workflow_runs": [{"id": 10, "run_attempt": 1, "created_at": "earlier"},
                                                {"id": 12, "run_attempt": 2, "created_at": "recent"}]}),
            jobs: json.dumps({"total_count": 3, "jobs": [{"id": 22, "conclusion": "success"},
                {"id": 24, "name": "failed check", "conclusion": "failure"},
                {"id": 25, "name": "later failure", "conclusion": "failure"}]}),
            log: "\n".join([f"log line {i}" for i in range(100)] + ["##[error]Check failed"]),
            later_log: "x" * 24_000 + "\n##[error]Later check failed",
        }
        requested = []

        def gh(argv, **_kwargs):
            endpoint = argv[-1]
            requested.append(endpoint)
            return subprocess.CompletedProcess(argv, 0, stdout=f"HTTP/2.0 200 OK\r\n\r\n{replies[endpoint]}")

        rest = roadmap.RoadmapRest(clock=lambda: 100, run=gh)
        poller = github_poller.Poller(clock=lambda: 100, rest=rest)
        with tempfile.TemporaryDirectory() as path, roadmap.make_server(Path(path), "127.0.0.1", 0, poller) as server:
            serving = Thread(target=server.serve_forever)
            serving.start()

            def read(route):
                with urlopen(f"http://127.0.0.1:{server.server_port}/{route}", timeout=2) as response:
                    return json.load(response)

            try:
                log_route = "failed-job-log?repo=hr-relay&id=12&attempt=2"
                self.assertIsNone(read("full-runs")["data"])
                self.assertIsNone(read(log_route)["data"])
                self.assertEqual(requested, [])
                poller.poll_details()
                self.assertEqual([run["id"] for run in read("full-runs")["data"]], [12, 10])
                self.assertIsNone(read(log_route)["data"])
                poller.poll_details()
                result = read(log_route)
                self.assertFalse(result["stale"])
                self.assertEqual([entry["job"]["id"] for entry in result["data"]], [24, 25])
                tail = result["data"][0]["tail"]
                self.assertEqual(len(tail), 80)
                self.assertEqual(tail[-1], "##[error]Check failed")
                later_tail = result["data"][1]["tail"]
                self.assertLessEqual(len("\n".join(later_tail)), 24_000)
                self.assertEqual(later_tail[-1], "##[error]Later check failed")
                self.assertEqual(read(log_route), result)
                self.assertEqual(requested.count(log), 1)
                self.assertEqual(requested.count(later_log), 1)
                self.assertNotIn(f"{root}/jobs/22/logs", requested)
                self.assertEqual(poller.status()["callsLastHour"], len(requested))
                with self.assertRaises(HTTPError) as error:
                    read("failed-job-log?repo=other&id=12&attempt=2")
                self.assertEqual(error.exception.code, 400)
                error.exception.close()
            finally:
                server.shutdown()
                serving.join(5)


if __name__ == "__main__":
    unittest.main()
