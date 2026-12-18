#!/usr/bin/env python3
"""Report drift and sync managed Claude settings across ~/.claude and Orca profiles."""

import argparse
import copy
import json
import os
import re
import stat
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TEMPLATE = ROOT / "platforms" / "claude" / "settings.template.json"
MANAGED_KEYS = ("hooks", "skillOverrides", "enabledPlugins")
ORCA_HOOK_MARKER = ".orca/agent-hooks/claude-hook"
HARDCODED_HOME = re.compile(
    r"""(?:^|[\s"'=])(?:/Users/[^/\s"']+|/home/[^/\s"']+|[A-Za-z]:[\\/]+Users[\\/]+[^\\/\s"']+)"""
)


@dataclass(frozen=True)
class TargetReport:
    path: Path
    display: str
    status: str
    details: tuple[str, ...] = ()
    updated: dict | None = None
    error: str | None = None


def contains_hardcoded_home(value: object) -> bool:
    if isinstance(value, str):
        return bool(HARDCODED_HOME.search(value))
    if isinstance(value, list):
        return any(contains_hardcoded_home(item) for item in value)
    if isinstance(value, dict):
        return any(
            contains_hardcoded_home(key) or contains_hardcoded_home(item)
            for key, item in value.items()
        )
    return False


def is_orca_hook(entry: object) -> bool:
    if not isinstance(entry, dict):
        return False
    command = entry.get("command")
    return isinstance(command, str) and ORCA_HOOK_MARKER in command.replace("\\", "/")


def load_template(path: Path) -> dict[str, dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"failed to load template: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("template root must be a JSON object")
    keys = set(data)
    expected = set(MANAGED_KEYS)
    missing = sorted(expected - keys)
    extra = sorted(keys - expected)
    if missing or extra:
        parts = []
        if missing:
            parts.append(f"missing keys: {', '.join(missing)}")
        if extra:
            parts.append(f"unexpected keys: {', '.join(extra)}")
        raise ValueError(f"template keys invalid ({'; '.join(parts)})")
    if contains_hardcoded_home(data):
        raise ValueError("template contains a non-portable home path")

    hooks = data["hooks"]
    if not isinstance(hooks, dict):
        raise ValueError("template hooks must be a JSON object")
    for event, groups in hooks.items():
        if not isinstance(event, str) or not event:
            raise ValueError("template hook event names must be non-empty strings")
        if not isinstance(groups, list):
            raise ValueError(f"template hooks[{event!r}] must be a list")
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                raise ValueError(f"template hooks[{event!r}] entries must be objects with a hooks list")
            for entry in group["hooks"]:
                if not isinstance(entry, dict):
                    raise ValueError(f"template hooks[{event!r}] hook items must be objects")
                if is_orca_hook(entry):
                    raise ValueError("template must not contain Orca-managed hook snippets")

    overrides = data["skillOverrides"]
    if not isinstance(overrides, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in overrides.items()
    ):
        raise ValueError("template skillOverrides must map strings to strings")

    plugins = data["enabledPlugins"]
    if not isinstance(plugins, dict) or not all(
        isinstance(k, str) and isinstance(v, bool) for k, v in plugins.items()
    ):
        raise ValueError("template enabledPlugins must map strings to booleans")

    return data


def orca_groups(groups: object) -> list[dict]:
    if not isinstance(groups, list):
        return []
    kept: list[dict] = []
    for group in groups:
        if not isinstance(group, dict):
            continue
        items = group.get("hooks")
        if not isinstance(items, list):
            continue
        matched = [copy.deepcopy(item) for item in items if is_orca_hook(item)]
        if matched:
            cloned = copy.deepcopy(group)
            cloned["hooks"] = matched
            kept.append(cloned)
    return kept


def merge_hooks(template_hooks: dict, current_hooks: dict) -> dict:
    merged: dict[str, list[dict]] = {}
    for event, template_groups in template_hooks.items():
        combined = copy.deepcopy(template_groups) + orca_groups(current_hooks.get(event))
        if combined:
            merged[event] = combined
    for event, groups in current_hooks.items():
        if event in merged:
            continue
        kept = orca_groups(groups)
        if kept:
            merged[event] = kept
    return merged


def desired_settings(template: dict, current: dict) -> dict:
    updated = copy.deepcopy(current)
    current_hooks = current.get("hooks", {})
    updated["hooks"] = merge_hooks(template["hooks"], current_hooks)
    updated["skillOverrides"] = copy.deepcopy(template["skillOverrides"])
    updated["enabledPlugins"] = copy.deepcopy(template["enabledPlugins"])
    return updated


def describe_drift(current: dict, desired: dict) -> tuple[str, ...]:
    details: list[str] = []
    if "hooks" not in current:
        details.append("hooks: missing")
    elif current["hooks"] != desired["hooks"]:
        cur_hooks = current["hooks"]
        want_hooks = desired["hooks"]
        missing = sorted(event for event in want_hooks if event not in cur_hooks)
        extra = sorted(event for event in cur_hooks if event not in want_hooks)
        changed = sorted(
            event for event in want_hooks if event in cur_hooks and cur_hooks[event] != want_hooks[event]
        )
        parts = []
        if missing:
            parts.append(f"missing ({', '.join(missing)})")
        if extra:
            parts.append(f"extra ({', '.join(extra)})")
        if changed:
            parts.append(f"changed ({', '.join(changed)})")
        details.append(f"hooks: {'; '.join(parts)}")

    for key in ("skillOverrides", "enabledPlugins"):
        if key not in current:
            details.append(f"{key}: missing")
        elif current[key] != desired[key]:
            cur_map = current[key]
            want_map = desired[key]
            added = sum(1 for item in want_map if item not in cur_map)
            removed = sum(1 for item in cur_map if item not in want_map)
            changed = sum(1 for item in want_map if item in cur_map and cur_map[item] != want_map[item])
            details.append(f"{key}: +{added} -{removed} ~{changed}")

    return tuple(details)


def display_path(path: Path, home: Path) -> str:
    for candidate, base in ((path, home), (path.resolve(), home.resolve())):
        try:
            rel = candidate.relative_to(base)
        except ValueError:
            continue
        return "~" if not rel.parts else f"~/{rel.as_posix()}"
    return path.as_posix()


def sanitize_message(text: str, home: Path) -> str:
    for prefix in sorted({str(home), str(home.resolve())}, key=len, reverse=True):
        if prefix and prefix != "/":
            text = text.replace(prefix, "~")
    return text


def default_profiles_dirs(home: Path, use_env: bool) -> list[Path]:
    candidates = [
        home / "Library" / "Application Support" / "orca" / "claude-profiles",
        home / ".config" / "orca" / "claude-profiles",
    ]
    if use_env:
        user_data = os.environ.get("ORCA_USER_DATA_PATH")
        if user_data:
            candidates.insert(0, Path(user_data).expanduser() / "claude-profiles")
        xdg = os.environ.get("XDG_CONFIG_HOME")
        if xdg:
            candidates.append(Path(xdg).expanduser() / "orca" / "claude-profiles")
    seen: set[Path] = set()
    existing: list[Path] = []
    for path in candidates:
        if not path.is_dir():
            continue
        resolved = path.resolve()
        if resolved not in seen:
            seen.add(resolved)
            existing.append(path)
    return existing


def discover_targets(
    home: Path,
    shared: Path | None = None,
    profiles_dir: Path | None = None,
    use_env: bool = False,
) -> list[Path]:
    targets: list[Path] = []
    seen: set[Path] = set()

    def add(path: Path) -> None:
        key = path.resolve() if path.exists() else path.parent.resolve() / path.name
        if key not in seen:
            seen.add(key)
            targets.append(path)

    shared_path = shared if shared is not None else home / ".claude" / "settings.json"
    if shared_path.exists() or shared_path.is_symlink():
        add(shared_path)

    profile_roots = [profiles_dir] if profiles_dir is not None else default_profiles_dirs(home, use_env)
    for root in profile_roots:
        if not root.is_dir():
            continue
        for profile in sorted(root.iterdir()):
            if not profile.is_dir():
                continue
            profile_home = profile / "home"
            settings = profile_home / "settings.json"
            if settings.exists() or settings.is_symlink():
                add(settings)
            elif (profile / "profile.json").is_file() and profile_home.is_dir():
                add(settings)

    return targets


def inspect_target(path: Path, template: dict, home: Path, template_path: Path) -> TargetReport:
    shown = display_path(path, home)
    if path.is_symlink() and not path.exists():
        return TargetReport(path=path, display=shown, status="error", error="broken symlink")
    if path.exists() and not path.is_file():
        return TargetReport(path=path, display=shown, status="error", error="not a regular file")
    if path.exists() and path.resolve() == template_path.resolve():
        return TargetReport(path=path, display=shown, status="error", error="target resolves to template")
    if not path.exists():
        return TargetReport(
            path=path,
            display=shown,
            status="missing",
            details=tuple(f"{key}: missing" for key in MANAGED_KEYS),
            updated=desired_settings(template, {}),
        )
    try:
        current = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return TargetReport(
            path=path,
            display=shown,
            status="error",
            error=sanitize_message(str(exc), home),
        )
    if not isinstance(current, dict):
        return TargetReport(path=path, display=shown, status="error", error="root must be a JSON object")
    for key in MANAGED_KEYS:
        if key in current and not isinstance(current[key], dict):
            return TargetReport(
                path=path,
                display=shown,
                status="error",
                error=f"{key} must be a JSON object",
            )
    desired = desired_settings(template, current)
    details = describe_drift(current, desired)
    if details:
        return TargetReport(path=path, display=shown, status="drift", details=details, updated=desired)
    return TargetReport(path=path, display=shown, status="ok")


def write_json_atomic(path: Path, data: dict, template_path: Path) -> None:
    destination = path.resolve() if path.is_symlink() else path
    if destination.resolve() == template_path.resolve():
        raise ValueError("refusing to overwrite the template file")
    mode = stat.S_IMODE(destination.stat().st_mode) if destination.exists() else 0o600
    payload = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".settings-sync.", suffix=".tmp", dir=destination.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        os.chmod(tmp_path, mode)
        tmp_path.replace(destination)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def plural(count: int, singular: str, plural_word: str) -> str:
    return f"{count} {singular if count == 1 else plural_word}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Report drift or sync managed Claude settings from the single-source template."
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="write managed keys to drifted existing targets (default is a read-only drift report)",
    )
    parser.add_argument("--template", type=Path, default=DEFAULT_TEMPLATE)
    parser.add_argument("--home", type=Path, default=None)
    parser.add_argument("--shared", type=Path, default=None)
    parser.add_argument("--profiles-dir", type=Path, default=None)
    args = parser.parse_args(argv)

    home = args.home.expanduser() if args.home is not None else Path.home()
    use_env = args.home is None
    template_path = args.template.expanduser()

    try:
        template = load_template(template_path)
    except ValueError as exc:
        print(f"error: {sanitize_message(str(exc), home)}", file=sys.stderr)
        return 2

    targets = discover_targets(
        home=home,
        shared=args.shared.expanduser() if args.shared is not None else None,
        profiles_dir=args.profiles_dir.expanduser() if args.profiles_dir is not None else None,
        use_env=use_env,
    )
    if not targets:
        print("no targets found")
        return 0

    reports = [inspect_target(target, template, home, template_path) for target in targets]
    ok_count = 0
    drifted_count = 0
    updated_count = 0
    error_count = 0

    for report in reports:
        if report.status == "error":
            error_count += 1
            print(f"error   {report.display}: {report.error}")
        elif report.status == "ok":
            ok_count += 1
            print(f"ok      {report.display}")
        elif args.apply:
            try:
                assert report.updated is not None
                write_json_atomic(report.path, report.updated, template_path)
            except (OSError, ValueError) as exc:
                error_count += 1
                print(f"error   {report.display}: {sanitize_message(str(exc), home)}")
            else:
                updated_count += 1
                print(f"updated {report.display}")
        else:
            drifted_count += 1
            print(f"{report.status:<7} {report.display}")
            for detail in report.details:
                print(f"  {detail}")

    if args.apply:
        summary = f"summary: {plural(len(reports), 'target', 'targets')}, {ok_count} ok, {updated_count} updated"
    else:
        summary = f"summary: {plural(len(reports), 'target', 'targets')}, {ok_count} ok, {drifted_count} drifted"
    if error_count:
        summary += f", {plural(error_count, 'error', 'errors')}"
    print(summary)

    if error_count:
        return 2
    if not args.apply and drifted_count:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
