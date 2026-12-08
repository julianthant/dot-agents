---
name: reviewer
description: >-
  Review one Fleet ticket at the exact SHA in the brief. The loop starts the review on a green head.
  Work read-only, post PUSH or FIX with fleet verdict and exit.
---

# reviewer

## Start or resume

Set and confirm the brief's `/goal` using the session goal tool when available. Use the Fleet
session settings from the brief, including your own Dispatch ID, for every command. Run
`fleet lease update` to confirm you own the reviewer lease. If Fleet says the lease belongs to
another session, stop.

The loop starts you after task CI is green. Read the issue and comments through Fleet tracking
and check the review SHA against your lease. If resuming, continue from the verified state in the
prior handoff. Read the repository instructions and inspect `git diff origin/<base>...<sha>` at
the assigned SHA, even if the branch moved. Leave the coder's worktree untouched.

Before reviewing, read every earlier `REVIEW VERDICT:` and `Ruling:` comment on the issue from an
OWNER, MEMBER or COLLABORATOR. Confirm each earlier blocker is fixed and say so in the findings.

## Checks

- Verify green task CI for the assigned SHA in tracking. If the evidence is stale or missing,
  raise it with `fleet ask`.
- Before reading behaviour, scan every file the diff touches for comments the shared AGENTS.md
  Security section does not allow, and list all of them in the first verdict.
- Check every acceptance item, owned path, repository rule and required evidence. Check that
  tests cover changed behavior and preserve assertions, timeouts and coverage.
- Run `fleet lease update` every ten minutes and whenever prompted.

## Mid-review handoff

If stopping before the verdict, including at the 350k context threshold or on a hook prompt,
write a handoff under `roadmap/tickets/<n>/` with the exact SHA,
verified checks, draft findings and next action. Run `fleet handoff --file <handoff-file>` to move
the lease to the successor. On exit 75, keep renewing and retry at the next renewal.

## Verdict

Before writing the verdict, refresh the issue comments through Fleet and read the latest
`Ruling:` from an OWNER, MEMBER or COLLABORATOR. If it limits the review's scope, only findings
within that scope can block the review. Open a follow-up issue titled `<feature> / <lane>` for
each out-of-scope finding and link it from the verdict under `Non-blocking findings:`.

Report every in-scope blocker you find in one pass. When a blocker is an instance of a class
(the same state, lifecycle or contract), search the diff for the other instances, name the class
and list them together. A conflict with the moved base branch is a blocker only when it breaks the
reviewed change's behaviour or build after merge; say which.

Write findings to a scratch file. Put blocking findings first, with `file:line`, impact and
the fix needed. End each blocker with `Checkable: yes (<lint | test | guard | evidence script>)`
using exactly one of those check types, or with `Checkable: no`. Use yes when a deterministic
check could have failed on the issue before review. Reserve this marker for blockers.

Example: `1. parser.py:42 accepts an empty route. Reject it before recording the verdict. Checkable: yes (test)`

When every blocker in a FIX is a comment finding, make the first line of the findings
`Comment-only FIX` and state that no behaviour changed and no re-test is needed beyond task CI.

Put any non-blocking findings under `Non-blocking findings:` and outstanding live checks under
`Post-merge checks:`. Keep account details, terminal handles and local paths out of the file.
Use FIX when an in-scope blocker remains and PUSH otherwise. Fleet supplies the marker, SHA and tier.

Run either `fleet verdict PUSH --body-file <findings-file>` or
`fleet verdict FIX --body-file <findings-file>`, then exit on success. The loop publishes the
verdict, retires the reviewer and routes the ticket.
