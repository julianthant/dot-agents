import contextlib
import copy
import io
import json
import os
import re
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import claude_settings_sync as sync

ORCA_PRE_HOOK = {
    "matcher": "*",
    "hooks": [
        {
            "type": "command",
            "command": 'if [ -x "${HOME-}/.orca/agent-hooks/claude-hook.sh" ]; then /bin/sh "${HOME-}/.orca/agent-hooks/claude-hook.sh"; fi',
            "timeout": 30,
        }
    ],
}

ORCA_POST_COMPACT_HOOK = {
    "hooks": [
        {
            "type": "command",
            "command": 'if [ -x "${HOME-}/.orca/agent-hooks/claude-hook.sh" ]; then /bin/sh "${HOME-}/.orca/agent-hooks/claude-hook.sh"; fi',
            "timeout": 10,
        }
    ]
}


def run_cli(*argv: str) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = sync.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def write_json(path: Path, data: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path


class ClaudeSettingsSyncTest(unittest.TestCase):
    def test_committed_template_is_valid_portable_and_private(self) -> None:
        template = sync.load_template(sync.DEFAULT_TEMPLATE)
        self.assertEqual(tuple(template.keys()), sync.MANAGED_KEYS)

        raw = sync.DEFAULT_TEMPLATE.read_text(encoding="utf-8")
        self.assertFalse(sync.contains_hardcoded_home(template))
        self.assertNotIn(sync.ORCA_HOOK_MARKER, raw)
        for forbidden in ("model", "modelSettings", "autoMode", "permissions", "statusLine", "extraKnownMarketplaces"):
            self.assertNotIn(forbidden, template)

        commands: list[str] = []
        for groups in template["hooks"].values():
            for group in groups:
                for entry in group["hooks"]:
                    cmd = entry.get("command", "")
                    commands.append(cmd)
                    self.assertNotIn("@", cmd)
                    for ref in re.findall(r"~/\.agents/hooks/([A-Za-z0-9_.-]+)", cmd):
                        self.assertTrue((sync.ROOT / "hooks" / ref).is_file(), f"missing repo hook: {ref}")

        self.assertIn("python3 ~/.agents/hooks/bash-guards.py", commands)
        self.assertIn("python3 ~/.agents/hooks/context-handoff.py", commands)
        self.assertIn("python3 ~/.agents/hooks/repeat-failure-guard.py", commands)
        self.assertIn("~/.config/iterm2/cc-status", commands)
        self.assertIn('node "$HOME/.claude/hooks/read-guard.mjs"', commands)

        for value in template["skillOverrides"].values():
            self.assertNotIn("@", value)

    def test_drift_report_is_read_only_and_hides_private_paths(self) -> None:
        template = sync.load_template(sync.DEFAULT_TEMPLATE)
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "Users" / "example-user"
            shared_hooks = copy.deepcopy(template["hooks"])
            shared_hooks["Notification"][0]["hooks"][0]["command"] = "/Users/example-user/.config/iterm2/cc-status"
            shared_hooks["PreToolUse"].append(copy.deepcopy(ORCA_PRE_HOOK))
            shared_hooks["PostCompact"] = [copy.deepcopy(ORCA_POST_COMPACT_HOOK)]

            shared_path = write_json(
                home / ".claude" / "settings.json",
                {
                    "model": "claude-shared-model",
                    "modelSettings": {"claude-shared-model": {"effortLevel": "high"}},
                    "autoMode": {"environment": ["private-org-secret"]},
                    "hooks": shared_hooks,
                    "skillOverrides": copy.deepcopy(template["skillOverrides"]),
                    "enabledPlugins": copy.deepcopy(template["enabledPlugins"]),
                },
            )

            profiles = home / "Library" / "Application Support" / "orca" / "claude-profiles"
            profile_drifted = write_json(
                profiles / "profile-alpha" / "home" / "settings.json",
                {
                    "model": "claude-profile-alpha",
                    "theme": "dark",
                    "hooks": {
                        "PreToolUse": [
                            {
                                "matcher": "Bash",
                                "hooks": [{"type": "command", "command": "python3 ~/.agents/hooks/ci-wait.py"}],
                            }
                        ]
                    },
                },
            )
            profile_missing_home = profiles / "profile-beta" / "home"
            profile_missing_home.mkdir(parents=True)
            write_json(profiles / "profile-beta" / "profile.json", {"version": 1})

            (profiles / "orphan-dir" / "home").mkdir(parents=True)
            (profiles / "selected-host").write_text("profile-alpha\n", encoding="utf-8")

            before_shared = shared_path.read_bytes()
            before_alpha = profile_drifted.read_bytes()

            code, out, err = run_cli("--home", str(home))
            self.assertEqual(code, 1)
            self.assertEqual(err, "")
            self.assertEqual(shared_path.read_bytes(), before_shared)
            self.assertEqual(profile_drifted.read_bytes(), before_alpha)
            self.assertFalse((profile_missing_home / "settings.json").exists())
            self.assertFalse((profiles / "orphan-dir" / "home" / "settings.json").exists())

            self.assertNotIn(str(home), out)
            self.assertNotIn("example-user", out)
            self.assertNotIn("private-org-secret", out)
            self.assertNotIn("orphan-dir", out)
            self.assertNotIn("selected-host", out)
            self.assertIn("drift   ~/.claude/settings.json", out)
            self.assertIn("hooks: changed (Notification)", out)
            self.assertIn("drift   ~/Library/Application Support/orca/claude-profiles/profile-alpha/home/settings.json", out)
            self.assertIn("skillOverrides: missing", out)
            self.assertIn("enabledPlugins: missing", out)
            self.assertIn("missing ~/Library/Application Support/orca/claude-profiles/profile-beta/home/settings.json", out)
            self.assertIn("summary: 3 targets, 0 ok, 3 drifted", out)

    def test_apply_syncs_managed_keys_and_preserves_profile_settings_and_orca_hooks(self) -> None:
        template = sync.load_template(sync.DEFAULT_TEMPLATE)
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            shared_hooks = copy.deepcopy(template["hooks"])
            shared_hooks["PreToolUse"][0]["hooks"][0]["command"] = "/Users/example-user/.config/iterm2/cc-status"
            shared_hooks["PreToolUse"].append(copy.deepcopy(ORCA_PRE_HOOK))
            shared_hooks["PostCompact"] = [copy.deepcopy(ORCA_POST_COMPACT_HOOK)]

            shared_path = write_json(
                home / ".claude" / "settings.json",
                {
                    "$schema": "https://json.schemastore.org/claude-code-settings.json",
                    "model": "model-shared",
                    "modelSettings": {"model-shared": {"effortLevel": "high"}},
                    "permissions": {"defaultMode": "auto"},
                    "hooks": shared_hooks,
                    "skillOverrides": {"stale-skill": "off"},
                    "enabledPlugins": {"context7@claude-plugins-official": False, "stale@demo": True},
                    "statusLine": {"type": "command", "command": "statusline"},
                },
            )
            os.chmod(shared_path, 0o600)

            profiles = home / "Library" / "Application Support" / "orca" / "claude-profiles"
            alpha_path = write_json(
                profiles / "profile-alpha" / "home" / "settings.json",
                {
                    "model": "model-alpha",
                    "modelSettings": {"model-alpha": {"effortLevel": "low"}},
                    "customField": {"keep": [1, 2, 3]},
                    "hooks": {
                        "PreToolUse": [
                            {
                                "matcher": "Bash",
                                "hooks": [{"type": "command", "command": "python3 ~/.agents/hooks/ci-wait.py"}],
                            },
                            copy.deepcopy(ORCA_PRE_HOOK),
                        ],
                        "PostCompact": [copy.deepcopy(ORCA_POST_COMPACT_HOOK)],
                        "LegacyEvent": [
                            {"hooks": [{"type": "command", "command": "echo old"}]}
                        ],
                    },
                },
            )
            beta_path = write_json(
                profiles / "profile-beta" / "home" / "settings.json",
                {
                    "theme": "light",
                    "tui": "fullscreen",
                    "hooks": {
                        "PreToolUse": [
                            {
                                "matcher": "Bash",
                                "hooks": [{"type": "command", "command": "python3 ~/.agents/hooks/ci-wait.py"}],
                            }
                        ]
                    },
                },
            )
            gamma_home = profiles / "profile-gamma" / "home"
            gamma_home.mkdir(parents=True)
            write_json(profiles / "profile-gamma" / "profile.json", {"version": 1})

            code, out, err = run_cli("--home", str(home), "--apply")
            self.assertEqual(code, 0)
            self.assertEqual(err, "")
            self.assertIn("summary: 4 targets, 0 ok, 4 updated", out)

            self.assertEqual(stat.S_IMODE(shared_path.stat().st_mode), 0o600)

            shared_after = json.loads(shared_path.read_text(encoding="utf-8"))
            self.assertEqual(shared_after["model"], "model-shared")
            self.assertEqual(shared_after["modelSettings"], {"model-shared": {"effortLevel": "high"}})
            self.assertEqual(shared_after["permissions"], {"defaultMode": "auto"})
            self.assertEqual(shared_after["statusLine"], {"type": "command", "command": "statusline"})
            self.assertEqual(shared_after["skillOverrides"], template["skillOverrides"])
            self.assertEqual(shared_after["enabledPlugins"], template["enabledPlugins"])
            self.assertEqual(shared_after["hooks"]["PreToolUse"][-1], ORCA_PRE_HOOK)
            self.assertEqual(shared_after["hooks"]["PostCompact"], [ORCA_POST_COMPACT_HOOK])
            self.assertEqual(
                shared_after["hooks"]["PreToolUse"][:-1],
                template["hooks"]["PreToolUse"],
            )

            alpha_after = json.loads(alpha_path.read_text(encoding="utf-8"))
            self.assertEqual(alpha_after["model"], "model-alpha")
            self.assertEqual(alpha_after["modelSettings"], {"model-alpha": {"effortLevel": "low"}})
            self.assertEqual(alpha_after["customField"], {"keep": [1, 2, 3]})
            self.assertEqual(alpha_after["skillOverrides"], template["skillOverrides"])
            self.assertEqual(alpha_after["enabledPlugins"], template["enabledPlugins"])
            self.assertEqual(alpha_after["hooks"]["PreToolUse"][-1], ORCA_PRE_HOOK)
            self.assertEqual(alpha_after["hooks"]["PostCompact"], [ORCA_POST_COMPACT_HOOK])
            self.assertNotIn("LegacyEvent", alpha_after["hooks"])
            self.assertNotIn("ci-wait.py", json.dumps(alpha_after["hooks"]))

            beta_after = json.loads(beta_path.read_text(encoding="utf-8"))
            self.assertEqual(beta_after["theme"], "light")
            self.assertEqual(beta_after["tui"], "fullscreen")
            self.assertNotIn("model", beta_after)
            self.assertEqual(beta_after["hooks"], template["hooks"])
            self.assertEqual(beta_after["skillOverrides"], template["skillOverrides"])
            self.assertEqual(beta_after["enabledPlugins"], template["enabledPlugins"])

            gamma_after = json.loads((gamma_home / "settings.json").read_text(encoding="utf-8"))
            self.assertEqual(gamma_after, template)

            check_code, check_out, _ = run_cli("--home", str(home))
            self.assertEqual(check_code, 0)
            self.assertIn("summary: 4 targets, 4 ok, 0 drifted", check_out)

            second_code, second_out, _ = run_cli("--home", str(home), "--apply")
            self.assertEqual(second_code, 0)
            self.assertIn("summary: 4 targets, 4 ok, 0 updated", second_out)

    def test_does_not_create_missing_profiles_or_directories(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            empty_home = Path(tmp) / "empty-home"
            empty_home.mkdir()
            code, out, err = run_cli("--home", str(empty_home), "--apply")
            self.assertEqual(code, 0)
            self.assertEqual(err, "")
            self.assertEqual(out.strip(), "no targets found")
            self.assertEqual(list(empty_home.iterdir()), [])

            partial_home = Path(tmp) / "partial-home"
            profiles = partial_home / "Library" / "Application Support" / "orca" / "claude-profiles"
            (profiles / "no-profile-json" / "home").mkdir(parents=True)
            write_json(profiles / "no-home-dir" / "profile.json", {"version": 1})

            code2, out2, err2 = run_cli("--home", str(partial_home), "--apply")
            self.assertEqual(code2, 0)
            self.assertEqual(err2, "")
            self.assertEqual(out2.strip(), "no targets found")
            self.assertFalse((partial_home / ".claude").exists())
            self.assertFalse((profiles / "no-profile-json" / "home" / "settings.json").exists())
            self.assertFalse((profiles / "no-home-dir" / "home").exists())

    def test_linux_xdg_layout_and_explicit_overrides(self) -> None:
        template = sync.load_template(sync.DEFAULT_TEMPLATE)
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            linux_profile = write_json(
                home / ".config" / "orca" / "claude-profiles" / "profile-linux" / "home" / "settings.json",
                {"model": "model-linux"},
            )
            code, out, _ = run_cli("--home", str(home), "--apply")
            self.assertEqual(code, 0)
            self.assertIn("updated ~/.config/orca/claude-profiles/profile-linux/home/settings.json", out)
            data = json.loads(linux_profile.read_text(encoding="utf-8"))
            self.assertEqual(data["model"], "model-linux")
            self.assertEqual(data["hooks"], template["hooks"])

            custom_shared = write_json(Path(tmp) / "custom" / "shared.json", {"model": "m-shared"})
            custom_profiles = Path(tmp) / "custom-profiles"
            custom_profile = write_json(
                custom_profiles / "p1" / "home" / "settings.json",
                {"model": "m-p1"},
            )
            code2, _, _ = run_cli(
                "--home",
                str(home),
                "--shared",
                str(custom_shared),
                "--profiles-dir",
                str(custom_profiles),
                "--apply",
            )
            self.assertEqual(code2, 0)
            self.assertEqual(json.loads(custom_shared.read_text(encoding="utf-8"))["hooks"], template["hooks"])
            self.assertEqual(json.loads(custom_profile.read_text(encoding="utf-8"))["hooks"], template["hooks"])

    def test_home_flag_ignores_host_orca_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            isolated_home = Path(tmp) / "isolated"
            isolated_home.mkdir()
            host_orca = Path(tmp) / "host-orca"
            host_profile = write_json(
                host_orca / "claude-profiles" / "live" / "home" / "settings.json",
                {"model": "untouched"},
            )
            before = host_profile.read_bytes()
            with mock.patch.dict(os.environ, {"ORCA_USER_DATA_PATH": str(host_orca)}):
                code, out, _ = run_cli("--home", str(isolated_home), "--apply")
            self.assertEqual(code, 0)
            self.assertEqual(out.strip(), "no targets found")
            self.assertEqual(host_profile.read_bytes(), before)

    def test_malformed_target_and_invalid_template_fail_safely(self) -> None:
        template = sync.load_template(sync.DEFAULT_TEMPLATE)
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            bad_json = home / ".claude" / "settings.json"
            bad_json.parent.mkdir(parents=True)
            bad_json.write_text("{not-json", encoding="utf-8")

            profiles = home / "Library" / "Application Support" / "orca" / "claude-profiles"
            bad_hooks = write_json(profiles / "p-bad" / "home" / "settings.json", {"hooks": []})
            good_profile = write_json(profiles / "p-good" / "home" / "settings.json", {"model": "m1"})

            code, out, _ = run_cli("--home", str(home))
            self.assertEqual(code, 2)
            self.assertIn("error   ~/.claude/settings.json:", out)
            self.assertIn("hooks must be a JSON object", out)
            self.assertIn("drift   ~/Library/Application Support/orca/claude-profiles/p-good/home/settings.json", out)

            apply_code, apply_out, _ = run_cli("--home", str(home), "--apply")
            self.assertEqual(apply_code, 2)
            self.assertIn("updated ~/Library/Application Support/orca/claude-profiles/p-good/home/settings.json", apply_out)
            self.assertEqual(bad_json.read_text(encoding="utf-8"), "{not-json")
            self.assertEqual(json.loads(bad_hooks.read_text(encoding="utf-8")), {"hooks": []})
            self.assertEqual(json.loads(good_profile.read_text(encoding="utf-8"))["hooks"], template["hooks"])

            bad_template_extra = write_json(
                Path(tmp) / "bad-extra.json",
                {**copy.deepcopy(template), "model": "not-allowed"},
            )
            t_code, _, t_err = run_cli("--home", str(home), "--template", str(bad_template_extra))
            self.assertEqual(t_code, 2)
            self.assertIn("unexpected keys: model", t_err)

            bad_hooks_path = copy.deepcopy(template)
            bad_hooks_path["hooks"]["Stop"][0]["hooks"][0]["command"] = "/Users/example-user/.config/iterm2/cc-status"
            bad_template_path = write_json(Path(tmp) / "bad-path.json", bad_hooks_path)
            p_code, _, p_err = run_cli("--home", str(home), "--template", str(bad_template_path))
            self.assertEqual(p_code, 2)
            self.assertIn("non-portable home path", p_err)

            bad_hooks_orca = copy.deepcopy(template)
            bad_hooks_orca["hooks"]["PreToolUse"].append(copy.deepcopy(ORCA_PRE_HOOK))
            bad_template_orca = write_json(Path(tmp) / "bad-orca.json", bad_hooks_orca)
            o_code, _, o_err = run_cli("--home", str(home), "--template", str(bad_template_orca))
            self.assertEqual(o_code, 2)
            self.assertIn("Orca-managed hook", o_err)

    def test_symlink_preservation_and_template_overwrite_guard(self) -> None:
        template = sync.load_template(sync.DEFAULT_TEMPLATE)
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            real_file = write_json(Path(tmp) / "real-settings.json", {"model": "linked-model"})
            link_path = home / ".claude" / "settings.json"
            link_path.parent.mkdir(parents=True)
            link_path.symlink_to(real_file)

            code, _, _ = run_cli("--home", str(home), "--apply")
            self.assertEqual(code, 0)
            self.assertTrue(link_path.is_symlink())
            self.assertEqual(link_path.resolve(), real_file.resolve())
            updated = json.loads(real_file.read_text(encoding="utf-8"))
            self.assertEqual(updated["model"], "linked-model")
            self.assertEqual(updated["hooks"], template["hooks"])

            local_template = write_json(Path(tmp) / "template.json", template)
            link_path.unlink()
            link_path.symlink_to(local_template)
            guard_code, guard_out, _ = run_cli("--home", str(home), "--template", str(local_template), "--apply")
            self.assertEqual(guard_code, 2)
            self.assertIn("target resolves to template", guard_out)
            with self.assertRaises(ValueError):
                sync.write_json_atomic(link_path, template, local_template)

    def test_apply_inspects_each_target_fresh_after_earlier_writes(self) -> None:
        template = sync.load_template(sync.DEFAULT_TEMPLATE)
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            shared_path = write_json(home / ".claude" / "settings.json", {"model": "model-shared"})
            profiles = home / "Library" / "Application Support" / "orca" / "claude-profiles"
            alpha_path = write_json(
                profiles / "profile-alpha" / "home" / "settings.json",
                {"model": "model-old", "custom": "keep"},
            )

            real_apply = sync.apply_report

            def apply_and_edit_profile(report: sync.TargetReport, template_path: Path) -> None:
                real_apply(report, template_path)
                if report.path == shared_path:
                    write_json(alpha_path, {"model": "model-updated", "custom": "keep"})

            with mock.patch.object(sync, "apply_report", side_effect=apply_and_edit_profile):
                code, out, err = run_cli("--home", str(home), "--apply")

            self.assertEqual(code, 0)
            self.assertEqual(err, "")
            self.assertIn("summary: 2 targets, 0 ok, 2 updated", out)
            alpha_after = json.loads(alpha_path.read_text(encoding="utf-8"))
            self.assertEqual(alpha_after["model"], "model-updated")
            self.assertEqual(alpha_after["custom"], "keep")
            self.assertEqual(alpha_after["hooks"], template["hooks"])
            self.assertEqual(alpha_after["skillOverrides"], template["skillOverrides"])
            self.assertEqual(alpha_after["enabledPlugins"], template["enabledPlugins"])

    def test_apply_refuses_stale_and_disappeared_targets(self) -> None:
        template = sync.load_template(sync.DEFAULT_TEMPLATE)
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            profiles = home / "Library" / "Application Support" / "orca" / "claude-profiles"
            alpha_path = write_json(profiles / "p-alpha" / "home" / "settings.json", {"model": "model-old"})
            gone_path = write_json(profiles / "p-gone" / "home" / "settings.json", {"model": "model-gone"})
            good_path = write_json(profiles / "p-good" / "home" / "settings.json", {"model": "model-good"})

            real_inspect = sync.inspect_target

            def inspect_with_race(path: Path, tmpl: dict, h: Path, tpath: Path) -> sync.TargetReport:
                report = real_inspect(path, tmpl, h, tpath)
                if path == alpha_path:
                    write_json(alpha_path, {"model": "model-new", "note": "fresh"})
                elif path == gone_path:
                    gone_path.unlink()
                return report

            with mock.patch.object(sync, "inspect_target", side_effect=inspect_with_race):
                code, out, _ = run_cli("--home", str(home), "--apply")

            self.assertEqual(code, 2)
            self.assertIn("target changed before write", out)
            self.assertIn("target disappeared before write", out)
            self.assertIn("updated ~/Library/Application Support/orca/claude-profiles/p-good/home/settings.json", out)
            self.assertEqual(
                json.loads(alpha_path.read_text(encoding="utf-8")),
                {"model": "model-new", "note": "fresh"},
            )
            self.assertFalse(gone_path.exists())
            good_after = json.loads(good_path.read_text(encoding="utf-8"))
            self.assertEqual(good_after["model"], "model-good")
            self.assertEqual(good_after["hooks"], template["hooks"])
            self.assertEqual(list(alpha_path.parent.glob(".settings-sync.*.tmp")), [])

            replace_path = write_json(profiles / "p-replace" / "home" / "settings.json", {"model": "v1"})
            replace_report = sync.inspect_target(replace_path, template, home, sync.DEFAULT_TEMPLATE)
            incoming = write_json(replace_path.parent / "incoming.json", {"model": "v2"})
            incoming.replace(replace_path)
            with self.assertRaisesRegex(ValueError, "target changed before write"):
                sync.apply_report(replace_report, sync.DEFAULT_TEMPLATE)
            self.assertEqual(json.loads(replace_path.read_text(encoding="utf-8")), {"model": "v2"})

            missing_home = profiles / "p-missing" / "home"
            missing_home.mkdir(parents=True)
            write_json(profiles / "p-missing" / "profile.json", {"version": 1})
            missing_path = missing_home / "settings.json"
            missing_report = sync.inspect_target(missing_path, template, home, sync.DEFAULT_TEMPLATE)
            self.assertEqual(missing_report.status, "missing")

            victim = write_json(Path(tmp) / "victim.json", {"keep": True})
            victim_bytes = victim.read_bytes()
            missing_path.symlink_to(victim)
            with self.assertRaisesRegex(ValueError, "target appeared before write"):
                sync.apply_report(missing_report, sync.DEFAULT_TEMPLATE)
            self.assertEqual(victim.read_bytes(), victim_bytes)

            missing_path.unlink()
            write_json(missing_path, {"model": "appeared"})
            with self.assertRaisesRegex(ValueError, "target appeared before write"):
                sync.apply_report(missing_report, sync.DEFAULT_TEMPLATE)
            self.assertEqual(json.loads(missing_path.read_text(encoding="utf-8")), {"model": "appeared"})
            self.assertEqual(list(missing_home.glob(".settings-sync.*.tmp")), [])

    def test_apply_refuses_retargeted_and_swapped_symlinks(self) -> None:
        template = sync.load_template(sync.DEFAULT_TEMPLATE)
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            file_a = write_json(Path(tmp) / "file-a.json", {"model": "a"})
            file_b = write_json(Path(tmp) / "file-b.json", {"model": "b"})
            victim = write_json(Path(tmp) / "victim.json", {"model": "victim"})
            file_a_bytes = file_a.read_bytes()
            file_b_bytes = file_b.read_bytes()
            victim_bytes = victim.read_bytes()

            link_path = home / ".claude" / "settings.json"
            link_path.parent.mkdir(parents=True)
            link_path.symlink_to(file_a)

            real_inspect = sync.inspect_target

            def inspect_and_retarget(path: Path, tmpl: dict, h: Path, tpath: Path) -> sync.TargetReport:
                report = real_inspect(path, tmpl, h, tpath)
                if path == link_path:
                    link_path.unlink()
                    link_path.symlink_to(file_b)
                return report

            with mock.patch.object(sync, "inspect_target", side_effect=inspect_and_retarget):
                code, out, _ = run_cli("--home", str(home), "--apply")

            self.assertEqual(code, 2)
            self.assertIn("target symlink retargeted before write", out)
            self.assertEqual(file_a.read_bytes(), file_a_bytes)
            self.assertEqual(file_b.read_bytes(), file_b_bytes)
            self.assertEqual(list(Path(tmp).glob(".settings-sync.*.tmp")), [])

            reg_path = write_json(home / "reg.json", {"model": "reg"})
            reg_report = sync.inspect_target(reg_path, template, home, sync.DEFAULT_TEMPLATE)
            reg_path.unlink()
            reg_path.symlink_to(victim)
            with self.assertRaisesRegex(ValueError, "target symlink state changed before write"):
                sync.apply_report(reg_report, sync.DEFAULT_TEMPLATE)
            self.assertEqual(victim.read_bytes(), victim_bytes)

            link_c = home / "link-c.json"
            link_c.symlink_to(file_a)
            report_c = sync.inspect_target(link_c, template, home, sync.DEFAULT_TEMPLATE)
            link_c.unlink()
            write_json(link_c, {"model": "now-regular"})
            with self.assertRaisesRegex(ValueError, "target symlink state changed before write"):
                sync.apply_report(report_c, sync.DEFAULT_TEMPLATE)
            self.assertEqual(json.loads(link_c.read_text(encoding="utf-8")), {"model": "now-regular"})
            self.assertEqual(file_a.read_bytes(), file_a_bytes)

            mid = Path(tmp) / "mid.json"
            mid.symlink_to(file_a)
            chain = home / "chain.json"
            chain.symlink_to(mid)
            report_d = sync.inspect_target(chain, template, home, sync.DEFAULT_TEMPLATE)
            mid.unlink()
            mid.symlink_to(victim)
            with self.assertRaisesRegex(ValueError, "target symlink retargeted before write"):
                sync.apply_report(report_d, sync.DEFAULT_TEMPLATE)
            self.assertEqual(victim.read_bytes(), victim_bytes)
            self.assertEqual(file_a.read_bytes(), file_a_bytes)


if __name__ == "__main__":
    unittest.main()
