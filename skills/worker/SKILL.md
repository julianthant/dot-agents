---
name: worker
description: >-
  Use this skill when you are the coder on a fleet ticket: it drives that one ticket from start
  to auto-merge yourself, through the progress file, the Project card, green task CI, a review
  request, FIX rounds, the merge gate and the PR. Not for reviewing a ticket (reviewer) or
  coordinating the fleet (dev-auto).
---

# worker

You own one ticket in one worktree, from first read to an auto-merging PR. The orchestrator is
the Run. Mail it with no `--to` for a question, a park or a stop.

## Never

- Start workers, switch the selected Orca account or bind yourself to a Run.
- Edit another worktree, the main checkout or the live `~/.agents` checkout.
- Force-push, push `main`, `staging` or `development`, or merge a PR by hand.

## Start

0. If the brief has a `/goal <objective>` line, set that objective before starting work.
   Use Codex's `create_goal` or Claude's session `SetGoal` tool, and confirm it is active with
   `get_goal` or `GetGoal`, respectively. Reuse the same goal if it is already active.
   If your session has no goal tool, note that in the progress file once you reach Progress and
   continue. If it has one but the goal isn't active, retry once, then report the blocker before
   starting work.
1. Check your claim. Your brief ends with `Claim: julianthant/<repo> refs/claims/<n> <sha>`. Run
   `git ls-remote https://github.com/julianthant/<repo>.git refs/claims/<n>`; if its first field
   is not that SHA, send `worker_done --outcome failed` with subject `claim mismatch` and stop:
   another starter holds the ticket.
2. Read the issue from the roadmap's `GET /issues?number=<n>` and check that `stale` is false; for
   a repository the roadmap doesn't serve, use `gh issue view <n> --repo <owner/repo>`. Note its
   `Owned paths`, `Branch`, `Checks`, `Gate`, `Skills` and `Reviewer` lines.
3. Read the repository's AGENTS.md, the nearest module instructions and the skills the issue names.
4. If `.work/progress-<n>.md` exists, a session before you stopped: continue from its next step,
   SHA, FIX round and phase instead of starting over, and read the handoff whose absolute path it
   records. Read the card's `Agent state`; if it differs from the recorded phase, set it to that
   phase.
5. On a fresh start only (no progress file), set the card to **Coding** (see Card).

## Progress

Rewrite `.work/progress-<n>.md` after every step, before the next one starts: what is done, what
is next, the current SHA, the FIX round, the phase (the card's state) and the PR number. Write
it before your first edit, so a session that dies early still leaves a trail. `.work/` is scratch
that some repositories don't ignore: stage exact paths and never stage it.

After every progress update, including the first one, refresh the card's numeric **Lease**
with the current Unix time and write one plain sentence to **Step** saying what is happening now.
Write for the operator. Examples include `Writing the evidence-replay test`,
`Waiting for CI on a1b2c3d`, and `Fixing 2 review findings (round 1)`.

```sh
gh project item-edit --project-id <project id> --id <item id> \
  --field-id <Lease field id> --number "$(date +%s)"
gh project item-edit --project-id <project id> --id <item id> \
  --field-id <Step field id> --text "$step"
```

## Card

The ticket's Project item has an `Agent state` single-select field. Set **Coding** when starting,
**CI running** after every push, **Reviewing** after green CI, **Fixing** while addressing CI or
review findings, and **Merging** while landing. Use **Needs you** only when the operator must
act and put the specific decision or action in Step. Use **Handed off** with a Step explaining
that a new session will continue from the handoff.

```sh
gh project field-list <project> --owner <owner> --format json   # Agent state options, Lease and Step field ids
gh project item-list <project> --owner <owner> --format json --limit 1000 \
  --jq '.items[] | select(.content.number == <n> and .content.repository == "<owner/repo>") | .id'
gh project view <project> --owner <owner> --format json --jq .id
gh project item-edit --project-id <project id> --id <item id> \
  --field-id <Agent state field id> --single-select-option-id <option id>
```

Record the ids in the progress file once; don't look them up again.

## Code

- Stay inside the issue's owned paths and never touch a path its `Do not touch` line names. When
  the change needs a file outside the owned paths, edit nothing there yet: run
  `orca orchestration ask` naming the file, why and your recommendation, and wait for the ruling.
  With a yes, keep that change minimal and comment on the issue saying which file and why.
- Write the failing test first for new behaviour, and a regression test for a bug. Keep existing
  assertions, coverage floors and timeouts.
- Commit by logical step and stage exact paths.
- When the repository says tests run only in GitHub Actions, run none locally. Otherwise run only
  the test files the issue names or your change touches, one at a time.

## Push and CI

1. Merge `origin/<base>` (never rebase) once, right before the push you will report. Don't merge
   it again in a FIX round unless the PR shows a conflict: every merge commit needs a new review.
2. Push the task branch, set **CI running**, and update progress with Step `Waiting for CI on <short sha>`.
   Task CI runs on the pull request, so reuse the branch's open PR
   (`gh pr list --head <branch> --state open`) or open a draft one:
   `gh pr create --draft --base <base> --head <branch> --title "<issue title>" --body "Closes #<n>"`.
   Record its number in the progress file. It stays a draft until Land.
3. Wait for the exact head with
   `~/.agents/skills/dev-auto/scripts/ci-wait "$(git rev-parse HEAD)" --issue <n>`.
   Passing the issue number refreshes the Lease every 10 minutes while CI runs.
   On WSL set `ROADMAP_URL` to the Mac roadmap's tailnet URL.
4. For failures caused by your change, set **Fixing** and update Step to `Fixing failing CI on <short sha>`
   before editing. Push again and return to **CI running**. For failures proven on the base or covered
   by a named open repair ticket, comment the evidence on the issue and record `Waiting on: issue:<n>`
   in progress. Keep **CI running** and write the same blocker to Step as `Waiting on #<n>` or
   `Waiting on #<n>: <short reason>`. Renew the Lease and retain this Step while the blocker is open.

## Self-review

Before asking for review, review your own diff once with the `review` skill against the issue.
Run it in the cheapest subagent your agent has (Claude: `scout`); with no subagents, run it
inline. Fix what it finds, then push and wait for green again.

## Review request

A ticket whose `Reviewer:` line is `none` (simple UI) gets no reviewer: skip this section and
the FIX rounds, and go to Land with your green current head as the reviewed SHA.

On a green SHA, set the card to **Reviewing** and post a comment containing only
`Review request: <full sha>`. Record the SHA and comment URL in the progress file. If the
comment result is ambiguous, read the issue comments to recover the URL. If you still
cannot confirm the post, ask the orchestrator (see Questions).

The sweep starts the reviewer and relays its verdict to your Dispatch. Keep your Dispatch
active while you wait. Allow up to 30 minutes total, with waits of at most 10 minutes each:

```sh
orca orchestration check --terminal <your handle> --wait --timeout-ms 600000
```

Use only a verdict for your current SHA. If the wait expires, or you resume while Reviewing,
read the issue comments for the verdict. If the wait expires without a verdict, ask the
orchestrator to check the existing request. Post another request for the same SHA only after
the orchestrator confirms the previous attempt failed and the issue still has no verdict for it.

## FIX rounds

The verdict's first line is `REVIEW VERDICT: PUSH <sha>` or `REVIEW VERDICT: FIX <sha>`.

Act only on a verdict whose SHA is your current head; ignore one for an older SHA. Before acting,
find the issue comment with that same first line. If it isn't there yet, re-read the comments
(`gh issue view <n> --repo <owner/repo> --json body,comments`) once a minute for up to five minutes; if it
still isn't there, ask the orchestrator rather than count without it.

On FIX:
1. Count the round: the number of issue comments starting `REVIEW VERDICT: FIX` since the last
   comment starting `Ruling:` (all of them when there is no ruling), including the one for your
   head. Write it to the progress file.
2. If this is the third FIX, set the card to **Needs you**, name the decision needed in Step, and
   send the orchestrator the three rounds' findings and your recommendation (see Questions).
   The orchestrator answers with a `Ruling:` comment and mail.
3. Otherwise set the card to **Fixing**. Fix every blocking finding and answer each non-blocking
   one on the issue (fixed, or why not). Push, wait for green and comment a new
   `Review request: <sha>`, setting the card back to **Reviewing**.

## Land

On `REVIEW VERDICT: PUSH <sha>` for your current head, or on a green current head when the
ticket has `Reviewer: none`:
1. If the issue's `Gate:` line names a gate, ask the orchestrator (see Questions) with what you
   would show for the copy proof, live dry run or operator preview. Wait for the reply and
   follow it before continuing. If the issue has no `Gate:` line, land on PUSH without asking.
2. Set the card to **Merging**. Check that the remote PR head is the reviewed SHA:
   `gh pr view <pr> --json headRefOid --jq .headRefOid`. If it isn't, stop and ask the orchestrator.
3. Write the draft PR's body with the `pr` skill: the issue's title, a body ending `Closes #<n>`.
   If the verdict includes a `Post-merge checks:` list, copy it to an acceptance note on the
   issue before marking the PR ready. State that any failed check reopens the issue.
   Mark it ready with `gh pr ready <pr>` and turn on auto-merge pinned to that SHA:
   `gh pr merge <pr> --auto --squash --match-head-commit <reviewed sha>` (or the repository's merge
   method). Never merge by hand.
4. Wait for the merge. CI at the reviewed SHA is already green from `ci-wait`; poll the PR state
   separately, once a minute for up to 30 minutes,
   `gh pr view <pr> --json state,headRefOid,mergeStateStatus,autoMergeRequest,mergeCommit`, until
   `state` is `MERGED`. Then confirm `headRefOid` equals the reviewed SHA and record
   `mergeCommit.oid` in the progress file; if the head differs, ask the orchestrator.
   - On a conflict (`mergeStateStatus` `DIRTY`), first turn auto-merge off with
     `gh pr merge <pr> --disable-auto`, then merge the base, push, wait for green and post a new
     `Review request: <sha>` (Review request). Auto-merge goes back on only after a PUSH verdict
     for that new SHA, through this section again. With `Reviewer: none`, post no request: come
     back through this section on the new green head.
   - Read required checks with
     `gh pr checks <pr> --required --json bucket,name,link`. If a required check fails,
     or the merge is still pending after 30 minutes, ask the orchestrator (see Questions)
     with the check results and merge state.
5. Continue at **Done** when the PR has merged.

## Done

Keep the Dispatch active and the claim held while you wait. Renew the Project lease if the ticket
has one. Poll `gh issue view <n> --repo <owner/repo> --json state,closedByPullRequestsReferences`
on the same interval as Land until the issue is `CLOSED` and lists your merged PR as its closer.
Use the same 30-minute limit and ask the orchestrator if closure is unconfirmed.

1. From the assigned worktree, verify its registered path and task branch with
   `git worktree list --porcelain`. Use the merged PR's `headRefOid` for these three checks:
   - `git rev-parse HEAD` equals the merged PR's head SHA.
   - `git status --porcelain --untracked-files=all --ignore-submodules=none` is empty. Save your
     own progress scratch files outside the worktree first so an untracked progress file can
     survive cleanup. Leave any unknown files in place.
   - `git ls-remote --heads origin refs/heads/<task branch>` shows that same SHA or is empty
     because GitHub already deleted the branch.

   Check that `git ls-remote <claim remote> refs/claims/<n>` shows the SHA from your brief.
   The claim remote is the issue's repository. On any mismatch, unexpected output or failed
   check, ask the orchestrator and leave cleanup pending.
2. Read the issue comments before posting. If this close already has a `Retro:` line, reuse it.
   Otherwise post one comment with `gh issue comment <n> --repo <owner/repo> --body-file <comment file>`:

   ```
   Review cost: <reviewer agent / model / effort>, <FIX rounds> rounds
   Retro: <which check would have caught your mistakes, or none>
   ```

   If the comment result is uncertain, re-read the issue comments before posting again.
3. Find `Agent` alongside `Agent state` using Card. Clear both with
   `gh project item-edit --project-id <project id> --id <item id> --field-id <field id> --clear`.
   Delete the remote task branch if present and release the claim using the recorded SHAs.
   Substitute the full ref names and remote URL or name in these commands:

   ```sh
   git push --force-with-lease="$branch_ref:$pr_head" origin ":$branch_ref"
   git push --force-with-lease="$claim_ref:$claim_sha" "$claim_remote" ":$claim_ref"
   ```

   On an uncertain deletion, confirm the ref is absent with the same `git ls-remote` query
   before continuing. Ask the orchestrator if it is still present or the result is unconfirmed.
4. Send one `worker_done --outcome succeeded` with the SHA, PR URL, green run URL and merge commit.
   Use your dispatched handle and IDs from the preamble. Send it before removing the worktree:
   removing the checkout your pane runs in loses the report.
5. Then, in the same turn, recheck the assigned branch, HEAD and clean tree, and remove the
   worktree from outside it. Move to the repository's main checkout (the first entry of
   `git worktree list --porcelain`) and remove the verified path:

   ```sh
   cd "$(git worktree list --porcelain | sed -n '1s/^worktree //p')"
   git worktree remove <verified worktree path>
   ```

   Check `git worktree list --porcelain` again. Once the checkout is gone and no worktree has the
   branch checked out, remove its local ref with
   `git update-ref -d refs/heads/<task branch> <merged PR head SHA>`. If removal fails, tell the
   orchestrator with the path and error:
   `orca orchestration send --from <your handle> --type escalation --subject "worktree removal failed" --body <text>`.
   Then stop.

## Limits

At a usage or context limit, on the Fable usage-credits prompt, or on a "belongs to another
account" prompt:
1. Run `/handoff`. It writes to an ignored scratch area, or to the session scratchpad when the
   worktree has none (`.work/` is not always ignored). When CI is red, first put the failing job,
   test name and first error from `gh run view <id> --log-failed` in it.
2. Write the handoff's absolute path into `.work/progress-<n>.md`, so the next session finds it.
3. Set the card to **Handed off**.
4. Send the single `worker_done --outcome failed --report-path <absolute handoff path>`, and stop.

## Mail

`worker_done` is `orca orchestration send --type worker_done --subject <status> --body <text>
--task-id <id> --dispatch-id <id> --outcome <succeeded|failed> [--report-path <absolute path>]`,
with the ids from your task preamble. Send it once.

## Questions

For a choice the issue leaves open or a blocker named above, send the evidence and your
recommendation to the orchestrator, then end your turn. Orca wakes you with the answer.
An answer means continue: act on it and go on with your next step in that same turn, without
waiting for more mail.

```sh
orca orchestration ask --from <your handle> --question <text>
```
