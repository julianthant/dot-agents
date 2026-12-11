---
name: orca-cli
description: >-
  Operate Orca-managed worktrees, folder contexts, terminals, repos, automations, worktree
  comments, and Orca's embedded browser through the `orca` CLI. Use when the user says
  "$orca-cli", "Orca worktree", "child worktree", "spawn codex/claude in a worktree",
  "read/wait/send Orca terminal", "handoff" / "handover" / "give this to another agent",
  "ask/tell/message another agent" (including an agent on a paired Orca server), or
  "Orca browser". Also use for opening, testing, screenshotting, or checking how a local or
  external web page renders while working in Orca, unless the user or project names another
  browser tool; plain HTTP or API calls (curl, fetch) do not need it. Prefer it over raw git
  worktree, ad hoc PTYs, or Computer Use when Orca state is involved. Use Computer Use only
  when a visible window needs GUI control that a CLI, filesystem, or API cannot do.
---

# Orca CLI

Goal: use this session's Orca binary and its matching guide, so a second binary is not a different build.

Never start Grok with `orca orchestration worker-start`. Follow [Launching Grok by hand](../dev-auto/SKILL.md#launching-grok-by-hand), so `/goal` is first.

Pick the executable once and reuse it. Use `ORCA_CLI_COMMAND` when set. Otherwise use `orca-dev` when `ORCA_DEV_REPO_ROOT` is set. Otherwise, on Linux outside an Orca terminal, use `orca-ide`: bare `orca` there is the GNOME screen reader (`/usr/bin/orca`) and starts speech. Otherwise use `orca`. Below, `ORCA` means that executable. Substitute it; do not run the letters `ORCA` or define a variable with that name, so the same text works in POSIX shells, PowerShell and cmd.exe.

If it cannot run, report the exact error and stop. Do not try another executable, so you do not hit a different build. On Windows, when `ORCA_CLI_COMMAND` or `ORCA_TERMINAL_HANDLE` is set and a sandbox says the command is unrecognized or access denied before Orca runs, re-run that command and later Orca commands with escalated permissions, so the sandbox can see the install.

Load the guide with `ORCA skills get orca-cli` and without `--json`, because `--json` escapes it onto one line. If the middle is cut, read that line range instead of loading the guide again. Prefer `--json` on other commands. Use the selected executable's `--help` for a command or flag the guide skips. On `runtime_unavailable`, wait a few seconds and retry; before a retry that changes something, see if it already happened and reuse a named request id, so you do not double it. Never `ORCA open` just to retry: it raises Orca's window. Run it when the user asks, or when Orca is down (`ORCA status --json` shows `result.app.running: false` and no `result.app.restarting`, or every command including status still fails after about 30 seconds). On `runtime_access_denied`, re-run escalated and do not open or restart Orca, because the sandbox blocked the socket. If `skills get` is unknown, say an Orca update restores the guide, use `--help` for read-only discovery, and do not guess commands.
