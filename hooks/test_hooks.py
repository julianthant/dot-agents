import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).parent


def run(script, payload, *args, **env):
    r = subprocess.run(
        [sys.executable, str(HERE / script), *args],
        input=json.dumps(payload),
        capture_output=True,
        check=False,
        text=True,
        env={"PATH": "", **env},
    )
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def text(stdout):
    if not stdout:
        return ""
    return json.loads(stdout)["hookSpecificOutput"]["additionalContext"]


def worker_env(directory):
    cli = Path(directory) / "orca"
    cli.write_text(
        "#!/bin/sh\n"
        """case "$*" in
"orchestration worker-list --environment local --limit 100 --json")
  echo '{"result":{"workers":[{"terminal":"settled","outcome":"succeeded"}],"nextCursor":"2"}}' ;;
"orchestration worker-list --environment local --limit 100 --json --cursor 2")
  echo '{"result":{"workers":[{"terminal":"w1","outcome":"in_progress"}],"nextCursor":null}}' ;;
*) exit 1 ;;
esac
"""
    )
    cli.chmod(0o755)
    return {"PATH": directory, "ORCA_TERMINAL_HANDLE": "w1"}


class HandoffTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        use = {
            "input_tokens": 10,
            "cache_read_input_tokens": 250000,
            "cache_creation_input_tokens": 99990,
        }
        small = {"input_tokens": 1}
        lines = [
            {"type": "assistant", "message": {"usage": small}},
            {"type": "assistant", "message": {"usage": use}},
        ]
        (t / "tr.jsonl").write_text("\n".join(json.dumps(x) for x in lines))
        self.payload = {
            "session_id": "s1",
            "transcript_path": str(t / "tr.jsonl"),
            "cwd": self.tmp.name,
            "hook_event_name": "PostToolUse",
            "permission_mode": "default",
            "tool_name": "Bash",
            "tool_input": {"command": "pwd"},
            "tool_response": {"stdout": self.tmp.name},
        }
        self.env = {
            "TMPDIR": self.tmp.name,
            "CLAUDE_CONFIG_DIR": str(t / "claude-config"),
            **worker_env(self.tmp.name),
        }

    def tearDown(self):
        self.tmp.cleanup()

    def publish_window(self, session, size, *renderer):
        payload = {
            "session_id": session,
            "transcript_path": self.payload["transcript_path"],
            "cwd": self.tmp.name,
            "context_window": {
                "context_window_size": size,
                "current_usage": None,
            },
        }
        return run("../platforms/claude/context-statusline.py", payload, *renderer, **self.env)

    def context(self, used, session="s1", **env):
        row = {
            "type": "assistant",
            "message": {"usage": {
                "input_tokens": used,
                "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0,
            }},
        }
        Path(self.payload["transcript_path"]).write_text(json.dumps(row) + "\n")
        payload = {**self.payload, "session_id": session}
        return run("context-handoff.py", payload, **self.env, **env)

    def test_fires_once_at_350k(self):
        out = json.loads(run("context-handoff.py", self.payload, **self.env))
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "PostToolUse")
        message = out["hookSpecificOutput"]["additionalContext"]
        for instruction in (
            "Finish your current step",
            "bring the progress journal up to date",
            "fleet handoff --file <progress.md path>",
            "same lease and stops this session",
        ):
            self.assertIn(instruction, message)
        self.assertNotIn("worker_done", message)
        self.assertEqual(run("context-handoff.py", self.payload, **self.env), "")

    def test_ignored_outside_live_dispatch(self):
        for handle in ("", "ordinary", "settled"):
            with self.subTest(handle=handle, used=350000):
                self.env["ORCA_TERMINAL_HANDLE"] = handle
                self.assertEqual(
                    run("context-handoff.py", self.payload, **self.env), ""
                )
        for handle in ("", "ordinary", "settled"):
            with self.subTest(handle=handle, used=87500):
                self.env["ORCA_TERMINAL_HANDLE"] = handle
                self.assertEqual(self.context(87500, session="quiet"), "")
        self.env["ORCA_TERMINAL_HANDLE"] = "w1"
        self.assertEqual(
            text(self.context(87500, session="quiet")),
            "Context: 87500 tokens used, 262500 remaining.",
        )

    def test_below_limit(self):
        transcript = Path(self.payload["transcript_path"])
        at_limit = transcript.read_text()
        transcript.write_text(at_limit.replace("99990", "99989"))
        self.assertNotIn(
            "fleet handoff",
            text(run("context-handoff.py", self.payload, **self.env)),
        )
        transcript.write_text(at_limit)
        payload = {**self.payload, "session_id": "below-override"}
        held = text(run(
            "context-handoff.py",
            payload,
            HANDOFF_AT_TOKENS="350001",
            **self.env,
        ))
        self.assertNotIn("fleet handoff", held)
        self.assertEqual(held, "Context: 350000 tokens used, 0 remaining.")

    def test_reads_the_last_usage_from_the_transcript_tail(self):
        usage = {"type": "assistant", "message": {"usage": {"input_tokens": 87500}}}
        stale = {"type": "assistant", "message": {"usage": {"input_tokens": 1}}}
        bulk = {"type": "user", "message": {"content": "x" * 600_000}}
        empty = {"type": "assistant", "message": {}}
        for session, rows in (
            ("behind-bulk", [stale, usage, bulk, empty]),
            ("after-bulk", [stale, bulk, usage, empty, {"type": "user"}]),
            ("no-newline", [bulk, usage]),
        ):
            with self.subTest(session=session):
                ending = "" if session == "no-newline" else "\n"
                Path(self.payload["transcript_path"]).write_text(
                    "\n".join(json.dumps(row) for row in rows) + ending
                )
                payload = {**self.payload, "session_id": session}
                self.assertEqual(
                    text(run("context-handoff.py", payload, **self.env)),
                    "Context: 87500 tokens used, 262500 remaining.",
                )
        Path(self.payload["transcript_path"]).write_text(json.dumps(bulk) + "\n")
        payload = {**self.payload, "session_id": "no-usage"}
        self.assertEqual(run("context-handoff.py", payload, **self.env), "")

    def test_unknown_window_budget_points(self):
        session = "fallback"
        self.assertEqual(self.context(87499, session=session), "")
        self.assertEqual(
            text(self.context(87500, session=session)),
            "Context: 87500 tokens used, 262500 remaining.",
        )
        self.assertEqual(self.context(87501, session=session), "")
        self.assertEqual(self.context(174999, session=session), "")
        self.assertEqual(
            text(self.context(175000, session=session)),
            "Context: 175000 tokens used, 175000 remaining.",
        )
        self.assertEqual(self.context(175001, session=session), "")
        self.assertEqual(
            text(self.context(262500, session=session)),
            "Context: 262500 tokens used, 87500 remaining.",
        )
        self.assertEqual(self.context(262501, session=session), "")
        self.assertEqual(self.context(349999, session=session), "")
        self.assertEqual(
            text(self.context(100000, session="between")),
            "Context: 100000 tokens used, 250000 remaining.",
        )
        self.assertEqual(self.context(100001, session="between"), "")

    def test_budget_points_follow_the_window(self):
        session = "window"
        self.publish_window(session, 200000)
        self.assertEqual(self.context(49999, session=session), "")
        self.assertEqual(
            text(self.context(50000, session=session)),
            "Context: 50000 tokens used, 150000 remaining.",
        )
        self.assertEqual(self.context(50001, session=session), "")
        self.assertEqual(
            text(self.context(100000, session=session)),
            "Context: 100000 tokens used, 100000 remaining.",
        )
        self.assertEqual(self.context(149999, session=session), "")
        self.assertEqual(
            text(self.context(150000, session=session)),
            "Context: 150000 tokens used, 50000 remaining.",
        )
        self.assertEqual(self.context(159999, session=session), "")

    def test_handoff_once_below_every_window(self):
        for window, at in ((2, 1), (1000, 800), (200000, 160000), (1000000, 800000)):
            with self.subTest(window=window):
                self.assertLess(at, window)
                session = f"size-{window}"
                self.publish_window(session, window)
                self.assertNotIn(
                    "fleet handoff",
                    text(self.context(at - 1, session=session)),
                )
                message = text(self.context(at, session=session))
                self.assertIn("fleet handoff --file <progress.md path>", message)
                self.assertIn("same lease and stops this session", message)
                self.assertEqual(
                    self.context(at, session=session), ""
                )
                self.assertEqual(
                    self.context(window, session=session), ""
                )

    def test_handoff_at_tokens_overrides_derived_threshold(self):
        self.publish_window("derived", 200000)
        self.publish_window("override", 200000)
        self.assertEqual(
            text(self.context(100000, session="derived")),
            "Context: 100000 tokens used, 100000 remaining.",
        )
        self.assertNotIn(
            "fleet handoff",
            text(self.context(
                99999,
                session="override",
                HANDOFF_AT_TOKENS="100000",
            )),
        )
        message = text(self.context(
            100000,
            session="override",
            HANDOFF_AT_TOKENS="100000",
        ))
        self.assertIn("fleet handoff --file <progress.md path>", message)

    def test_oversized_override_hands_off_after_skipping_the_threshold(self):
        self.publish_window("backstop", 200000)
        self.assertNotIn(
            "fleet handoff",
            text(self.context(
                159999,
                session="backstop",
                HANDOFF_AT_TOKENS="250000",
            )),
        )
        message = text(self.context(
            170000,
            session="backstop",
            HANDOFF_AT_TOKENS="250000",
        ))
        self.assertIn("fleet handoff --file <progress.md path>", message)
        self.assertEqual(self.context(
            200000,
            session="backstop",
            HANDOFF_AT_TOKENS="250000",
        ), "")

    def test_statusline_preserves_renderer_and_isolates_its_session(self):
        rendered = self.publish_window(
            "live", 200000, sys.executable, "-c",
            'import json, sys; print(json.load(sys.stdin)["session_id"])',
        )
        self.assertEqual(rendered, "live")
        self.assertEqual(
            text(self.context(50000, session="live")),
            "Context: 50000 tokens used, 150000 remaining.",
        )
        self.assertEqual(self.context(50000, session="other"), "")
        self.assertEqual(
            text(self.context(87500, session="other")),
            "Context: 87500 tokens used, 262500 remaining.",
        )
        self.publish_window("live", 1000000)
        self.assertEqual(
            text(self.context(250000, session="live")),
            "Context: 250000 tokens used, 750000 remaining.",
        )

    def test_missing_window_from_statusline_keeps_the_fallback(self):
        self.publish_window("unknown", None)
        self.assertEqual(
            text(self.context(87500, session="unknown")),
            "Context: 87500 tokens used, 262500 remaining.",
        )


def guard(tmp, name, cmd, **env):
    p = {
        "session_id": "s",
        "hook_event_name": name,
        "tool_name": "Bash",
        "tool_input": {"command": cmd},
    }
    return run("repeat-failure-guard.py", p, TMPDIR=tmp, **env)


class RepeatTest(unittest.TestCase):
    def test_denies_after_three(self):
        with tempfile.TemporaryDirectory() as t:
            env = worker_env(t)

            def ev(name, cmd):
                return guard(t, name, cmd, **env)

            for _ in range(2):
                ev("PostToolUseFailure", "make")
            self.assertEqual(ev("PreToolUse", "make"), "")
            ev("PostToolUseFailure", "make")
            out = json.loads(ev("PreToolUse", "make"))
            self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
            self.assertIn(
                "worker report", out["hookSpecificOutput"]["permissionDecisionReason"]
            )
            self.assertEqual(ev("PreToolUse", "other"), "")
            ev("PostToolUse", "ls")
            self.assertEqual(ev("PreToolUse", "make"), "")

    def test_ignored_without_terminal_handle(self):
        with tempfile.TemporaryDirectory() as t:
            for _ in range(3):
                self.assertEqual(guard(t, "PostToolUseFailure", "make"), "")
            self.assertEqual(guard(t, "PreToolUse", "make"), "")
            self.assertEqual(list(Path(t).iterdir()), [], "records nothing")


class CiWaitHookTest(unittest.TestCase):
    def test_blocks_watches_but_allows_one_shot_reads(self):
        for command in ("gh run watch 123", "gh pr checks 42 --watch", "git push && /usr/bin/gh run watch 4",
                        "gh -R julianthant/dot-agents pr checks 42 --watch=true"):
            with self.subTest(command=command):
                payload = {"tool_name": "Bash", "tool_input": {"command": command}}
                out = json.loads(run("ci-wait.py", payload))["hookSpecificOutput"]
                self.assertEqual(out["permissionDecision"], "deny")
                self.assertIn("fleet watch ci <sha>", out["permissionDecisionReason"])
        for command in ("gh run view 123", "gh pr list", "gh -R julianthant/agentic-loop issue view 7"):
            with self.subTest(command=command):
                out = json.loads(run("ci-wait.py", {"tool_name": "Bash", "tool_input": {"command": command}}))
                self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
                self.assertIn("from FLEET_API_URL", out["hookSpecificOutput"]["permissionDecisionReason"])
        for command in ("echo 'gh run watch 123'", "gh pr checks 42", "gh -R octo/other issue view 7"):
            with self.subTest(command=command):
                self.assertEqual(run("ci-wait.py", {"tool_name": "Bash", "tool_input": {"command": command}}), "")

    def test_routes_grok_shell_reads(self):
        for tool in ("run_terminal_command", "run_terminal_cmd"):
            with self.subTest(tool=tool):
                payload = {"tool_name": tool, "tool_input": {"command": "gh -R julianthant/dot-agents issue view 1"}}
                out = json.loads(run("ci-wait.py", payload))["hookSpecificOutput"]
                self.assertEqual(out["permissionDecision"], "deny")


class BashGuardsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = {"TMPDIR": self.tmp.name, "CI_WAIT_GRANT": str(Path(self.tmp.name) / "grant.json")}

    def tearDown(self):
        self.tmp.cleanup()

    def payload(self, command, **extra):
        return {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}, **extra}

    def test_matches_each_guard_run_alone(self):
        for script, command in (("ci-wait.py", "gh run watch 1"), ("ci-wait.py", "gh issue view 7"),
                                ("no_local_tests.py", "npm test"), ("no_local_tests.py", "ls")):
            with self.subTest(script=script, command=command):
                payload = self.payload(command, session_id="s")
                self.assertEqual(run("bash-guards.py", payload, **self.env), run(script, payload, **self.env))
        denied = json.loads(run("bash-guards.py", self.payload("gh run watch 1"), **self.env))["hookSpecificOutput"]
        self.assertEqual(denied["permissionDecision"], "deny")
        self.assertIn("fleet watch ci <sha>", denied["permissionDecisionReason"])
        self.assertEqual(run("bash-guards.py", self.payload("ls"), **self.env), "")

    def test_joins_the_reasons_of_every_denying_guard(self):
        env = {**self.env, **worker_env(self.tmp.name)}
        for _ in range(3):
            guard(self.tmp.name, "PostToolUseFailure", "gh run watch 1", **worker_env(self.tmp.name))
        out = json.loads(run("bash-guards.py", self.payload("gh run watch 1", session_id="s"), **env))
        decision = out["hookSpecificOutput"]
        self.assertEqual(decision["hookEventName"], "PreToolUse")
        self.assertEqual(decision["permissionDecision"], "deny")
        self.assertIn("worker report", decision["permissionDecisionReason"])
        self.assertIn("fleet watch ci <sha>", decision["permissionDecisionReason"])

    def test_one_failing_guard_does_not_drop_another_denial(self):
        env = {"PATH": "", **self.env, "ORCA_TERMINAL_HANDLE": "w1"}

        def raw(command):
            return subprocess.run(
                [sys.executable, str(HERE / "bash-guards.py")],
                input=json.dumps(self.payload(command)),
                capture_output=True,
                check=False,
                text=True,
                env=env,
            )

        denied = raw("gh run watch 1")
        self.assertEqual(denied.returncode, 0, denied.stderr)
        self.assertIn("KeyError", denied.stderr)
        self.assertEqual(json.loads(denied.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")
        quiet = raw("ls")
        self.assertEqual(quiet.returncode, 1)
        self.assertIn("KeyError", quiet.stderr)
        self.assertEqual(quiet.stdout, "")


if __name__ == "__main__":
    unittest.main()
