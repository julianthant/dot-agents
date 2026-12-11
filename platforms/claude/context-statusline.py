#!/usr/bin/env python3

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path


def save_window(raw):
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        return
    session = payload.get("session_id")
    context = payload.get("context_window")
    if not isinstance(session, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", session):
        return
    if not isinstance(context, dict):
        return
    size = context.get("context_window_size")
    if type(size) is not int or size < 1:
        return
    config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    cache = config / "context-window"
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        snapshot = Path(tmp) / "window"
        snapshot.write_text(str(size), encoding="ascii")
        snapshot.replace(cache / session)


def main():
    raw = sys.stdin.buffer.read()
    try:
        save_window(raw)
    except (OSError, ValueError):
        pass
    if sys.argv[1:]:
        return subprocess.run(sys.argv[1:], input=raw, check=False).returncode
    return 0


if __name__ == "__main__":
    sys.exit(main())
