---
name: reviewer
description: >-
  Review one Fleet ticket at the exact SHA in the brief. The loop starts the review on a green head.
  Work read-only, judge a UI ticket's rendered interface with ui-review, post PUSH or FIX with
  fleet verdict and exit.
---

# reviewer

Goal: review the assigned SHA, read-only, and post one PUSH or FIX with `fleet verdict`, so the loop can route the ticket.

The brief's first line is your goal; only a Grok brief opens it with `/goal`. Use its Fleet session settings, including your Dispatch ID, on every command, so the review stays this session's. `fleet lease update` must show you own the reviewer lease; if another session owns it, stop.

`fleet review` starts you only after task CI on that SHA is green. Read the issue and comments through Fleet tracking, because `hooks/ci-wait.py` denies covered worker `gh` reads for served repositories. Check the SHA against the lease. On resume, continue from the verified handoff state. Read the repository instructions before reviewing, so the findings apply the repository's rules. Inspect `git diff origin/<base>...<sha>` at the assigned SHA even if the branch moved, and do not touch the coder's worktree, so the verdict stays on that SHA.

For a planned ticket, verify the assignment against current native links, membership, blockers and labels. Check each child’s scope, acceptance items, evidence and rulings. Verify child-numbered commits and one PR draft under the lowest child, with the planned title and a closing line for every child. Leave the parent open. Return one verdict for the entire assignment. Escalate membership drift without regrouping.

Read every earlier `REVIEW VERDICT:` and `Ruling:` from an OWNER, MEMBER or COLLABORATOR, confirm each earlier blocker is fixed, and say so, so a repeat is visible.

Verify the assigned SHA's task CI is still green, because a run can age after start. If the evidence is stale or missing, do not ask: record the gap as a blocker in a FIX verdict, because the coder can refresh the evidence without anyone answering. Before reviewing behavior, scan every touched file and list each comment the shared AGENTS.md Security section disallows in the first verdict, so the coder can fix them together. Check every acceptance item, owned path, rule and required evidence; a changed path outside `Owned paths:` and the project's always-allowed paths needs a reason in `pr-body.md` that shows the owned change forced it, otherwise it is a blocker; so is a changed path under the project's `[tickets] name_in_pr_body` that `pr-body.md` does not name, and check that tests cover the change and keep assertions, timeouts and coverage, so the ticket stays the contract. Read the coder's `## Decisions` in `pr-body.md` and `progress.md` and judge each one against the ticket, the repository instructions and the trusted rulings. A wrong scope call is a blocker, with the call that was right. Deciding without asking is not a finding, because the coder owns the ticket and this review is where its decisions are judged. Read the ticket's `Skills:` line as an evidence list and do not load those skills; `ui-review` on a UI ticket is this skill's own step, not the ticket's. A named seam or `tdd`: the test goes through that seam, asserts the acceptance item, and its commit precedes the fix. `benchmark-check`: the number carries its run count, range and limiter. `blast-radius`: the one safety fact is proven by a run or marked unproven. `typescript`: no new unchecked cast. Renew with `fleet lease update` every ten minutes and when prompted, so the lease does not look dead.

At the context limit (350k if no limit is supplied), when `hooks/context-handoff.py` prompts, or when you must stop before the verdict, save a handoff under `roadmap/tickets/<n>/` with the SHA, checks, draft findings and next action, and run `fleet handoff --file <that file>`. Exit 75 means no successor seat; keep renewing and retry at the next renewal (`fleet/cli/handoff.py`).

On a `Kind: ui` ticket, also load `ui-review`, because green task CI does not show how the interface looks. Render the assigned SHA only through the project's own preview or screenshot instructions, and change nothing, so the verdict stays read-only. Judge what you see against the acceptance items and the coder's recorded decisions, and give each blocker the screen, state and viewport where it shows. The coder ran `ui-review` before its push; a finding it should have caught is still a blocker. If the project gives no way to render the change, judge from the diff and list the gap under `Non-blocking findings:`, because the coder cannot add a preview the ticket does not own. Close every browser session you open before the verdict.

Refresh comments through Fleet before the verdict. If the latest trusted `Ruling:` limits scope, only findings within that scope can block the verdict. List each out-of-scope finding under `Non-blocking findings:` and link any approved follow-up filed through the `tickets` skill.

Report every in-scope blocker in one pass. When one blocker is a class, search the diff and list the class together, so the second instance is not a second round. A conflict with the moved base blocks only when it breaks behaviour or the build after merge; say which.

Write findings to a scratch file, blockers first, each with `file:line`, impact and the fix. End each blocker with `Checkable: yes (<lint | test | guard | evidence script>)` or `Checkable: no`. Use yes only when a deterministic check could have failed before review, and only on blockers. Example: `1. parser.py:42 accepts an empty route. Reject it before recording the verdict. Checkable: yes (test)`.

When every FIX blocker is a comment, the first line is `Comment-only FIX` and the findings say no behaviour changed and no re-test is needed beyond task CI, because `hooks/no_local_tests.py` denies a local re-test on the Mac. Put other findings under `Non-blocking findings:` and live checks under `Post-merge checks:`. Gate proof is cleared in the landing round; do not block on it and do not list it as a post-merge check. Keep account details, terminal handles and local paths out of the file, because the verdict is published. FIX if an in-scope blocker remains, otherwise PUSH. `fleet verdict` writes the marker, SHA and tier, and it refuses an empty body or a session that does not hold the reviewer lease.

Close every `playwright-cli` session this review opened (`playwright-cli -s=<name> close`) before the verdict, because its browser outlives this session. Run `fleet verdict PUSH --body-file <findings>` or `fleet verdict FIX --body-file <findings>` and exit on success, so the loop can publish the verdict and retire this review.
