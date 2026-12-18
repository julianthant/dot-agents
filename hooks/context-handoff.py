#!/usr/bin/env python3

import json
import os
import re
import sys
import tempfile
from pathlib import Path

from orca_worker import is_worker

FALLBACK_WINDOW = 350_000
TAIL_BYTES = 262_144
POINT_FRACTIONS = ((1, 4), (1, 2), (3, 4))
HANDOFF = (
    "Context limit reached. Finish your current step and bring the progress "
    "journal up to date, so its last entry states the next action. Then run "
    "`fleet handoff --file <progress.md path>`: it starts your successor on "
    "the same lease and stops this session. A reviewer passes its saved "
    "findings file instead."
)
USAGE_KEYS = (
    "input_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
)


def read_window(session):
    config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    try:
        size = int((config / "context-window" / session).read_text(encoding="ascii"))
    except (OSError, ValueError):
        return None
    return size if size > 0 else None


def last_usage(lines):
    for line in reversed(lines):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict) or record.get("type") != "assistant":
            continue
        usage = (record.get("message") or {}).get("usage")
        if usage:
            return sum(usage.get(key) or 0 for key in USAGE_KEYS)
    return None


def read_transcript(path):
    try:
        with open(path, "rb") as stream:
            size = stream.seek(0, os.SEEK_END)
            span = TAIL_BYTES
            while True:
                start = max(0, size - span)
                stream.seek(start)
                lines = stream.read(size - start).split(b"\n")
                used = last_usage(lines[1:] if start else lines)
                if used is not None or not start:
                    return used or 0
                span *= 2
    except OSError:
        return 0


def handoff_at(window):
    backstop = window * 4 // 5 if window is not None else FALLBACK_WINDOW
    raw = os.environ.get("HANDOFF_AT_TOKENS")
    if raw is None:
        return backstop
    limit = int(raw)
    return min(limit, backstop) if window is not None else limit


def budget_points(window, limit):
    base = window if window is not None else FALLBACK_WINDOW
    points = []
    for numerator, denominator in POINT_FRACTIONS:
        point = base * numerator // denominator
        if 0 < point < limit:
            points.append(point)
    return tuple(sorted(set(points)))


def notice(used, window):
    limit = handoff_at(window)
    if used >= limit:
        return "handoff", HANDOFF
    crossed = [point for point in budget_points(window, limit) if point <= used]
    if not crossed:
        return None, None
    base = window if window is not None else FALLBACK_WINDOW
    remaining = base - used
    if remaining < 0:
        remaining = 0
    return str(crossed[-1]), f"Context: {used} tokens used, {remaining} remaining."


def main():
    if not os.environ.get("ORCA_TERMINAL_HANDLE"):
        return
    payload = json.load(sys.stdin)
    session = payload.get("session_id")
    if not isinstance(session, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", session):
        return
    root = Path(os.environ.get("TMPDIR") or tempfile.gettempdir())
    handoff_marker = root / f"context-handoff-{session}"
    if handoff_marker.exists():
        return
    used = read_transcript(payload.get("transcript_path", ""))
    window = read_window(session)
    kind, message = notice(used, window)
    if message is None or not is_worker():
        return
    marker = (
        handoff_marker
        if kind == "handoff"
        else root / f"context-budget-{session}-{kind}"
    )
    if marker.exists():
        return
    try:
        marker.touch(exist_ok=False)
    except FileExistsError:
        return
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PostToolUse",
            "additionalContext": message,
        }
    }))


if __name__ == "__main__":
    main()
