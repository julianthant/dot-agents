@~/.agents/AGENTS.md

## Claude

- Subagents use the agent types Claude Code lists; Codex model and role names do not apply here. `scout` (read-only lookups and one-command checks), `mechanic` (fully specified edits a command can judge) and `builder` (small changes inside an agreed design) carry their model and effort in `~/.claude/agents/`, because those files are this tool's routes.
- Delegate a large search, parallel work, or a mechanical edit a command can judge. Do the lookup here when one grep or read can answer it, or when you would re-check the result, because that subagent costs a round you spend again.
- Never fork this session into a subagent. Treat its report as a claim and read the diff or re-run the command, because the report is not the diff.
- Coders and reviewers work from the brief in their Orca dispatch. A ticket names a tier (`normal`, `hard` or `top`) and a kind (`backend` or `ui`), not a model. When every ticket of a Feature has landed, one `claude / claude-opus-5-5 / medium` review checks the Feature (operator 2026-11-28), because per-ticket review does not see it together. Explorer, investigator and researcher are `grok / grok-4.7 / xhigh`, or `cursor / grok-4.7-xhigh` when Grok has no room: exploration maps code and dependencies before coding, reports `file:line` facts and edits nothing. Log analysis traces failures to their cause and leaves the fix to the coder. Research covers live docs, APIs, library comparisons and spec drafts before implementation. A `scout` is one lookup or one command inside the session.
- Review a head only after its task CI is green. A UI ticket gets a reviewer who loads `ui-review` and judges the rendered interface, because green CI does not show how it looks.
- Read account usage before starting a worker. Message a worker only when it must act, because a message spends its context.
- When `hooks/context-handoff.py` prompts, finish the step, bring the progress notes up to date and use the `handoff` skill.
- Grok worker prompts start with `/goal <goal line>`. Claude, Codex and Antigravity worker prompts start with the plain goal line and no `/goal`. The assistant prompt has no goal. A Cursor prompt starts with the goal line, then "Create this as your goal with your goal tool, update it as you work, and stop only when it is met.", because that is how those agents keep a goal.
- Grep first, then read the needed range with `offset` and `limit`. Do not re-read an unchanged file already in context.
