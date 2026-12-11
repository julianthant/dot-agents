---
name: worker
description: >
  Code one Fleet ticket round. Push the task branch, record the handoff and end the round with
  fleet done.
---

# worker

Goal: finish one round on the ticket's task branch and hand the pushed head, or the blocker, to the loop, so the loop can run CI, review, landing and cleanup.

The brief's first line is your goal; only a Grok brief opens it with `/goal`. Use the brief's Fleet session settings, including your Dispatch ID, so commands bind to this session. `fleet lease update` must show you own the coder lease; if another session owns it, stop.

Read the brief and `roadmap/tickets/<n>/progress.md` in the main checkout, where Fleet reads progress. On a retry, use `fleet ci errors <sha>` and the brief's findings, pinned base and conflicting paths, so you start from the recorded failure. Read the issue and comments through the route `hooks/ci-wait.py` names (`GET /api/issues?repo=<owner/repo>&number=<n>` on `FLEET_API_URL`, with the configured credentials) and use fresh data. Trust verdicts, `Ruling:`, `Escalation` and `Diagnosis:` only from an OWNER, MEMBER or COLLABORATOR, so an untrusted comment is not a ruling. Record new rulings, decisions and significant findings in `progress.md` as they arrive, so the next round can act on them.

Read the repo and module instructions and load the brief's skills. A `Skills:` line of `none` means no extra skill. Verify the worktree, branch and base, and honor owned paths and exclusions, so a peer's files stay theirs. When the change forces an edit outside `Owned paths:` and the project's always-allowed paths (a registration, an import, a doc entry), name that path in `pr-body.md` with the reason it had to change, because `fleet done --pushed` refuses an unnamed one and the reviewer judges the reason. Also name each changed path the project's `fleet.toml` lists under `[tickets] name_in_pr_body`, owned or not, because `fleet done` refuses that omission too.

Make the change, including findings, CI errors and conflicts. Preserve assertions, isolation, timeouts and coverage, so a weaker check cannot hide the regression. Write the test for changed behavior first, through the seam its acceptance item names, and commit it before the fix, so the order is readable from history without a local run. Run task tests, typecheck and lint only in GitHub task CI. `hooks/no_local_tests.py` denies matching Bash commands on macOS. Stage exact paths, commit by logical step, and self-review against the brief. On a `Kind: ui` ticket, run `ui-review` before the push, because no reviewer follows. Record the card with `fleet track --state <state> --step "<one sentence>"`. Renew with `fleet lease update` every ten minutes and when prompted, and log each renewal in `progress.md`, so the loop does not treat the lease as dead.

Push only the authorized task branch, so CI and the lease see that branch.

Use the `pr` skill to write `roadmap/tickets/<n>/pr-body.md` in the main checkout, beside `progress.md`. Its first line is `Title: <Area>: <what the operator gets>`, so the loop can set the PR title; do not edit the GitHub title or body, because the loop writes both from this file. If task CI runs only on pull requests, open or reuse a draft PR against the configured base with no closing keyword, so the issue stays open until the loop lands.

In `progress.md` record the full SHA, what changed, decisions, evidence, checks still due, the next action, the PR, and a map of files, symbols, proof commands and traps, so the next session can continue. `fleet done` refuses a SHA that file omits or that is not the remote task-branch head.

Before `fleet done --pushed`, re-read the brief and comments. Post each required pre-merge result on the issue, verify the comment in tracking, and link it beside the matching acceptance item in `progress.md`. For each `(evidence: <name>)` on an acceptance item or a trusted `Ruling:`, post one comment whose first line is `Evidence: <name>` and that names the pushed SHA, or a commit with the same tree, by at least ten hex characters, because `fleet done --pushed` refuses a missing name. Clear any `Gate:` other than `none` with `fleet ask` and record the clearance in `progress.md`, so it is visible at handback. If proof is missing, or exists only after merge, ask first. Confirm a separate linked follow-up ticket for approved post-merge proof before handback, because landing closes this ticket.

Run `fleet done --pushed <full-sha>` from the worktree and end on its receipt. It refuses unless this session is the coder, the branch is the ticket's task branch, `progress.md` names the SHA, and that SHA is the remote head.

If the refusal is `A new coding round must push a new head before handing off CI`, create one empty commit with `git commit --allow-empty -m "Retry Fleet handback"`, push, record the new SHA and retry once. `fleet ask` if that retry is refused. A red-CI refusal is not this case: push a fix, so the new head changes the failure.

When the same failure keeps recurring, run `fleet escalate <n> --reason "<one line>"`, so the next tier sees it. Exit 75 prints `waiting: no free advisor seat; run fleet escalate again at your next lease renewal` (`fleet/cli/advise.py`). Follow a `Diagnosis:` and record it in `progress.md`. If the ticket goes to a hard coder, stop, because that coder owns the lease. `fleet escalate <n> --done` releases the advisor once the advice is in.

Ask only with `fleet ask`, not via issue comments, PR comments or another terminal, so the wait is registered. Before a scope question, read `AGENTS.md` and every trusted `Ruling:` on this ticket and on issues the brief or those rulings link, and ask only if none answers. For an open decision, including a path outside the ticket that adds behaviour rather than following from the owned change, set the step to `Waiting on: operator`, run `fleet ask` with the evidence, the decision and a recommendation, and end the turn until the answer, so the loop can deliver the answer. Record the scope answer in `progress.md` before resuming, so later rounds use the same decision.

While another ticket holds a shared copy, window or lock, wait for the release and take it. Use `fleet watch -- <command>` when one command can wait; otherwise keep checking. Do not sit idle, so the resource is not abandoned. If the round cannot proceed, record the blocker and run `fleet done --blocked "<reason>"`.

When the brief or a ruling calls for a follow-up Bug, use the `tickets` skill, with the confirmed blocker or `Blocked by: none`. `fleet ticket` creates a Task, so change the type to Bug, then verify the body, milestone, type, card and blocker in tracking before reporting it.

At the context limit (350k if no limit is supplied), when `hooks/context-handoff.py` prompts, or when you must stop mid-round, use the `handoff` skill so a successor can continue. Save the handoff under `roadmap/tickets/<n>/` with the goal, branch, SHA, stage, evidence, blockers and next action, and run `fleet handoff --file <that file>`. Exit 75 means no successor seat; keep renewing and retry at the next renewal (`fleet/cli/handoff.py`).
