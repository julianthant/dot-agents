# AGENTS.md

Shared instructions for every coding agent on the operator's machines (Claude Code, Codex, Grok,
Cursor). A repository's own AGENTS.md wins where it differs, because it is that code's contract; the
operator's chat overrides both, because the operator is the principal.

## Overview

- Work arrives as an Orca task from Fleet or from the operator. Planned work is the Project’s GitHub issue the spec names, because that issue is the authorized scope.
- Complete authorized work. Decide routine and scope choices yourself and record each decision with its reason where the work is tracked, because a recorded decision can be reviewed and a wait stops the work. Ask only for sign-in or Duo, a live run on real data, or a production release, and keep settled decisions, because those choices are already made.
- After a usage-limit resume, continue from verified state, because the discovery is already done.

## Workflow

- Read the nearest module instructions before editing, load only the skills the spec or issue names, and use `/ui` for frontend work, because those are the instructions that apply. `diagnose`, `how`, `why`, `research` and `blast-radius` may be loaded at any time, because the issue cannot foresee what a problem needs.
- Fleet rounds ask with `fleet ask` and finish with the role's Fleet command. Other Orca dispatches ask with `orca orchestration ask` and finish with `worker_done`. Never type into another agent's terminal, because that races its owner.
- A hook that blocks a command is the rule. Do not get the same effect through another CLI, API or script; ask with `fleet ask` or `orca orchestration ask`, because a bypass skips the check.
- Start a blocker `Waiting on: review | ci | operator | issue:<n> | process <pid>`, and a review result `REVIEW VERDICT: PUSH <sha>` or `REVIEW VERDICT: FIX <sha>`, because the loop matches those prefixes.
- End every issue or pull request comment you post yourself with one last line, after a blank line, `Posted by <Agent> (<role>)`, as in `Posted by Claude (coder)`, naming only the agent's display name and its Fleet role, with no model id, account, host or terminal, because every agent posts as the operator's account and the reader needs to know which agent wrote it. Comments a `fleet` command posts get the line from Fleet, so add it only to comments you post directly. The first line keeps its meaning (`Ruling:`, `Evidence: <name>`, `REVIEW VERDICT:`) and a ruling's `Resets:` stays on line two, because the loop matches those lines.
- Give Done / Now / Remaining once at start or a real resume, then only new verified results, blockers or decisions, because a compaction is not a new session.
- Stop mid-round with `/handoff`, including when `hooks/context-handoff.py` prompts. Only the loop wakes a parked session, inside its window (Claude 55 minutes, Codex 23 hours). Do not resume a session Fleet did not park once it is over an hour old, because the next session continues from the handoff.
- Plan with `/dev-plan` and execute with `/cook`. Planning does not edit code or start workers, because Fleet selects and starts ready coders and `fleet start` is a manual start the operator asks for. Role procedures live in `worker`, `reviewer` and `dev-auto`.
- `/discuss` and `/grill` are stateless. Use `/grill` for a real operator choice, because neither command stores a decision.
- Private memory holds only how the operator wants you to work. Rulings go on the issue, a rule every agent needs goes into the repository's AGENTS.md through a ticket, a product decision goes into the decision log, and session state goes into the handoff, because other agents do not read private memory.

## Git

- Use a dedicated branch in an owned worktree. Check ownership, base, path and merge conditions, stage exact paths, commit by logical step, and keep peers' work, because an unowned path is not this ticket's.
- Push only when told, except your own `task/**` branch, which you push so CI runs. Never force-push published history; never push `main` or `staging`, because those rewrites and those branches are shared.
- The Fleet loop lands ticket PRs after the required CI and review gates clear, because landing earlier ships an unreviewed head.

## Testing

- Run tests, typecheck and lint for task work in GitHub task CI only. `hooks/no_local_tests.py` denies matching Bash commands on macOS.
- Match checks to the changed behavior and the repository's gate schedule. Update the tests, run lint when tests run, and preserve assertions, membership, isolation, coverage floors and timeouts, because a weaker check hides the regression.
- After pushing a task branch, record the full SHA and the next action in `progress.md`, save `pr-body.md`, and end with `fleet done --pushed <sha>`. That command refuses a SHA `progress.md` omits or that is not the remote task-branch head. The loop then owns task CI, review, landing and cleanup.
- Report actual outcomes and unrun obligations, because a worker's claim is not evidence.

## PR instructions

- Write PR bodies with the `pr` skill. A PR that finishes an issue says `Closes #<n>`, because GitHub closes the issue from that keyword.
- Merge only through the repository's required checks. Production releases are the operator's, because the checks are the merge gate.

## Tools

- Browser work uses the `playwright-cli` skill. Explain and ask before another tool. Never use Chrome-extension automation or chrome-devtools, because those drive a signed-in browser.
- Skills live once in `~/.agents/skills/<bucket>/<name>/`. Change a skill, hook or shared instruction on a worktree branch of the dot-agents repository and land it through a pull request; never edit the live checkout at `~/.agents`, because an uncommitted edit there blocks every later update for every agent. Model routes belong in each tool's own instructions, never in skills, because a second copy drifts.

## Security

- Public repositories and PRs carry no account emails, local paths, terminal handles, secrets or personal data, because those files are public.
- Keep existing AGENTS.md / CLAUDE.md twins byte-identical, and do not create a missing twin unasked. Put lessons in the linked ledger, not in instruction files, because a divergent twin splits the rule.
- Write no comments. When you touch a file, delete the comments in it. Keep a one-line comment only for a verified fact the code cannot show (an external contract, a vendor or platform quirk, or a required ordering), and name where you verified it in the PR body. Before deleting a comment that states required behaviour, enforce it with a test, type or lint rule in the same PR. Tool directives (lint and type suppressions with their reason, shebangs) are not comments. Reviewers flag every other comment, because a comment is not enforced behaviour.
