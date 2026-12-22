#!/usr/bin/env python3
"""Route tracked GitHub reads and CI waits through Fleet, with one-shot PR exceptions.

PR view and checks require a number or pull URL and accept --json, --jq,
--template and -R/--repo. PR view also accepts --comments.
"""

from contextlib import suppress
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess
import sys
import time
from urllib.parse import urlsplit


WRITES = {
    "pr": {"create", "comment", "merge", "edit", "ready", "close", "reopen", "review"},
    "issue": {"create", "comment", "edit", "close", "reopen"},
    "project": {"item-add", "item-edit", "item-delete", "item-archive"},
    "auth": {"git-credential", "setup-git"},
    "workflow": {"run", "enable", "disable"},
    "run": {"cancel", "rerun", "delete"},
}
RUNS = "/api/runs?repo=<repo>"
ISSUES = "/api/issues?repo=<repo>"
ISSUE = ISSUES + "&number=<issue>"
PULLS = "/api/pulls?repo=<repo>"
SERVED = {"julianthant/hr-relay", "julianthant/dot-agents", "julianthant/agentic-loop"}
SHELL_TOOLS = {"Bash", "run_terminal_command", "run_terminal_cmd"}
SLUG = re.compile(r"([^/:]+)/([^/]+?)(?:\.git)?/*$")
ITEM_URL = re.compile(r"https?://github\.com/([\w.-]+/[\w.-]+)/(issues|pull)/[0-9]+/?(?:[?#].*)?$", re.I)
FLEET_POLICY = Path("/etc/codex/requirements.toml")
FLEET_TIMEOUT = 5
CI_WAIT = "Use fleet watch ci <sha> to wait for task CI."
SEPARATORS = ";&|()\n`"
FIELD_FLAGS = ("-f", "-F", "--field", "--raw-field")
FORMAT_FLAGS = ("-q", "-t", "--jq", "--template")
GRAPHQL_TOKENS = re.compile(r'"""(?:\\.|(?!""").)*"""|"(?:\\.|[^"\\])*"|#[^\r\n]*|[A-Za-z_]\w*|[{}()[\]@]', re.S)
SHELL_QUOTED = r"'[^']*'|\"(?:\\[\s\S]|[^\"\\])*\""
SHELL_TOKENS = re.compile(
    rf"(?P<comment>\#[^\n]*)|(?P<redirect>&>>?|[0-9]*(?:<<<|<<-?|>>|<>|[<>][&|]?))"
    rf"|(?P<separator>[{re.escape(SEPARATORS)}])"
    rf"|(?P<word>(?:{SHELL_QUOTED}|\\[\s\S]|[^ \t\r<>'\"\\{re.escape(SEPARATORS)}])+)"
    r"|(?P<invalid>[^ \t\r])"
)
HEREDOC_TOKENS = re.compile(
    rf"""{SHELL_QUOTED}|\\[\s\S]|(?<![^ \t\n;&|()])\#[^\n]*|(?P<newline>\n)"""
    rf"""|(?<!<)<<(?!<)(?P<tabs>-?)[ \t]*(?P<delimiter>(?:{SHELL_QUOTED}|\\.|[^\\\s'"<>&;|()])+)"""
)
HEREDOC_EXPANSIONS = re.compile(r"""\\[\\$`]|\$\((?!\()([\s\S]*?)\)|`((?:\\.|[^`\\])*)`""")


def shell_source(command):
    pieces = []
    cursor = keep = 0
    pending = []
    while match := HEREDOC_TOKENS.search(command, cursor):
        cursor = match.end()
        if marker := match["delimiter"]:
            pending.append((shlex.split(marker)[0], marker, bool(match["tabs"])))
        elif match["newline"] and pending:
            pieces.append(command[keep:cursor])
            for delimiter, marker, strip_tabs in pending:
                closing = re.compile(r"^" + (r"\t*" if strip_tabs else "") + re.escape(delimiter) + r"$", re.M)
                end = closing.search(command, cursor)
                if end is None:
                    return command
                if marker == delimiter:
                    for expansion in HEREDOC_EXPANSIONS.finditer(command, cursor, end.start()):
                        if source := expansion[1] or expansion[2]:
                            pieces.extend((source, "\n"))
                cursor = min(end.end() + 1, len(command))
            pending.clear()
            keep = cursor
    pieces.append(command[keep:])
    return "".join(pieces)


def gh_commands(command):
    for words, in_loop in shell_commands_with_loops(command):
        if PurePosixPath(words[0]).name in ("gh", "gh.exe"):
            yield words[1:], in_loop


def shell_commands(command):
    for words, _ in shell_commands_with_loops(command):
        yield words


def shell_commands_with_loops(command):
    words = []
    redirect = False
    loop_depth = 0
    for token in SHELL_TOKENS.finditer(shell_source(command) + "\n"):
        if token["comment"]:
            continue
        if token["redirect"]:
            redirect = True
            continue
        if not token["separator"]:
            word, = shlex.split(token[0])
            if not redirect:
                words.append((token[0], word))
            redirect = False
            continue
        redirect = False
        while words and (words[0][1] in ("command", "exec", "env", "time", "!", "if", "elif",
                                        "then", "else", "do", "while", "until", "{")
                         or re.match(r"[A-Za-z_][A-Za-z_0-9]*=", words[0][1])):
            if words[0][0] in ("while", "until"):
                loop_depth += 1
            words.pop(0)
        if words:
            if words[0][0] in ("for", "select"):
                loop_depth += 1
            elif words[0][0] == "done" and loop_depth:
                loop_depth -= 1
            yield [word for _, word in words], bool(loop_depth)
        words = []


def repo_options(args):
    while args and (args[0] in ("-R", "--repo") or args[0].startswith(("-R", "--repo="))):
        args = args[2:] if args[0] in ("-R", "--repo") else args[1:]
    if len(args) > 1 and (args[1] in ("-R", "--repo") or args[1].startswith(("-R", "--repo="))):
        return [args[0], *repo_options(args[1:])]
    return args


def slug(value):
    match = SLUG.search(value)
    return f"{match[1]}/{match[2]}".lower() if match else ""


def item_url_repo(args):
    if args[:2] == ["issue", "view"]:
        kind = "issues"
    elif args[:1] == ["pr"] and args[1:2] in (["view"], ["checks"], ["diff"], ["checkout"]):
        kind = "pull"
    else:
        return ""
    options = iter(args[2:])
    for arg in options:
        if arg == "--":
            arg = next(options, "")
        elif arg in (*FORMAT_FLAGS, "--json", "-R", "--repo", "-i", "--interval"):
            next(options, None)
            continue
        elif arg.startswith("-"):
            continue
        match = ITEM_URL.fullmatch(arg)
        return match[1].lower() if match and match[2].lower() == kind else ""
    return ""


def repo_of(args, cwd):
    words = repo_options(args)
    if words[:1] == ["api"]:
        path = api_request(words[1:])[1]
        if match := re.match(r"repos/([^/{]+/[^/{]+)(?:/|$)", path):
            return match[1].lower()
    elif repo := item_url_repo(words):
        return repo
    repo = None
    for index, arg in enumerate(args):
        if arg in ("-R", "--repo"):
            repo = args[index + 1] if index + 1 < len(args) else ""
        elif arg.startswith(("-R", "--repo=")):
            repo = arg.partition("=")[2] if arg.startswith("--repo=") else arg[2:]
    if repo is not None:
        return slug(repo)
    if os.environ.get("GH_REPO"):
        return slug(os.environ["GH_REPO"])
    if not cwd:
        return ""
    try:
        origin = subprocess.run(["git", "-C", cwd, "remote", "get-url", "origin"], capture_output=True,
                                text=True, timeout=2, check=False).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        origin = ""
    return slug(origin) if origin else ""


def served(args, cwd):
    repo = repo_of(args, cwd)
    return not repo or repo in SERVED


def api_request(args):
    method = ""
    fields = {}
    input_file = ""
    endpoints = []
    options = iter(args)
    for arg in options:
        if arg == "--":
            endpoints.extend(options)
            break
        flag, equals, value = arg.partition("=")
        if short := re.fullmatch(r"-i*([XFfHqtp])(.*)", arg, re.S):
            flag, equals = "-" + short[1], short[2]
            value = equals.removeprefix("=")
        if flag in ("-X", "--method"):
            method = value if equals else next(options, "")
        elif flag in FIELD_FLAGS:
            if not equals:
                value = next(options, "")
            name, separator, value = value.partition("=")
            if separator:
                fields[name] = (value, flag in ("-F", "--field"))
        elif flag == "--input":
            input_file = value if equals else next(options, "")
        elif flag in (*FORMAT_FLAGS, "-H", "-p", "--header", "--hostname", "--preview", "--cache"):
            if not equals:
                next(options, None)
        elif not arg.startswith("-"):
            endpoints.append(arg)
    path = urlsplit(endpoints[0]).path.strip("/") if len(endpoints) == 1 else ""
    return (method.upper() or ("POST" if fields or input_file else "GET")), path, fields, input_file


def request_file(name, cwd):
    path = Path(cwd) / Path(name).expanduser()
    if name != "-" and path.is_file():
        with path.open() as stream:
            return stream.read(1_048_576)
    return ""


def graphql_mutation(fields, input_file, cwd):
    try:
        if input_file:
            request = json.loads(request_file(input_file, cwd))
            if not isinstance(request, dict):
                return False
            query, name = request.get("query"), request.get("operationName")
        else:
            query, typed = fields.get("query", ("", False))
            if typed and query.startswith("@"):
                query = request_file(query[1:], cwd)
            name = fields.get("operationName", ("", False))[0]
    except (OSError, ValueError):
        return False
    if not isinstance(query, str):
        return False

    operations = []
    header = []
    depth = 0
    for token in GRAPHQL_TOKENS.findall(query):
        if token.startswith(('"', "#")):
            continue
        if token == "{" and depth == 0:
            kind, operation = (header + ["", ""])[:2]
            if kind != "fragment":
                operations.append((kind or "query", operation))
            header.clear()
        if token in ("{", "(", "["):
            depth += 1
        elif token in ("}", ")", "]"):
            depth -= 1
        elif depth == 0:
            header.append(token)
    selected = [kind for kind, operation in operations if not name or operation == name]
    return selected == ["mutation"]


def api_route(args, cwd):
    method, path, fields, input_file = api_request(args)
    if path == "graphql" and method == "POST" and graphql_mutation(fields, input_file, cwd):
        return None
    if path and path != "graphql" and method in ("POST", "PATCH", "PUT", "DELETE"):
        return None
    if method == "GET" and re.fullmatch(
        r"repos/[^/]+/[^/]+/actions/(?:jobs/\d+/logs|runs/\d+/(?:attempts/\d+/)?jobs)", path
    ):
        return None
    if "/actions/" in path:
        return RUNS
    if re.search(r"/issues/\d+(?:/|$)", path):
        return ISSUE
    if "/issues" in path:
        return ISSUES
    if "/pulls" in path:
        return PULLS
    return "/api/status"


def run_logs(args):
    flags = {}
    options = iter(args)
    for arg in options:
        flag, equals, value = arg.partition("=")
        if flag == "--":
            break
        if not equals and flag in (*FORMAT_FLAGS, "--json", "-a", "--attempt", "-j", "--job", "-R", "--repo"):
            next(options, None)
        elif flag in ("--log", "--log-failed"):
            flags[flag] = not equals or value in ("true", "True", "TRUE", "t", "T", "1")
    return any(flags.values())


def installed_lease_hook():
    import tomllib

    for group in tomllib.loads(FLEET_POLICY.read_text())["hooks"]["PreToolUse"]:
        for hook in group["hooks"]:
            command = shlex.split(hook["command"])
            if command[1:] == ["lease", "hook"] and Path(command[0]).is_absolute():
                return command
    return None


def report_denied(event):
    tool_id = event.get("tool_use_id")
    if not isinstance(tool_id, str) or not tool_id or not os.environ.get("ORCA_TERMINAL_HANDLE"):
        return
    with suppress(Exception):
        if command := installed_lease_hook():
            end = {"hook_event_name": "PostToolUseFailure", "tool_use_id": tool_id}
            end.update({key: event[key] for key in ("session_id", "agent_id") if key in event})
            subprocess.run([sys.executable, *command], input=json.dumps(end), text=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=FLEET_TIMEOUT, check=False)


def pr_snapshot(action, args):
    target = ""
    options = iter(args)
    for arg in options:
        flag, equals, value = arg.partition("=")
        if flag in ("--json", "--jq", "--template", "-R", "--repo"):
            if not equals and next(options, None) is None:
                return False
        elif arg.startswith("-R") and len(arg) > 2:
            continue
        elif action == "view" and flag == "--comments" and (not equals or value in ("true", "false")):
            continue
        elif not target and arg and not arg.startswith("-"):
            target = arg
        else:
            return False
    url = ITEM_URL.fullmatch(target)
    return bool(re.fullmatch(r"[0-9]+", target) or (url and url[2].lower() == "pull"))


def read_route(args, cwd):
    args = repo_options(args)
    category, action = (args + ["", ""])[:2]
    if not category or category in ("--version", "--help", "-h", "help", "completion"):
        return None
    if category == "api":
        return api_route(args[1:], cwd)
    if action in WRITES.get(category, ()):
        return None
    if category == "run":
        if action == "download" or (action == "view" and run_logs(args[2:])):
            return None
        return RUNS
    if category == "issue":
        return ISSUE if action == "view" else ISSUES
    if category == "pr":
        if action in ("view", "checks") and pr_snapshot(action, args[2:]):
            return None
        return PULLS
    return "/api/status"


def grant_path():
    return Path(os.environ.get("CI_WAIT_GRANT") or Path.home() / ".config/agentic-loop/ci-wait-grant.json")


def granted(command, cwd):
    path = grant_path()
    try:
        grant = json.loads(path.read_text())
        until, reason = float(grant["until"]), str(grant["reason"]).strip()
    except (OSError, ValueError, KeyError, TypeError):
        return False
    if not reason or time.time() >= until:
        return False
    entry = {"at": time.time(), "until": until, "reason": reason, "cwd": cwd, "command": command}
    with path.with_suffix(".log").open("a") as log:
        log.write(json.dumps(entry) + "\n")
    return True


def main():
    try:
        event = json.load(sys.stdin)
        if event.get("tool_name") not in SHELL_TOOLS:
            return
        command = (event.get("tool_input") or {}).get("command", "")
        cwd = event.get("cwd") or "."
        origin = "" if re.search(r"\bGH_REPO=|(?:^|[\s;&|(])(?:cd|pushd)\b", command) else cwd
        commands = [(args, in_loop) for args, in_loop in gh_commands(command) if served(args, origin)]
        reason = ""
        for args, in_loop in commands:
            words = repo_options(args)
            if (words[:2] == ["run", "watch"]
                    or (words[:2] in (["pr", "view"], ["pr", "checks"]) and in_loop)
                    or (words[:2] == ["pr", "checks"]
                        and any(arg in ("--watch", "--watch=true", "-w") for arg in words))):
                reason = CI_WAIT
                break
        if not reason:
            route = next((route for args, _ in commands if (route := read_route(args, cwd))), None)
            if route:
                reason = f"Request {route} from FLEET_API_URL."
                if route == RUNS or any(repo_options(args)[:2] == ["pr", "checks"] for args, _ in commands):
                    reason += f" {CI_WAIT}"
    except ValueError:
        return
    if reason and granted(command, cwd):
        return
    if reason:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }}), flush=True)
        report_denied(event)


if __name__ == "__main__":
    main()
