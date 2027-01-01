#!/usr/bin/env python3
import json
from pathlib import PurePosixPath
import re
import shlex
import sys

from shell_commands import shell_commands

REASON = ("Run tests, typecheck, and lint for task work in GitHub task CI only. "
          "Read the result once with gh pr checks.")
TOOLS = {"vitest", "tsc", "oxlint", "eslint", "knip", "jscpd"}
SCRIPT = re.compile(r"(?:test|typecheck|lint|check)", re.I)
PACKAGE = {"npm", "pnpm", "yarn", "bun"}
WRAPPERS = {"npx", "pnpx", "bunx", "sudo", "nohup", "xargs", "nice", "timeout", "caffeinate", "arch"}
INTERPRETERS = {"node", "bun", "deno", "tsx", "ts-node"}
SHELLS = {"sh", "bash", "zsh"}
EXEC = {"exec", "x", "dlx"}


def tool(word):
    name = PurePosixPath(word).name
    return re.sub(r"\.(?:m?js|cjs|ts|cmd)$", "", name)


def runs_tests(words):
    while words:
        head = tool(words[0])
        rest = words[1:]
        if head in TOOLS:
            return True
        if head == "playwright":
            return "test" in rest
        if head in SHELLS:
            return "-c" in rest[:-1] and blocked(rest[rest.index("-c") + 1])
        if head in PACKAGE:
            sub = next((w for w in rest if not w.startswith("-")), "")
            tail = rest[rest.index(sub) + 1:] if sub else []
            if sub in ("test", "t", "tst"):
                return True
            if sub in ("run", "run-script", "run-s", "run-p"):
                name = next((w for w in tail if not w.startswith("-")), "")
                return bool(SCRIPT.match(name))
            if sub in EXEC:
                words = tail
                continue
            return head in ("pnpm", "yarn", "bun") and bool(SCRIPT.match(sub))
        if head in WRAPPERS or head in INTERPRETERS or words[0].startswith("-") or words[0].isdigit() or "=" in words[0]:
            words = rest
            continue
        return False
    return False


def blocked(command):
    try:
        return any(runs_tests(words) for words in shell_commands(command))
    except ValueError:
        return False


def main():
    try:
        event = json.load(sys.stdin)
        command = (event.get("tool_input") or {}).get("command", "")
    except (ValueError, AttributeError):
        return
    if sys.platform == "darwin" and event.get("tool_name") == "Bash" and blocked(command):
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": REASON,
        }}))


if __name__ == "__main__":
    main()
