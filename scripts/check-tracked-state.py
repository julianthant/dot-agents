"""Reject runtime state in the Git index while allowing source JSON."""

import os
import re
import subprocess
from pathlib import PurePosixPath


SOURCE_JSON = {
    ".skill-lock.json",
    "hooks/ci-wait.json",
    "hooks/no-local-tests.json",
    "skills/analyze/evals/evals.json",
    "skills/discuss/evals/evals.json",
    "skills/docs/evals/evals.json",
    "skills/skills/evals/evals.json",
    "skills/skills/scripts/upstream.json",
    "skills/status-report/evals/evals.json",
    "skills/ui-style/references/ui-ux-pro-max/data/catalog-summary.json",
    "skills/update/sources.json",
    "skills/video/evals/evals.json",
    "skills/worktree-cleanup/evals/evals.json",
    "skills/write/evals/evals.json",
}
STATE_DIRS = {"roadmap", "backups", ".orca-skill-backups", ".concord"}
STATE_SUFFIXES = re.compile(r"\.(?:db3?|sqlite3?|lock|bak|backup|jsonl?)(?:$|[.-])|~$")


def main():
    entries = subprocess.check_output(["git", "ls-files", "-z"]).split(b"\0")
    failed = False
    for entry in filter(None, entries):
        name = os.fsdecode(entry)
        path = PurePosixPath(name.lower())
        if STATE_DIRS.intersection(path.parts[:-1]) or (
            name not in SOURCE_JSON and STATE_SUFFIXES.search(path.name)
        ):
            print(f"Tracked state: {name}")
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
