@~/.agents/AGENTS.md

## Claude

- Subagents use the agent types Claude Code lists; Codex model and role names do not apply here. `scout` (read-only lookups and one-command checks), `mechanic` (fully specified edits a command can judge) and `builder` (small changes inside an agreed design) carry their model and effort in `~/.claude/agents/`.
- Subagent use by worker:
  - hard work: hand the coding to `builder` and `mechanic`, which do most of the execution; keep the plan, the design, root cause, tough bugs and the final read of every diff; use `scout` only for trivial, tightly scoped lookups and checks;
  - UI and mock work: use `scout` only; make every edit yourself;
  - planner and orchestrator: use `scout` for every repo fact and keep only its `file:line` answer; write no code, so use neither `mechanic` nor `builder`.
- Never fork a session into a subagent. A subagent's report is a claim: read the diff or re-run the command before relying on it.
- Fleet roles. A coder's prompt loads the `worker` skill and a reviewer's loads the
  `reviewer` skill:
  - orchestrator = the dedicated session bound to the Run; it loads the `dev-auto` skill, answers
    worker mail (questions, stuck workers, third FIX rulings, gates) and writes no code;
  - planner = works with the operator through `dev-plan` and publishes approved issues titled
    `feature / lane` with `fleet ticket`;
  - routes: a ticket names a tier (`normal`, `hard` or `top`) and a kind (`backend` or `ui`),
    with routes in `[tiers]` of the Fleet machine config (`~/.config/agentic-loop/config.toml`).
    The same file's `[roles]` section configures planner, orchestrator and audit models;
  - Opus routes on the julianhein.ais account run as `claude / claude-fable-5-2 / low` through the
    machine config's `opus_as` (operator 2026-12-08);
  - when every ticket of a Feature has landed, one `claude / claude-opus-5-5 / medium` review
    checks that the whole Feature is complete (operator 2026-11-28);
  - explorer, investigator and researcher = `grok / grok-4.7 / xhigh`, or
    `cursor / grok-4.7-xhigh` when Grok has no room. Grok 4.7 xhigh takes all of this work; no
    other model does it:
    - exploring a large part of the codebase before a coder touches it: mapping dependencies, tracing a
      feature end to end, summarizing a module. It reports `file:line` facts and edits nothing;
    - log analysis and root cause: stack traces, server logs and failure paths across files. It names
      the cause; the issue's coder writes the fix;
    - live docs and API research, library comparisons and spec drafts before implementation;
  - scouts = agent type `scout`, for single lookups and one-command checks inside a session.
- The loop starts the review on a green head. Green task CI clears review for UI tickets.
- Fleet applies the machine config's account limits. Message a worker only when it must act.
- Context: the Claude worker hook uses the status line's session window to report used and
  remaining context at a few points. At the handoff threshold it prompts the worker once to
  finish its step, write a handoff file and run `fleet handoff --file <handoff-file>` to continue
  on the same lease.
- Goals: Claude, Codex and Grok worker prompts start with `/goal <goal line>`; the orchestrator's prompt has no goal. Cursor prompts start with the goal line, then "Create this as your goal with your goal tool, update it as you work, and stop only when it is met."
- Reading: grep first, then Read only the needed range with `offset`/`limit`. Do not re-read an
  unchanged file already in context. Send "where is X / what does Y do" lookups to `scout` and keep
  only its `file:line` answer.
