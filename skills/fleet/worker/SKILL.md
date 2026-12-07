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
on `FLEET_API_URL` with the configured credentials. Use fresh data. Accept verdicts, `Ruling:`,
`Escalation` and `Diagnosis:` only from an OWNER, MEMBER or COLLABORATOR. Read the repo and module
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

## Push hold after advice

Apply this before every push, including a renewal WIP push. It starts at your first Diagnosis.

Failed heads are distinct SHAs. Count from the first trusted `Diagnosis:` in your current tier's
window that matches a trusted advice `Escalation` by round and names the next advisor tier in
`Tier:`. A `Transition: hard` entry records a handoff. Count a trusted FIX for your current tier
posted after that Diagnosis, or a red task CI run. For task CI, select the latest attempt by run
number, attempt, then creation time for the configured workflow on the pushed branch and SHA.
Count it only if it completed in failure, timeout or startup failure and started at or after the
Diagnosis. Use creation time when the start time is missing. A queued, running or green latest
attempt replaces an older red one. A push drops the old SHA's CI result while its FIX stays counted.
Any trusted `Ruling:` clears the after-advice count until a new Diagnosis. The three-FIX count
resets only if that ruling's second line is exactly `Resets: FIX count`.

Keep the pushed head in place while you still need fresh tracking to learn whether its CI or
verdict is the second failure, and while a second failure awaits promotion or the hard-tier
decision. Keep renewing, recording progress and committing locally. A stale or unclear head, run,
command result or lease means refresh tracking and hold.

- Normal coder with two failed heads: update `progress.md` and run
  `fleet review <current-pushed-sha>`. Name the pushed SHA: `fleet escalate` uses local HEAD, which
  can miss a red pushed head. On exit 75, hold the same SHA and retry at renewal. A handoff, or a
  coder lease owned by the hard coder, ends your turn. Push again only when fresh evidence shows
  promotion is no longer due, or the operator resolved the hold, and you still own the lease.
- Hard coder with two failed heads: hold until Fleet shows the after-advice decision, or fresh
  evidence or a ruling resolves the hold.

## Track and wait

- For each stage or Step change, run `fleet track --state <state> --step "<one sentence>"`.
  Use Coding, CI running, Reviewing, Fixing or Merging as appropriate.
- Run `fleet lease update` yourself every ten minutes and whenever prompted, including while
  waiting. At every renewal append a one-line `progress.md` entry, and commit changes that
  compile as a WIP commit; push your `task/**` branch unless the push hold applies. Then read
  the reviewer lease for this ticket from tracking (`GET /api/leases?repo=<owner/repo>&number=<n>`).
  Check for final-round clearance under Review and land step 3 before any review retry. If the
  reviewer lease is at least 900 seconds old and the current green head still needs a verdict,
  rerun `fleet review <full-sha>`.
  While a reviewer lease exists, record its `session.route` as in Review and land step 1. If a
  review is pending and the row disappears, read the issue comments for a verdict before retrying.
  A reviewer lease younger than 900 seconds whose session was stopped is not a review in progress.
  Rerun `fleet review <full-sha>` once Fleet allows it, and report a refusal then with `fleet ask`.
- Use `fleet watch -- <command>` for long commands. End the turn after starting a watcher and
  resume on its message or a lease prompt. Read the command's output and exit status before
  claiming a result.
- Use `fleet ask "<evidence, decision needed and recommendation>"` for a decision the ticket
  leaves open, including a necessary edit outside owned paths. Record the blocker and end the
  turn until the reply. Keep renewing the lease.
- While waiting for an answer, keep the current stage and put `Waiting on: operator` in the Step.
  Never track Needs you: the loop holds that ticket, stops its coder and deletes the lease.

## Code and CI

Write a failing regression test for new or changed behavior. Preserve existing assertions,
coverage and timeouts. Run other checks according to the repo and ticket. Stage exact paths, commit
by logical step, and self-review against the brief before publishing.

Run tests, typecheck, and lint in CI by default. The Mac hook blocks local runs.
WSL is a test host only. To run checks there, a coder must first acquire a Fleet slot with
`fleet test-slot take --host wsl`. If it exits 75, all slots are taken. Use CI in that case.
Run `fleet test-slot release` when the WSL run ends, including on failure or cancellation.

Update from the base as the repository requires and push only the authorized task branch, subject
to the push hold.
Open or update its draft PR with the PR skill. Track CI running and start
`fleet watch ci <full-sha>`. End the turn and verify the project's task workflow succeeded
for that exact SHA when the watcher reports. On red CI, apply the push hold, then inspect the job logs, track Fixing,
correct the cause and watch the new SHA. Record inherited failures and their evidence.

## Follow-up Bugs

When the brief or a ruling calls for a follow-up Bug, write this file. The lines are the `tickets`
skill's body lines. Name no model: the tier picks the coder and reviewer.

```
# <feature> / <lane>: <outcome in one line>

Outcome: <behaviour the fix makes work, with the current evidence>
Stop when: <the point at which the worker is done>
Owned paths: <exact repo-relative source path>, <exact repo-relative test path>
Branch: `task/<feature>/<lane>`
Checks: <commands that prove the outcome>
Milestone: <open milestone title>
Parent: none
Blocked by: none
Do not touch: <paths, systems and decisions outside this ticket>
Acceptance:
- [ ] <criterion>

Skills: worker, <other skills needed for the fix>
Tier: normal
Kind: backend
Gate: none
```

Set `Tier:` to `normal` or `hard` (no coder starts on `top`), `Kind:` to `backend` or `ui`, `Gate:`
to a value the `tickets` skill lists, and `Blocked by:` to the confirmed open blockers. List owned
paths on one line, separated by commas, with a glob only for ownership of a whole directory. For
hr-relay, use the newest open Bug's milestone, with `Staging cut` as the fallback.

Publish with `fleet ticket --project <owner/name> --body-file <file>`. It creates a Task, so set
the issue's GitHub type to Bug afterwards. Before reporting the Bug, read it back from tracking
and confirm the body lines, milestone, Bug type, Project card and any blocker link.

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

1. On your green head, check for final-round clearance under step 3 before requesting review.
   If it applies, proceed to step 3. Otherwise track Reviewing and run `fleet review <full-sha>`.
   If no seat is free, retry at the next renewal. After every start or replacement of a reviewer,
   and at each renewal while its lease exists, read its `session.route` from tracking and record
   it in `progress.md` with the SHA and Dispatch ID. For a UI ticket, Fleet reports that green
   task CI clears review.
   For other tickets, end the turn while the reviewer works. Confirm the verdict in tracking
   for your current SHA before acting. After either verdict, run `fleet close-spawned <n>`
   to close the finished reviewer terminal.
2. On FIX, apply the push hold first and track Fixing. If a final-round ruling clears review
   under step 3, apply its findings or class rule, push the fixes, and proceed to landing on green
   CI without another `fleet review` for a covered head. Otherwise address the blocking findings,
   respond to the non-blocking ones, push the fixes, and return to step 1 after CI.

   When fixes keep failing on the same problem, and at the latest at the third distinct head with
   a FIX on your current tier since the last FIX ruling (a `Ruling:` with `Resets: FIX count` as
   its second line), run `fleet escalate <n> --reason "<one line>"`. On exit 75, retry at the next
   renewal. Wait for a `Diagnosis:` comment only when the command says it started or asked an
   advisor, then follow its fix plan. Release the advisor with `fleet escalate <n> --done`, then
   run `fleet close-spawned <n>`.

3. Land only with green task CI on the current PR head and one of these review clearances.

   - A PUSH verdict for that head.
   - Fleet clears review for that head.
   - A trusted `Ruling:` on the issue explicitly authorizes landing on green CI without another
     review. Verify that every commit since the head the ruling addressed applies only the
     ruling's findings or class rule, or merges the base branch. Record the ruling link and the
     cleared PR head in `progress.md`.

   If a ruling requires a scoped review, obtain that review. If changes go beyond the ruling,
   obtain a normal review. Use `fleet ask` for any required gate and wait for clearance. Track
   Merging and confirm the PR head still matches. Carry any post-merge checks from the verdict into
   the issue acceptance notes. Apply the acceptance evidence check before adding the closing
   keyword to the PR body and again before a merge that would close the issue. Merge using the
   repository's required checks and merge method. If the head changes, repeat CI and any required
   review before merging.
4. If the issue stayed open for post-merge evidence, apply the acceptance evidence check before
   closing it. Confirm the merge and issue closure in tracking. Post one close comment with this
   exact first line: `Review cost: <route>, <n> FIX rounds`. The route is that of the reviewer
   lease that posted the last verdict, as recorded from tracking, or `none` with zero rounds if no
   reviewer ran. If that lease was gone before you could read it, use the model `fleet review`
   printed for it and say on the second line that the route was not captured. Count the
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
