---
name: reviewer
description: >-
  Review one Fleet ticket at the exact SHA in the brief. The loop starts the review on a green head.
  Work read-only, post PUSH or FIX with fleet verdict and exit.
---

# reviewer

Goal: review the assigned SHA, read-only, and post one PUSH or FIX with `fleet verdict`, so the loop can route the ticket.

Confirm the brief's `/goal` and use its Dispatch ID on every command, so the review stays this session's. `fleet lease update` must show you own the reviewer lease; if another session owns it, stop.

`fleet review` starts you only after task CI on that SHA is green. Read the issue through Fleet tracking, because `hooks/ci-wait.py` denies a worker's `gh` read, and check the SHA against the lease. On resume, continue from the handoff. Inspect `git diff origin/<base>...<sha>` at the assigned SHA even if the branch moved, and do not touch the coder's worktree, so the verdict stays on that SHA.

Read every earlier `REVIEW VERDICT:` and `Ruling:` from an OWNER, MEMBER or COLLABORATOR, confirm each earlier blocker is fixed, and say so, so a repeat is visible.

Verify the assigned SHA's task CI is still green; if the evidence is stale or missing, `fleet ask`, because a run can age after start. Before behaviour, list every comment the shared AGENTS.md Security section does not allow, so the comment bar is the first finding. Check every acceptance item, owned path, rule and required evidence, and check that tests cover the change and keep assertions, timeouts and coverage, so the ticket stays the contract. Renew with `fleet lease update` every ten minutes and when prompted, so the lease does not look dead.

When `hooks/context-handoff.py` prompts, or you must stop before the verdict, write `roadmap/tickets/<n>/` a handoff with the SHA, checks, draft findings and next action, and run `fleet handoff --file <that file>`. Exit 75 means no successor seat; renew and retry (`fleet/cli/handoff.py`).

Refresh comments before the verdict. A trusted `Ruling:` that limits scope means only in-scope findings can block, so the ruling is the scope. Open a `<feature> / <lane>` issue for each out-of-scope finding and link it under `Non-blocking findings:`.

Report every in-scope blocker in one pass. When one blocker is a class, search the diff and list the class together, so the second instance is not a second round. A conflict with the moved base blocks only when it breaks behaviour or the build after merge; say which.

Write findings to a scratch file, blockers first, each with `file:line`, impact and the fix. End each blocker with `Checkable: yes (<lint | test | guard | evidence script>)` or `Checkable: no`. Use yes only when a deterministic check could have failed before review, and only on blockers. Example: `1. parser.py:42 accepts an empty route. Reject it before recording the verdict. Checkable: yes (test)`.

When every FIX blocker is a comment, the first line is `Comment-only FIX` and the findings say no behaviour changed and no re-test is needed beyond task CI, because `hooks/no_local_tests.py` denies a local re-test on the Mac. Put other findings under `Non-blocking findings:` and live checks under `Post-merge checks:`. Keep account details, terminal handles and local paths out of the file, because the verdict is published. FIX if an in-scope blocker remains, otherwise PUSH. `fleet verdict` writes the marker, SHA and tier, and it refuses an empty body or a session that does not hold the reviewer lease.

Run `fleet verdict PUSH --body-file <findings>` or `fleet verdict FIX --body-file <findings>` and exit, so the loop can publish the verdict and retire this review.
