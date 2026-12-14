import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_hooks import run, worker_env

SERVED = ("julianthant/hr-relay", "julianthant/dot-agents", "julianthant/agentic-loop")
UNSERVED = "julianthant/dot-agents-archive"


def reads(repo):
    return (f"gh issue view 1 -R {repo}", f"gh -R {repo} pr view 2", f"gh run list --repo={repo}",
            f"gh api repos/{repo}/issues/1/comments", f"gh pr checks 3 -R {repo} --watch",
            f"gh run watch 4 --repo {repo}")


def flagged_reads(repo):
    comments = f"gh api repos/{repo}/issues/13/comments"
    runs = f"gh run list --repo {repo} --commit {'a' * 40}"
    return (
        f"{comments} --jq '.[] | .user.login + \": \" + .body'",
        f"gh issue view 13 --repo {repo} --comments",
        runs,
        f"{comments} > comments.json; echo; jq . comments.json; {runs}",
        f"{comments} -p corsair 2>>'error log' >comments.json",
        f"gh api -iH 'Accept: application/json' repos/{repo}/issues/13/comments",
        f"{comments} --template '|'",
        f"{comments} --template '>' > comments.txt",
        f"gh issue view --comments https://github.com/{repo}/issues/13",
        f"gh pr checks --watch https://github.com/{repo}/pull/13",
    )


class UnservedRepoTest(unittest.TestCase):
    def check(self, command, cwd=None, git=False):
        with tempfile.TemporaryDirectory() as t:
            env = worker_env(t)
            if git:
                env["PATH"] += ":" + str(Path(shutil.which("git")).parent)
            payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": cwd or t}
            out = run("ci-wait.py", payload, **env)
            return json.loads(out)["hookSpecificOutput"] if out else {}

    def decide(self, command, cwd=None, git=False):
        return self.check(command, cwd, git).get("permissionDecision", "")

    def test_workers_can_read_ci_logs_timings_and_artifacts(self):
        for repo in (*SERVED, UNSERVED):
            actions = f"repos/{repo}/actions"
            for command in (
                f"gh run view 123 -R {repo} --log",
                f"gh run view 123 -R {repo} --log-failed",
                f"gh run view 123 -R {repo} --job 456 --log",
                f"gh run view 123 -R {repo} --log=true",
                f"gh api {actions}/runs/123/jobs --paginate",
                f"gh api --method GET '{actions}/runs/123/attempts/2/jobs?per_page=100'",
                f"gh api {actions}/jobs/456/logs",
                f"gh run download 123 -R {repo}",
            ):
                with self.subTest(command=command):
                    self.assertEqual(self.decide(command), "")

    def test_ci_status_polls_use_fleet_watch(self):
        repo = SERVED[0]
        for command in (
            f"gh run watch 123 -R {repo}",
            f"gh pr checks 42 --watch -R {repo}",
            f"while gh run view 123 -R {repo} --json status; do sleep 5; done",
            f"until gh pr checks 42 -R {repo}; do sleep 5; done",
            f"gh run list -w full.yml -R {repo}",
            f"gh api repos/{repo}/actions/workflows/full.yml/runs",
            f"gh run view 123 -R {repo} --log --log=false",
            f"gh run view 123 -R {repo} --json status --jq '--log'",
        ):
            with self.subTest(command=command):
                decision = self.check(command)
                self.assertEqual(decision["permissionDecision"], "deny")
                reason = decision["permissionDecisionReason"]
                self.assertIn("fleet watch ci <sha>", reason)
                for retired in ("ROADMAP_URL", "/failed-job-log", "/full-runs", "ci-wait <sha|branch>"):
                    self.assertNotIn(retired, reason)

    def test_tracked_read_guidance_uses_fleet_api(self):
        repo = SERVED[0]
        for command, route in (
            (f"gh issue view 1 -R {repo}", "/api/issues?repo=<repo>&number=<issue>"),
            (f"gh api repos/{repo}/issues/1/comments", "/api/issues?repo=<repo>&number=<issue>"),
            (f"gh pr view 2 -R {repo}", "/api/pulls?repo=<repo>"),
            (f"gh run list -R {repo}", "/api/runs?repo=<repo>"),
            (f"gh project list -R {repo}", "/api/status"),
        ):
            with self.subTest(command=command):
                decision = self.check(command)
                self.assertEqual(decision["permissionDecision"], "deny")
                self.assertIn(f"{route} from FLEET_API_URL", decision["permissionDecisionReason"])

    def test_served_reads_denied(self):
        for repo in SERVED:
            for command in reads(repo):
                with self.subTest(command=command):
                    self.assertEqual(self.decide(command), "deny")

    def test_unserved_reads_pass(self):
        for command in reads(UNSERVED):
            with self.subTest(command=command):
                self.assertEqual(self.decide(command), "")

    def test_flagged_reads_follow_the_target_repository(self):
        for repo, expected in ((UNSERVED, ""), *((repo, "deny") for repo in SERVED)):
            for command in flagged_reads(repo):
                with self.subTest(command=command):
                    self.assertEqual(self.decide(command), expected)

    def test_url_used_as_format_value_does_not_set_repository(self):
        command = (f"gh issue view --template https://github.com/{UNSERVED}/issues/13"
                   f" --repo {SERVED[0]} 13")
        self.assertEqual(self.decide(command), "deny")

    def test_item_url_takes_precedence_over_repo_option(self):
        for target, option, expected in ((SERVED[0], UNSERVED, "deny"), (UNSERVED, SERVED[0], "")):
            with self.subTest(target=target, option=option):
                self.assertEqual(self.decide(f"gh issue view https://github.com/{target}/issues/13 -R {option}"),
                                 expected)

    def test_mixed_command_denied(self):
        command = f"gh issue view 1 -R {UNSERVED} && gh issue view 2 -R {SERVED[1]}"
        self.assertEqual(self.decide(command), "deny")

    def test_cwd_origin_decides(self):
        for repo, expected in ((UNSERVED, ""), (SERVED[0], "deny")):
            with self.subTest(repo=repo), tempfile.TemporaryDirectory() as checkout:
                subprocess.run(["git", "init", "-q", checkout], check=True)
                subprocess.run(["git", "-C", checkout, "remote", "add", "origin",
                                f"git@github.com:{repo}.git"], check=True)
                for command in ("gh issue view 1", "gh api repos/{owner}/{repo}/pulls", "gh run watch 5"):
                    self.assertEqual(self.decide(command, checkout, git=True), expected, command)

    def test_served_repo_hidden_from_cwd_denied(self):
        with tempfile.TemporaryDirectory() as checkout:
            subprocess.run(["git", "init", "-q", checkout], check=True)
            subprocess.run(["git", "-C", checkout, "remote", "add", "origin",
                            f"https://github.com/{UNSERVED}.git"], check=True)
            for command in (f"GH_REPO={SERVED[0]} gh issue view 1", "cd ../hr-relay && gh issue view 1",
                            f"gh issue view 5 -R {UNSERVED} -R {SERVED[0]}"):
                self.assertEqual(self.decide(command, checkout, git=True), "deny", command)

    def test_unknown_repo_denied(self):
        self.assertEqual(self.decide("gh issue view 1"), "deny")


if __name__ == "__main__":
    unittest.main()


class GrantTest(unittest.TestCase):
    def decide(self, command, grant):
        with tempfile.TemporaryDirectory() as t:
            path = Path(t) / "grant.json"
            if grant is not None:
                path.write_text(json.dumps(grant))
            env = {**worker_env(t), "CI_WAIT_GRANT": str(path)}
            payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": t}
            out = run("ci-wait.py", payload, **env)
            log = path.with_suffix(".log")
            entries = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
            return (json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out else ""), entries

    def test_an_unexpired_grant_allows_a_routed_read_and_logs_it(self):
        command = "gh project field-list 5 --owner julianthant --format json"
        decision, entries = self.decide(command, {"until": 4102444800, "reason": "board options"})
        self.assertEqual(decision, "")
        self.assertEqual([(e["reason"], e["command"]) for e in entries], [("board options", command)])

    def test_reads_stay_denied_without_a_valid_grant(self):
        command = "gh project field-list 5 --owner julianthant"
        for grant in (None, {"until": 1, "reason": "expired"}, {"until": 4102444800, "reason": " "},
                      {"until": 4102444800}, ["not", "an", "object"]):
            with self.subTest(grant=grant):
                self.assertEqual(self.decide(command, grant), ("deny", []))
