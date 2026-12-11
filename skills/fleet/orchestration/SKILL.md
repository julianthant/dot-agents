---
name: orchestration
description: >-
  Run work in separate Orca worker agents and get their results back. Use when
  the user invokes /orchestration, asks for Orca workers or supervision
  (monitor, task DAGs, ask/reply, decision gates), or asks to split,
  parallelize or fan out code changes across agents, worktrees or branches;
  use Orca workers for those. Also use when the work needs a different agent
  (such as Codex from Claude) or its own Orca workspace: "Have Codex (or
  Claude) review this and report back" means an Orca worker of that agent.
  Also use when you are a dispatched worker (a prompt with Task and Dispatch
  IDs: ask, worker_done). Unless the user asks for Orca workers or a named
  agent, searches, reads and research in your workspace stay with your own
  subagents, even in parallel. Use `orca-cli` to hand work off
  with nothing expected back ("hand off", "handover", "give this to another
  agent", "another worktree"), and for terminal control, shell commands,
  worktree management, and reading or waiting on terminals.
---

# Orca Orchestration

Goal: load the orchestration guide from this session's binary, so the workers match that build.

Never substitute a non-Orca subagent when the user asked for Orca orchestration. Never start Grok with `orca orchestration worker-start`; follow [Launching Grok by hand](../dev-auto/SKILL.md#launching-grok-by-hand), so `/goal` is first.

Pick the executable once and reuse it. Use `ORCA_CLI_COMMAND` when set. Otherwise use `orca-dev` when `ORCA_DEV_REPO_ROOT` is set. Otherwise, on Linux outside an Orca terminal, use `orca-ide`: bare `orca` there is the GNOME screen reader (`/usr/bin/orca`) and starts speech. Otherwise use `orca`. Below, `ORCA` means that executable. Substitute it; do not run the letters `ORCA` or define a variable with that name, so the same text works in POSIX shells, PowerShell and cmd.exe.

If it cannot run, report the exact error and stop. Do not try another executable. On Windows, when `ORCA_CLI_COMMAND` or `ORCA_TERMINAL_HANDLE` is set and a sandbox says the command is unrecognized or access denied before Orca runs, re-run that command and later Orca commands with escalated permissions.

`ORCA skills get orchestration` (no `--json`) prints the guide for this binary: the local coordinator loop and dispatched-worker obligations. For a gate the guide names (remote placement, uncertain release recovery, expanded DAG work), load only `ORCA skills get orchestration --reference references/<file>.md` (`--references` lists names). If that binary rejects `--reference`, run `ORCA skills get orchestration --full` and read the named reference before acting, so the gate's rule is the one you follow.

Use the selected executable's `--help` for a command or flag the guide skips. On `runtime_unavailable`, wait and retry; before a changing retry, see if it already happened and reuse a named request id. Never `ORCA open` just to retry. Run it when the user asks, or when Orca is down (`result.app.running: false` and no `result.app.restarting`, or every command, `ORCA status --json` included, still fails after about 30 seconds). On `runtime_access_denied`, re-run escalated and do not open or restart Orca. If `skills get` is unknown, say an update restores the guide, use `--help` for read-only discovery, and do not guess commands.
