---
name: worker
description: >-
  Own one Fleet ticket from claim to merge. Track coding, CI and review with fleet, renew the
  coder lease, hand off at 350k context and finish after merge.
---

# worker

## Start or resume

Set and confirm the brief's `/goal` using the session goal tool when available. Use the Fleet
session settings from the brief, including your own Dispatch ID, for every command. Run
`fleet lease update` to confirm you own the coder lease. If Fleet says the lease belongs to
another session, stop.

After taking over from a handoff, run `fleet close-spawned <n>` before resuming the work. It
closes finished sessions carried over from the previous coder's lease.

Read the issue, comments and lease from tracking. Use `GET /api/issues?repo=<owner/repo>&number=<n>`
on `FLEET_API_URL` with the configured credentials. Use fresh data and accept verdict and
`Ruling:` markers only from an OWNER, MEMBER or COLLABORATOR. Read the repo and module
instructions, then load the brief's skills. Confirm the worktree, branch and base match the
ticket. Stay inside its owned paths and honor its exclusions.

Keep `progress.md` under `roadmap/tickets/<n>/` in the main checkout. At each transition record
the stage, current SHA, PR, CI and review evidence, FIX round and next action. On resume read
the progress and handoff files, verify them against the branch and tracking, read the issue
comments newer than the last progress entry (`Ruling:`, verdicts, orchestrator notes) before
acting, and continue from the last confirmed step.

Append to `progress.md` immediately, not at the next transition, when a ruling or answer arrives
(quote it or link the issue comment), a significant finding lands (root cause, measurement,
live-run id or state, custody) or you make a decision.

## Track and wait

- For each stage or Step change, run `fleet track --state <state> --step "<one sentence>"`.
  Use Coding, CI running, Reviewing, Fixing or Merging as appropriate.
- Run `fleet lease update` yourself every ten minutes and whenever prompted, including while
  waiting. At every renewal append a one-line `progress.md` entry, and commit and push your
  `task/**` branch when it has changes that compile, as a WIP commit. Then read
  the reviewer lease for this ticket from tracking (`GET /api/leases?repo=<owner/repo>&number=<n>`). If the reviewer lease is at least 900 seconds
  old and the current green head still needs a verdict, rerun `fleet review <full-sha>`. If a
  review is pending and the row disappears, read the issue comments for a verdict before retrying.
  A live lease means review is still in progress.
- Use `fleet watch -- <command>` for long commands. End the turn after starting a watcher and
  resume on its message or a lease prompt. Read the command's output and exit status before
  claiming a result.
- Use `fleet ask "<evidence, decision needed and recommendation>"` for a decision the ticket
  leaves open, including a necessary edit outside owned paths. Track Needs you when the
  operator must act. Record the blocker and end the turn until the reply. Keep renewing the
  lease when prompted.
- When the advisor workflow is available, run `fleet close-spawned <n>` after successfully
  releasing the advisor.

## Code and CI

Write a failing regression test for new or changed behavior. Preserve existing assertions,
coverage and timeouts. Run other checks according to the repo and ticket. Stage exact paths, commit
by logical step, and self-review against the brief before publishing.

Run tests, typecheck, and lint in CI by default. The Mac hook blocks local runs.
WSL is a test host only. To run checks there, a coder must first acquire a Fleet slot with
`fleet test-slot take --host wsl`. If it exits 75, all slots are taken. Use CI in that case.
Run `fleet test-slot release` when the WSL run ends, including on failure or cancellation.

Update from the base as the repository requires and push only the authorized task branch.
Open or update its draft PR with the PR skill. Track CI running and start
`fleet watch ci <full-sha>`. End the turn and verify the project's task workflow succeeded
for that exact SHA when the watcher reports. On red CI, inspect the job logs, track Fixing,
correct the cause and watch the new SHA. Record inherited failures and their evidence.

## Follow-up Bugs

When the brief or a ruling calls for a follow-up Bug, include its outcome, current evidence,
acceptance criteria, stop condition and checks. Use these fields for the follow-up.

```
Blocked by: <#n of the confirmed blocker if open, or none>
Branch: `task/<area>/<short-cause>`. PR into <target branch>.
Owned paths: <exact repo-relative source path>, <exact repo-relative test path>
Milestone: <selected open milestone title>
Skills: worker, <other skills needed for the fix>
Kind: backend
Coder: <route>
Reviewer: <route>
Tier: backend, <easy or hard>
```

List the exact owned paths on one line, separated by commas. Use a glob only for ownership of
the whole directory. Use the target repository's PR base and an open milestone. For hr-relay,
use the newest open Bug's milestone, with `Staging cut` as the fallback. Choose the kind,
tier and routes that fit the fix and the operator's instructions.

Create the issue with its milestone and set its GitHub type to Bug. Run
`fleet ticket --project <repo> --body-file <ticket-file> --issue <n>` for the existing issue
to set its Project card and any declared blocker. Put `# <title>` above the issue body in
the ticket file. Before reporting the Bug, read it
back from tracking and confirm the saved `Blocked by:`, `Branch:`, `Owned paths:`, `Coder:`,
`Reviewer:` and `Tier:` lines, the milestone, the Bug type, the Project card and any blocker
link. Correct discrepancies and read the issue back again.

## Check acceptance evidence before closing

Read the current issue and its comments from tracking before closing the issue, enabling closure
through a PR, or running `fleet finish`. In `progress.md`, list each acceptance item that names
evidence and link the comment on that issue that contains the matching result or links to it.
Include evidence required by the brief even if it has no separate `Acceptance:` heading.

For each missing item, report `acceptance item <k> names evidence not posted on #<n>`, using its
position in the acceptance list and the issue number. If the brief has no list, number the
evidence requirements in the order they appear. Post the missing evidence and verify the
comment in tracking. If a result can only be obtained after merge and the merge is otherwise
cleared, merge without automatic issue closure, then post and verify the result. If you cannot
obtain or post a required result, stop and ask. Leave the issue open and defer `fleet finish`
until every required result is posted.

## Review and land

1. Track Reviewing and run `fleet review <full-sha>` on your green head. If no seat is free,
   retry at the next renewal. For a UI ticket, Fleet reports that green task CI clears review.
   For other tickets, end the turn while the reviewer works. Confirm the verdict in tracking
   for your current SHA before acting. After either verdict, run `fleet close-spawned <n>`
   to close the finished reviewer terminal.
2. On FIX, track Fixing, address the blocking findings and respond to the non-blocking ones.
   Push the fixes and repeat CI and review. At the third FIX on the current tier since the
   last ruling, run `fleet review <full-sha>` before another fix round. Exit 3 names the next
   tier or confirms Fleet asked for a decision at the top tier. If Fleet names a tier, save a
   handoff with all three findings and use `fleet ask` to request the orchestrator's
   `fleet reroute` to that tier. End the turn and renew when prompted until the successor
   takes over or the orchestrator replies. At the top tier, track Needs you and wait for the
   decision already requested.
3. Land only with green task CI and PUSH on the same PR head, or green CI alone when Fleet
   clears review. Use `fleet ask` for any required gate and wait for clearance. Track Merging,
   confirm the PR head still matches. Carry any post-merge checks from the verdict into the issue
   acceptance notes. Apply the acceptance evidence check before adding the closing keyword to
   the PR body and again before a merge that would close the issue. Merge using the repository's
   required checks and merge method. If the head changes, repeat CI and any required review
   before merging.
4. If the issue stayed open for post-merge evidence, apply the acceptance evidence check before
   closing it. Confirm the merge and issue closure in tracking. Post one close comment with this
   exact first line: `Review cost: <route>, <n> FIX rounds`. Copy the value of the issue's
   `Reviewer:` line verbatim, or use `none` and zero rounds if no reviewer ran. Count the
   ticket's trusted FIX verdicts across all rounds. Keep the literal `FIX rounds` for every count.

   Example: `Review cost: claude / claude-opus-5-5 / medium, 1 FIX rounds`

   Record the PR, merge commit, CI evidence and close comment. Recheck acceptance evidence before
   running `fleet finish`, including after a handoff or retry. The command
   closes any remaining spawned sessions and ends your session. If interrupted after merge,
   check for the close comment before posting it and rerun `fleet finish` to complete the
   report and cleanup.

## Handoff

At 350k context or when prompted by the hook, finish the current step and write a handoff under
`roadmap/tickets/<n>/` in the main checkout. Include the goal, branch and SHA, stage, PR and
review state, outstanding blockers and next action. Run `fleet handoff --file <handoff-file>`.
Fleet starts a successor on the same lease and stops this session. If it returns exit 75,
keep renewing the lease and retry at the next renewal.
