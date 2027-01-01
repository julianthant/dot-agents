import json
import unittest
from unittest import mock

import no_local_tests
from test_hooks import run

BLOCKED = (
    "vitest", "vitest run --project architecture", "npx vitest run", "npx -y vitest", "npm exec vitest",
    "pnpm exec vitest", "pnpm dlx eslint .", "bunx oxlint", "./node_modules/.bin/vitest run",
    "node node_modules/vitest/vitest.mjs run", "playwright test", "npx playwright test e2e",
    "tsc --noEmit", "npx tsc -p .", "oxlint src", "eslint .", "knip", "jscpd src",
    "npm test", "npm t", "npm run test", "npm run test:unit -- --watch", "npm run typecheck",
    "npm run --silent lint", "npm run check", "pnpm test", "pnpm lint", "yarn typecheck", "bun test",
    "cd app && npm test", "FOO=1 vitest", "env CI=1 vitest", "time npm run lint",
    "for f in a b; do npx vitest run $f; done", "while true; do vitest; done", "ls | xargs eslint",
    "bash -c 'npm test'", "sh -c \"cd app && tsc\"", "git status; vitest", "echo hi\nknip",
)
ALLOWED = (
    "grep vitest package.json", "cat tsconfig.json", "echo tsc", "git log --oneline", "gh pr view 1",
    "ls node_modules/.bin/vitest", "npm run build", "npm run dev", "npm install", "npx playwright install",
    "playwright --version", "pnpm build", "git commit -m 'run vitest'", "cat eslint.config.js",
    "echo 'npm test'", "node scripts/build.js", "python3 -m unittest discover -s hooks",
)


class NoLocalTestsTest(unittest.TestCase):
    def test_blocks_every_form(self):
        for command in BLOCKED:
            with self.subTest(command=command):
                self.assertTrue(no_local_tests.blocked(command))

    def test_allows_look_alikes(self):
        for command in ALLOWED:
            with self.subTest(command=command):
                self.assertFalse(no_local_tests.blocked(command))

    def test_heredoc_substitutions_run_only_under_an_unquoted_delimiter(self):
        for delimiter, expected in (("EOF", True), ("'EOF'", False)):
            for body in ("$(npm test)", "`npm test`"):
                with self.subTest(delimiter=delimiter, body=body):
                    self.assertEqual(no_local_tests.blocked(f"cat <<{delimiter}\n{body}\nEOF"), expected)

    def decide(self, platform, command="npm test"):
        payload = {"tool_name": "Bash", "tool_input": {"command": command}}
        with mock.patch("sys.platform", platform), mock.patch("sys.stdin", mock.Mock(read=lambda: json.dumps(payload))), \
                mock.patch("builtins.print") as out:
            no_local_tests.main()
        return json.loads(out.call_args[0][0])["hookSpecificOutput"] if out.called else {}

    def test_denies_on_mac_with_one_line(self):
        out = self.decide("darwin")
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertEqual(out["permissionDecisionReason"], no_local_tests.REASON)
        self.assertIn("GitHub task CI only", out["permissionDecisionReason"])
        self.assertIn("gh pr checks", out["permissionDecisionReason"])
        self.assertNotIn("WSL", out["permissionDecisionReason"])
        self.assertEqual(self.decide("darwin", "npm run build"), {})

    def test_off_on_linux_and_wsl(self):
        self.assertEqual(self.decide("linux"), {})

    def test_script_runs_clean_on_bad_input(self):
        self.assertEqual(run("no_local_tests.py", {"tool_name": "Read"}), "")


if __name__ == "__main__":
    unittest.main()
