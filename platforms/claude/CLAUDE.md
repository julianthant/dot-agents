@~/.agents/AGENTS.md

## Claude

- Subagents use the agent types Claude Code lists; Codex model and role names do not apply here. `scout` (read-only lookups and one-command checks), `mechanic` (fully specified edits a command can judge) and `builder` (small changes inside an agreed design) carry their model and effort in `~/.claude/agents/`.
- Subagent use by worker:
  - hard work: hand the coding to `builder` and `mechanic`, which do most of the execution; keep the plan, the design, root cause, tough bugs and the final read of every diff; use `scout` only for trivial, tightly scoped lookups and checks;
  - UI and mock work: use `scout` only; make every edit yourself;
  - planner and orchestrator: use `scout` for every repo fact and keep only its `file:line` answer; write no code, so use neither `mechanic` nor `builder`.
- Never fork a session into a subagent. A subagent's report is a claim: read the diff or re-run the command before relying on it.
- Worker roles; the sweep and the orchestrator start each with `seat.py start` in the issue's
  worktree, which picks the account. A coder's prompt loads the `worker` skill and a reviewer's
  the `reviewer` skill:
  - orchestrator = the dedicated session bound to the Run; it loads the `dev-auto` skill, answers
    worker mail (questions, stuck workers, third FIX rulings, gates) and writes no code;
  - planner = `claude / claude-fable-5-2 / medium`; it works with the operator, runs `/expose`,
    then `brainstorm`, `grill`, `spec` and `tickets`, and writes issues titled `feature / lane`;
    it starts nothing and writes no code;
  - routes, coder → reviewer; a reviewer is always a different model from its coder:
    - UI: `claude / claude-sonnet-5-5 / medium` (+ Opus advisor when multi-step, or `claude-opus-5-5 / medium` when it needs Opus every turn) → no reviewer; green task CI clears it (tickets carry `Tier: UI, simple` and `Reviewer: none`);
    - when every ticket of a Feature has landed, one `claude / claude-opus-5-5 / medium` review checks that the whole Feature is complete (operator 2026-11-28);
    - backend, hard: `codex / gpt-6.2-sol / high` → `codex / gpt-6.2-astra / medium` (Astra runs only on the Pro Lite Codex account, which also takes Sol coders under the Plus capacity);
    - backend, not multi-step: `codex / gpt-6.2-sol / high` → `codex / gpt-6.2-sol / xhigh` when the coder is not Sol, otherwise `antigravity / gemini-4-neon-high / high`;
    - backend, easy: `codex / gpt-6.2-sol / medium` → `codex / gpt-6.2-sol / xhigh` when the coder is not Sol, otherwise `antigravity / gemini-4-neon-high / high`;
    - non-UI reviewers, first choices (operator 2026-12-02): hard work → `codex / gpt-6.2-astra / medium`; everything else → `codex / gpt-6.2-sol / xhigh` (Astra only when the work is hard), then `antigravity / gemini-4-neon-high / high`, then `claude / claude-sonnet-5-5 / medium` (never the coder's model); which fallbacks are eligible, Claude Opus included, comes from the `hard_reviewer` and `reviewer` lists in `[chains]` of `~/.agents/skills/dev-auto/limits.toml`;
    - root cause or hard design: `codex / gpt-6.2-sol / high` → `codex / gpt-6.2-astra / medium`;
    - Claude codes UI work and does the Feature-complete review; the Pro Claude accounts (every Claude row except the Max account) may also code backend as `claude / claude-opus-5-5 / medium`, reviewed by the non-UI reviewers above (operator 2026-11-29); Claude reviews non-UI work only as a `[chains]` fallback;
    - the Opus advisor is `{"advisorModel": "opus"}` in the worktree's `.claude/settings.local.json`;
    - when a route's seat is full, `seat.py` falls back along the `[chains]` lists in
      `~/.agents/skills/dev-auto/limits.toml`;
  - takeover = `claude / claude-fable-5-2 / low`, only for a hard issue whose coder still fails
    after one or two fix rounds: it replaces that coder and finishes from its handoff;
  - explorer, investigator, auditor and researcher = `grok / grok-4.7 / xhigh`, or
    `cursor / grok-4.7-xhigh` when Grok has no room. Grok 4.7 xhigh takes all of this work; no
    other model does it:
    - exploring a large part of the codebase before a coder touches it: mapping dependencies, tracing a
      feature end to end, summarizing a module. It reports `file:line` facts and edits nothing;
    - log analysis and root cause: stack traces, server logs and failure paths across files. It names
      the cause; the issue's coder writes the fix;
    - scheduled and overnight repo audits: dead code, stale flags and high-risk bugs across whole
      directories, delivered as findings or draft pull requests for the operator to triage;
    - live docs and API research, library comparisons and spec drafts before implementation;
  - scouts = agent type `scout`, for single lookups and one-command checks inside a session.
- Every issue except simple UI has a coder and a reviewer on the same machine and worktree; the
  sweep starts the reviewer when the coder posts `Review request: <sha>` on a green task SHA.
- Accounts: `~/.agents/skills/dev-auto/limits.toml` holds the operator's per-plan limits and
  `seat.py` applies them; accounts change only through `/handoff` and a fresh session. Message a
  worker only when it must act; broadcast nothing.
- Context: at 300k a hook tells a Claude worker to hand off: finish the step, run `/handoff`,
  report its path and stop. Codex, Cursor and Grok workers compact themselves and are never
  replaced for context.
- Goals: Claude, Codex and Grok worker prompts start with `/goal <goal line>`; the orchestrator's prompt has no goal. Cursor prompts start with the goal line, then "Create this as your goal with your goal tool, update it as you work, and stop only when it is met."
- Reading: grep first, then Read only the needed range with `offset`/`limit`. Do not re-read an
  unchanged file already in context. Send "where is X / what does Y do" lookups to `scout` and keep
  only its `file:line` answer.
