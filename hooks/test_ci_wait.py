import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_hooks import HERE, run, worker_env

SERVED = ("julianthant/hr-relay", "julianthant/dot-agents", "julianthant/agentic-loop")
UNSERVED = "julianthant/dot-agents-archive"


def reads(repo):
    return (f"gh issue view 1 -R {repo}", f"gh -R {repo} pr list", f"gh run list --repo={repo}",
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


HOOK_PROCESS = """
import importlib.util, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("ci_wait", sys.argv[1])
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)
hook.FLEET_POLICY = Path(sys.argv[2])
hook.FLEET_TIMEOUT = float(sys.argv[3])
hook.main()
"""
DENIED = f"gh issue view 1 -R {SERVED[0]}"
DENIAL = json.dumps({"hookSpecificOutput": {
    "hookEventName": "PreToolUse",
    "permissionDecision": "deny",
    "permissionDecisionReason": "Request /api/issues?repo=<repo>&number=<issue> from FLEET_API_URL.",
}}) + "\n"
CLAUDE = {"session_id": "claude-session", "tool_use_id": "toolu_01", "transcript_path": "/secret/claude.jsonl",
          "permission_mode": "default"}
CODEX = {"session_id": "codex-session", "tool_use_id": "exec-inner-7", "transcript_path": "/secret/codex.jsonl",
         "model": "gpt-5", "turn_id": "outer-call"}


class DeniedToolEndTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.policy = self.root / "requirements.toml"
        self.reports = self.root / "reports"
        self.fleet = self.root / "installed fleet"
        self.install()

    def executable(self, path, body=""):
        path.write_text("#!/usr/bin/env python3\nimport json, os, sys, time\n"
                        f"with open({str(self.reports)!r}, 'a') as log:\n"
                        "    log.write(json.dumps([sys.argv, sys.stdin.read(), os.environ.get('ORCA_TERMINAL_HANDLE')])"
                        f" + '\\n')\nprint('fleet output', flush=True)\n{body}\n")
        path.chmod(0o755)

    def install(self, body="", command=None):
        self.executable(self.fleet, body)
        command = command or f"'{self.fleet}' lease hook"
        self.policy.write_text("[[hooks.PreToolUse]]\n[[hooks.PreToolUse.hooks]]\n"
                               f'type = "command"\ncommand = {json.dumps(command)}\n')

    def hook(self, identity, command=DENIED, terminal="w1", timeout=20):
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command},
                   "cwd": str(self.workspace), **identity}
        env = {"PATH": str(self.workspace)}
        if terminal:
            env["ORCA_TERMINAL_HANDLE"] = terminal
        result = subprocess.run([sys.executable, "-c", HOOK_PROCESS, str(HERE / "ci-wait.py"), str(self.policy),
                                 str(timeout)], input=json.dumps(payload), capture_output=True, text=True,
                                check=False, env=env, cwd=self.workspace, timeout=30)
        return result.returncode, result.stdout, result.stderr

    def reported(self):
        if not self.reports.exists():
            return []
        return [(argv, json.loads(event), terminal)
                for argv, event, terminal in map(json.loads, self.reports.read_text().splitlines())]

    def test_denied_call_reports_its_exact_end_for_both_providers(self):
        for identity in (CLAUDE, CODEX):
            with self.subTest(session=identity["session_id"]):
                self.reports.unlink(missing_ok=True)
                self.assertEqual(self.hook(identity), (0, DENIAL, ""))
                self.assertEqual(self.reported(), [([str(self.fleet), "lease", "hook"], {
                    "hook_event_name": "PostToolUseFailure",
                    "tool_use_id": identity["tool_use_id"],
                    "session_id": identity["session_id"],
                }, "w1")])

    def test_workspace_python_never_starts_the_installed_launcher(self):
        marker = self.root / "workspace-python-ran"
        sentinel = self.workspace / "python3"
        sentinel.write_text(f"#!/bin/sh\n: > '{marker}'\n")
        sentinel.chmod(0o755)
        self.assertEqual(self.hook(CLAUDE), (0, DENIAL, ""))
        self.assertFalse(marker.exists())
        self.assertEqual(self.reported(), [([str(self.fleet), "lease", "hook"], {
            "hook_event_name": "PostToolUseFailure",
            "tool_use_id": CLAUDE["tool_use_id"],
            "session_id": CLAUDE["session_id"],
        }, "w1")])

    def test_subagent_end_keeps_its_agent_identity(self):
        self.hook(CLAUDE | {"agent_id": "agent-3"})
        self.assertEqual([event.get("agent_id") for _, event, _ in self.reported()], ["agent-3"])

    def test_repeated_denial_repeats_only_the_same_end(self):
        for _ in range(2):
            self.assertEqual(self.hook(CLAUDE), (0, DENIAL, ""))
        first, second = self.reported()
        self.assertEqual(first, second)

    def test_allowed_calls_report_nothing(self):
        for command in ("pwd", f"gh issue view 1 -R {UNSERVED}", f"gh pr create -R {SERVED[0]}",
                        f"gh run view 123 -R {SERVED[0]} --log"):
            with self.subTest(command=command):
                self.assertEqual(self.hook(CLAUDE, command), (0, "", ""))
        self.assertEqual(self.reported(), [])

    def test_denial_without_a_reportable_call_is_unchanged(self):
        unidentified = {key: value for key, value in CLAUDE.items() if key != "tool_use_id"}
        for identity, terminal in ((unidentified, "w1"), (CLAUDE | {"tool_use_id": ""}, "w1"),
                                   (CLAUDE | {"tool_use_id": 7}, "w1"), (CLAUDE | {"tool_use_id": None}, "w1"),
                                   (CLAUDE, None)):
            with self.subTest(tool_use_id=identity.get("tool_use_id"), terminal=terminal):
                self.assertEqual(self.hook(identity, terminal=terminal), (0, DENIAL, ""))
        self.assertEqual(self.reported(), [])

    def test_denial_survives_fleet_failure_and_timeout(self):
        for body, timeout in (("sys.exit('lease refused')", 20), ("time.sleep(60)", 2)):
            with self.subTest(body=body):
                self.reports.unlink(missing_ok=True)
                self.install(body)
                self.assertEqual(self.hook(CLAUDE, timeout=timeout), (0, DENIAL, ""))
                self.assertEqual(len(self.reported()), 1)

    def test_only_the_installed_absolute_fleet_command_runs(self):
        self.executable(self.workspace / "fleet")
        marker = self.workspace / "marker"
        for command in ("fleet lease hook", "./fleet lease hook", f"'{self.fleet}' lease update",
                        f"'{self.fleet}' lease hook; touch '{marker}'", f"'{self.root}/missing' lease hook"):
            with self.subTest(command=command):
                self.install(command=command)
                self.assertEqual(self.hook(CLAUDE), (0, DENIAL, ""))
        for policy in ("", "not toml [", "hooks = 3"):
            with self.subTest(policy=policy):
                self.policy.write_text(policy)
                self.assertEqual(self.hook(CLAUDE), (0, DENIAL, ""))
        self.policy.unlink()
        self.assertEqual(self.hook(CLAUDE), (0, DENIAL, ""))
        self.assertEqual(self.reported(), [])
        self.assertFalse(marker.exists())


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
            (f"gh pr list -R {repo}", "/api/pulls?repo=<repo>"),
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

    def test_one_shot_pull_request_reads_pass(self):
        for repo in SERVED:
            url = f"https://github.com/{repo}/pull/42"
            for command in (
                f"gh -R {repo} pr view 42",
                f"gh pr --repo={repo} checks 42",
                f"gh pr view --comments {url}",
                f"gh pr view 42 -R{repo} --comments=true",
                f"gh pr checks {url} --json name,state --jq '.[] | .state'",
                f"gh pr view --json=title --template='{{{{.title}}}}' 42 --repo {repo}",
                f"gh pr checks --template '{{{{.}}}}' --json name {url}",
            ):
                with self.subTest(command=command):
                    self.assertEqual(self.decide(command), "")

    def test_other_pull_request_reads_denied(self):
        repo = SERVED[0]
        for command in (
            "gh pr view --comments", "gh pr checks --json state", "gh pr view main", "gh pr checks main",
            "gh pr checks 42 43", "gh pr view 42 --json", "gh pr view 42 --web", "gh pr checks 42 --required",
            "gh pr list", "gh pr diff 42", "gh run view 42", "gh issue view 42",
            "gh pr checks 42 --watch", "gh pr checks 42 --watch=false",
            "gh pr checks 42 --interval 5", "gh pr checks 42 --interval=5", "gh pr checks 42 -i 5",
            f"gh pr view --template https://github.com/{repo}/pull/42",
            f"gh pr view https://github.com/{repo}/issues/42",
            f"gh api repos/{repo}/pulls/42", "gh api graphql -f 'query={ viewer { login } }'",
        ):
            with self.subTest(command=command):
                self.assertEqual(self.decide(f"{command} -R {repo}"), "deny")

    def test_pull_request_reads_in_chains_and_loops(self):
        repo = SERVED[0]
        view = f"gh pr view 42 -R {repo}"
        checks = f"gh pr checks 42 -R {repo}"
        self.assertEqual(self.decide(f"{view} && {checks}; echo done"), "")
        self.assertEqual(self.decide(f"while false; do echo done; done; {view}"), "")
        self.assertEqual(self.decide(f"{view} && gh pr diff 42 -R {repo}"), "deny")
        self.assertEqual(self.decide(f"{checks}; {view} --web"), "deny")
        for command in (
            f"until {checks}; do sleep 5; done",
            f"while true; do {view}; sleep 5; done",
            f"for attempt in 1 2; do {checks}; sleep 5; done",
        ):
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

    def test_heredoc_substitutions_run_only_under_an_unquoted_delimiter(self):
        for delimiter, expected in (("EOF", "deny"), ("'EOF'", "")):
            for body in (f"$({DENIED})", f"`{DENIED}`"):
                with self.subTest(delimiter=delimiter, body=body):
                    self.assertEqual(self.decide(f"cat <<{delimiter}\n{body}\nEOF"), expected)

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
