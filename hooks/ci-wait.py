#!/usr/bin/env python3
"""Route fleet shell-tool GitHub reads through the roadmap."""

import json
from pathlib import PurePosixPath
import re
import shlex
import sys
from urllib.parse import urlsplit

from orca_worker import is_worker

WRITES = {
    "pr": {"create", "merge", "edit", "ready", "close", "reopen", "review"},
    "issue": {"create", "comment", "edit", "close", "reopen"},
    "project": {"item-add", "item-edit", "item-delete", "item-archive"},
    "auth": {"git-credential", "setup-git"},
    "workflow": {"run", "enable", "disable"},
    "run": {"cancel", "rerun", "delete"},
}
RUNS = "/runs?repo=<repo>"
JOBS = "/jobs?repo=<repo>&id=<run-id>&attempt=<attempt>"
LOG = "/failed-job-log?repo=<repo>&id=<run-id>&attempt=<attempt>"
ISSUE = "/issues?number=<issue> or /agent-issues?number=<issue>"
COMMENTS = "/comments?repo=<repo>&number=<issue>&page=1"
PR = "/prs?repo=<repo>&number=<pr>"
CI_WAIT = "Use ~/.agents/skills/dev-auto/scripts/ci-wait <sha|branch> to wait for task CI."
SEPARATORS = ";&|()\n`"


def gh_commands(command):
    # shortcut: handles direct shell invocations, use a shell parser if the fleet needs to inspect embedded programs.
    shell = shlex.shlex(command, posix=True, punctuation_chars=SEPARATORS)
    shell.whitespace = " \t\r"
    shell.whitespace_split = True
    words = []
    for token in [*shell, ";"]:
        if not token or any(char not in SEPARATORS for char in token):
            words.append(token)
            continue
        while words and (words[0] in ("command", "exec", "env", "time", "!", "if", "elif",
                                     "then", "else", "do", "while", "until", "{")
                         or re.match(r"[A-Za-z_][A-Za-z_0-9]*=", words[0])):
            words.pop(0)
        if words and PurePosixPath(words[0]).name in ("gh", "gh.exe"):
            yield words[1:]
        words = []


def repo_options(args):
    while args and (args[0] in ("-R", "--repo") or args[0].startswith(("-R", "--repo="))):
        args = args[2:] if args[0] in ("-R", "--repo") else args[1:]
    if len(args) > 1 and (args[1] in ("-R", "--repo") or args[1].startswith(("-R", "--repo="))):
        return [args[0], *repo_options(args[1:])]
    return args


def api_request(args):
    method = ""
    endpoints = []
    options = iter(args)
    for arg in options:
        if arg == "--":
            endpoints.extend(options)
            break
        flag, equals, value = arg.partition("=")
        if flag.startswith("-X") and flag != "-X":
            method = arg[2:]
        elif flag in ("-X", "--method"):
            method = value if equals else next(options, "")
        elif flag in ("-f", "-F", "-H", "-q", "-t", "--field", "--raw-field", "--header", "--jq",
                      "--template", "--input", "--hostname", "--preview", "--cache"):
            if not equals:
                next(options, None)
        elif not arg.startswith("-"):
            endpoints.append(arg)
    path = urlsplit(endpoints[0]).path.strip("/") if endpoints else ""
    return method.upper() if len(endpoints) == 1 else "", path


def api_route(args):
    method, path = api_request(args)
    if path and path != "graphql" and method in ("POST", "PATCH", "PUT", "DELETE"):
        return None
    if re.search(r"/actions/jobs/\d+/logs$", path):
        return LOG
    if "/actions/" in path:
        if "/jobs" in path:
            return JOBS
        if "/workflows/full.yml/" in path:
            return "/full-runs"
        return RUNS + "&id=<run-id> or " + RUNS + "&branch=<branch>"
    if re.search(r"/issues/\d+/comments$", path):
        return COMMENTS
    if "/issues" in path:
        return ISSUE
    if re.search(r"/pulls/\d+(?:/|$)", path):
        return PR
    if "/pulls" in path:
        return "/prs"
    return "/status for the available GitHub data"


def read_route(args):
    args = repo_options(args)
    category, action = (args + ["", ""])[:2]
    if not category or category in ("--version", "--help", "-h", "help", "completion"):
        return None
    if category == "api":
        return api_route(args[1:])
    if action in WRITES.get(category, ()):
        return None
    if category == "run":
        if "full.yml" in args or any(arg.endswith("=full.yml") for arg in args):
            return "/full-runs"
        if action == "view" and any(arg in ("--log", "--log-failed") for arg in args):
            return LOG
        if action in ("view", "watch"):
            return RUNS + "&id=<run-id>"
        return RUNS + "&branch=<branch> or " + RUNS + "&sha=<sha>"
    if category == "issue":
        return ISSUE if action == "view" else "/issues or /agent-issues"
    if category == "pr":
        return PR if action in ("view", "checks", "diff", "checkout") else "/prs"
    if category == "project":
        return "/project"
    return "/status for the available GitHub data"


def main():
    try:
        event = json.load(sys.stdin)
        if event.get("tool_name") != "Bash":
            return
        commands = list(gh_commands((event.get("tool_input") or {}).get("command", "")))
        reason = ""
        for args in commands:
            words = repo_options(args)
            if words[:2] == ["run", "watch"] or (words[:2] == ["pr", "checks"]
                    and any(arg in ("--watch", "--watch=true", "-w") for arg in words)):
                reason = f"CI uses the roadmap. {CI_WAIT}"
                break
        route = next((route for args in commands if (route := read_route(args))), None)
        if route and is_worker():
            reason = f"Fleet GitHub reads use the roadmap. Request {route} from ROADMAP_URL."
    except ValueError:
        return
    if reason:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }}))


if __name__ == "__main__":
    main()
