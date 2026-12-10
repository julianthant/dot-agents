#!/usr/bin/env python3

import json
import os
import sys
import tempfile
from pathlib import Path

from orca_worker import is_worker

FALLBACK_WINDOW = 350_000
POINT_FRACTIONS = ((1, 4), (1, 2), (3, 4))
HANDOFF = (
    "Context limit reached. Finish your current step, write a handoff file, "
    "then run `fleet handoff --file <handoff path>`: it starts your "
    "successor on the same lease and stops this session."
)
USAGE_KEYS = (
    "input_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
)


def window_from(record):
    if not isinstance(record, dict):
        return None
    context = record.get("context_window")
    if not isinstance(context, dict):
        return None
    size = context.get("context_window_size")
    if isinstance(size, bool) or not isinstance(size, (int, float)):
        return None
    if size < 1 or int(size) != size:
        return None
    return int(size)


def read_transcript(path):
    used = 0
    window = None
    try:
        lines = Path(path).read_text().splitlines()
    except OSError:
        return used, window
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        found = window_from(record)
        if found is not None:
            window = found
        if not isinstance(record, dict) or record.get("type") != "assistant":
            continue
        usage = (record.get("message") or {}).get("usage")
        if usage:
            used = sum(usage.get(key) or 0 for key in USAGE_KEYS)
    return used, window


def handoff_at(window):
    raw = os.environ.get("HANDOFF_AT_TOKENS")
    if raw is None:
        limit = window * 4 // 5 if window is not None else FALLBACK_WINDOW
    else:
        limit = int(raw)
    if window is not None:
        limit = min(limit, window - 1)
    return limit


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
    session = payload["session_id"]
    root = Path(os.environ.get("TMPDIR") or tempfile.gettempdir())
    handoff_marker = root / f"context-handoff-{session}"
    if handoff_marker.exists():
        return
    used, transcript_window = read_transcript(payload.get("transcript_path", ""))
    window = window_from(payload)
    if window is None:
        window = transcript_window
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
