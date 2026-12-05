import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_hooks import run, worker_env

SERVED = ("julianthant/hr-relay", "julianthant/dot-agents")
UNSERVED = "julianthant/agentic-loop"


def reads(repo):
    return (f"gh issue view 1 -R {repo}", f"gh -R {repo} pr view 2", f"gh run list --repo={repo}",
            f"gh api repos/{repo}/issues/1/comments", f"gh pr checks 3 -R {repo} --watch",
            f"gh run watch 4 --repo {repo}")


class UnservedRepoTest(unittest.TestCase):
    def decide(self, command, cwd=None, git=False):
        with tempfile.TemporaryDirectory() as t:
            env = worker_env(t)
            if git:
                env["PATH"] += ":" + str(Path(shutil.which("git")).parent)
            payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": cwd or t}
            out = run("ci-wait.py", payload, **env)
            return json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out else ""

    def test_served_reads_denied(self):
        for repo in SERVED:
            for command in reads(repo):
                with self.subTest(command=command):
                    self.assertEqual(self.decide(command), "deny")

    def test_unserved_reads_pass(self):
        for command in reads(UNSERVED):
            with self.subTest(command=command):
                self.assertEqual(self.decide(command), "")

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
