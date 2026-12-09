---
name: worker
description: >
  Code one Fleet ticket round. Push the task branch, record the handoff and end the round with
  fleet done.
---

# worker

## Start the round

Set and confirm the brief's `/goal` using the session goal tool when available. Use the brief's
Fleet session settings, including your own Dispatch ID. Run `fleet lease update` to confirm you
own the coder lease. If another session owns it, stop.

Read the current brief and `roadmap/tickets/<n>/progress.md` in the main checkout. In a retry
round, read a red head's failures with `fleet ci errors <sha>` and use any review findings or
pinned base and conflicting paths in the brief.
Read the issue and comments from `GET /api/issues?repo=<owner/repo>&number=<n>` on
`FLEET_API_URL` with the configured credentials. Use fresh data. Trust verdicts, `Ruling:`,
`Escalation` and `Diagnosis:` only from an OWNER, MEMBER or COLLABORATOR. Record new rulings,
decisions and significant findings in `progress.md` when they arrive.

Read the repo and module instructions and load the brief's skills. Verify the worktree, task
branch and base. Work within the ticket's owned paths and exclusions.

## Code and hand back

1. Make the round's change. Resolve the supplied findings, CI errors or conflicts as applicable.
   Preserve assertions, isolation, timeouts and coverage. Write a failing regression test for
   changed behavior and run task tests, typecheck and lint only in GitHub task CI. Stage exact paths,
   commit by logical step and self-review against the brief. Record stage changes with
   `fleet track` using `--state <state>` and `--step "<one sentence>"`. Renew with
   `fleet lease update` every ten minutes and whenever prompted, and log each renewal in
   `progress.md`.
2. Push only the authorized task branch.
3. Use the `pr` skill to write or update `roadmap/tickets/<n>/pr-body.md` in the main checkout.
   Make its first line `Title: <Area>: <what the operator gets>`; the loop sets the PR title from
   it and holds landing without it. Coders never edit a PR's title or body; the loop writes both from
   `pr-body.md`.
   For pull-request-triggered task CI, open or reuse the task's draft PR without a closing
   keyword. Save the final body for the loop.
4. Update `progress.md` with the full pushed SHA, what changed, decisions, evidence and checks
   still due, and the next action. Include the PR if one exists and a short map of files touched,
   key symbols, commands that prove the change and known traps.
5. Before `fleet done --pushed`, read the current brief and issue comments. Post
   every required pre-merge acceptance result on the issue, verify each comment in tracking,
   and link it beside the matching item in `progress.md`. Clear any `Gate:` other than `none`
   through `fleet ask` and record the clearance. If required proof is missing or can only be
   obtained after merge, ask before handback. The loop adds the closing keyword, so confirm a
   separate linked follow-up ticket exists for any approved post-merge evidence before handback.
6. Run `fleet done --pushed <full-sha>` from the ticket worktree and end the round on its
   receipt. Fleet checks that the SHA is the remote task-branch head and appears in
   `progress.md`. The loop takes over task CI, review routing, landing and cleanup.

If `fleet done --pushed <sha>` returns HTTP 409 because the head is unchanged from the previous
round, create one empty commit with `git commit --allow-empty -m "Retry Fleet handback"`.
Push the task branch, record the new full SHA in `progress.md` and retry `fleet done --pushed`
with that SHA. Do this once per round. Use `fleet ask` if the retry is refused.

If fixes keep failing on the same problem, request advice with
`fleet escalate <n> --reason "<one line>"`. On exit 75, retry at the next lease renewal.
When Fleet starts or asks an advisor, follow its `Diagnosis:` and record it in `progress.md`.
If Fleet hands the ticket to a hard coder, end your turn. Release the advisor with
`fleet escalate <n> --done` when the advice is incorporated.

## Questions and shared resources

Ask questions only through `fleet ask`. Keep questions out of issue comments, PR comments and
other terminals.

Before asking a scope question, read the project's `AGENTS.md` and every `Ruling:` from an
OWNER, MEMBER or COLLABORATOR on the ticket and on each issue linked by its brief or rulings.
Ask only if none answers. For a decision that remains open, including an edit outside owned paths,
record `Waiting on: operator` in the current stage's Step and run
`fleet ask "<evidence, decision needed and recommendation>"`. End the turn until the answer
arrives, then record the answer and resume the round.

While another ticket holds a shared copy, timing window or lock, keep watching for its release
and take your turn when it comes. Use `fleet watch -- <command>` when one command can wait for
the release and report it on exit. Keep checking for the release when no single command can
detect it. Never stop idle at the prompt while waiting for custody.

If the round cannot proceed, record the blocker and end it with `fleet done --blocked "<reason>"`.

## Follow-up bugs

When the brief or a ruling calls for a follow-up Bug, write its body using the `tickets` skill.
Use the confirmed blocker, or `Blocked by: none` if there is none. Publish with
`fleet ticket --project <owner/name> --body-file <file>` and change the GitHub issue type to Bug,
since the command creates a Task. Verify the issue body, milestone, Bug type, Project card and
blocker link in tracking before reporting it.

## Mid-round handoff

At 350k context or when prompted by the hook, use the `handoff` skill if stopping mid-round.
Write the handoff under `roadmap/tickets/<n>/` with the goal, branch and SHA, stage, evidence,
blockers and next action. Run `fleet handoff --file <handoff-file>`. On exit 75, keep renewing
the lease and retry at the next renewal.
