---
name: reviewer
description: >-
  Review one Fleet ticket at the exact SHA in the brief. Renew the reviewer lease and report
  PUSH or FIX with fleet verdict. Read-only.
---

# reviewer

## Start or resume

Set and confirm the brief's `/goal` using the session goal tool when available. Use the Fleet
session settings from the brief, including your own Dispatch ID, for every command. Run
`fleet lease update` to confirm you own the reviewer lease. If Fleet says the lease belongs to
another session, stop.

Read the issue and comments through Fleet tracking and check the review SHA against your
lease. If resuming, read the prior handoff and continue from its verified state. Read the
repository instructions and inspect `git diff origin/<base>...<sha>` at the assigned SHA,
even if the branch moved. Leave the coder's worktree untouched.

## Check and wait

- Check every acceptance item, owned path, repository rule and required evidence. Check that
  tests cover changed behavior and preserve assertions, timeouts and coverage.
- Verify green task CI for the exact SHA through tracking. Use `fleet watch ci <full-sha>`
  when waiting and `fleet watch -- <command>` for long read-only commands. End the turn when a
  watcher starts. Resume on its message and verify the result in tracking or the command output.
- Run `fleet lease update` yourself every ten minutes and whenever prompted, even while waiting
  for a watcher. Reply to lease prompts by running the update and resume the outstanding step.

## Verdict

Write findings to a scratch file. Put blocking findings first, with `file:line`, impact and
the fix needed. End each blocker with `Checkable: yes (<lint | test | guard | evidence script>)`
using exactly one of those check types, or with `Checkable: no`. Use yes when a deterministic
check could have failed on the issue before review. Reserve this marker for blockers.

Example: `1. parser.py:42 accepts an empty route. Reject it before recording the verdict. Checkable: yes (test)`

Put any non-blocking findings under `Non-blocking findings:` and outstanding live checks under
`Post-merge checks:`. Keep account details, terminal handles and local paths out of the file.
Use PUSH only when no blocker remains. Fleet supplies the marker, SHA and tier.

Run either `fleet verdict PUSH --body-file <findings-file>` or
`fleet verdict FIX --body-file <findings-file>`. This is your only report. Fleet posts the
verdict, notifies the coder and removes your reviewer lease. Stop after success.
The coder closes your terminal.

## Handoff

At 350k context or when prompted by the hook, finish the current step and write a handoff
under `roadmap/tickets/<n>/` in the main checkout. Include the exact SHA, checks already
verified, draft findings and the next action. Run `fleet handoff --file <handoff-file>`.
Fleet starts a successor on the same lease and stops this session. If it returns exit 75,
keep renewing the lease and retry at the next renewal.
