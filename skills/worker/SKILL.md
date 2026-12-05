---
name: worker
description: >-
  Use this skill when you are the coder on a fleet ticket. It covers the progress file,
  the Project card, green task CI, a review
  request, FIX rounds, the merge gate and the PR. Not for reviewing a ticket (reviewer) or
  coordinating the fleet (dev-auto).
---

# worker

You own one ticket in one worktree, from first read until your PR merges. The orchestrator is
the Run. Mail it with no `--to` for a question, a park or a stop.

## Never

- Start workers except your ticket reviewer through the seat picker, switch the selected Orca account or bind yourself to a Run.
- Edit another worktree, the main checkout or the live `~/.agents` checkout.
- Force-push or push `main`, `staging` or `development`.
- Merge a PR by hand outside the dot-agents procedure in Land.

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
2. Read the issue and its comments (see Roadmap reads). Note its `Owned paths`, `Branch`,
   `Checks`, `Gate`, `Skills` and `Reviewer` lines, including scope additions in comments.
3. Read the repository's AGENTS.md, the nearest module instructions and the skills the issue names.
4. If `.work/progress-<n>.md` exists, a session before you stopped: continue from its next step,
   SHA, FIX round and phase instead of starting over, and read the handoff whose absolute path it
   records. Read the card's `Agent state`; if it differs from the recorded phase, set it to that
   phase.
5. On a fresh start only (no progress file), set the card to **Coding** if needed (see Card).

## Roadmap reads

Use the short repo name (`hr-relay` or `dot-agents`) for `repo`, the full owner/repo for
`slug`, and the ticket's issue number for `issue`. On WSL set `ROADMAP_URL` to the Mac roadmap's
tailnet URL. Use only successful, fresh results:

```sh
roadmap() {
  curl -fsS --max-time 5 "${ROADMAP_URL:-http://127.0.0.1:8790}/$1" |
    jq -ce 'select(.stale == false and .data != null) | .data'
}
```

- For HR Relay read `roadmap "issues?number=$issue"`. For dot-agents read
  `roadmap "agent-issues?number=$issue"`. Both include the issue body and Project card.
- Read comments from `roadmap "comments?repo=$repo&number=$issue&page=$page"`, starting at page 1.
  Read in order until a page contains fewer than 100 comments. Use the complete list for
  verdict matching, FIX round counts and duplicate comment checks. Use the sweep's trust rule
  for request, verdict and ruling markers: `author_association` must be `OWNER`, `MEMBER` or
  `COLLABORATOR`. Take scope additions from the operator.
- Read one PR using `roadmap "prs?repo=$repo&number=$pr"`, including merged or closed PRs.
  For issue closure use `roadmap "issue?repo=$repo&number=$issue"`.
- List runs with `roadmap "runs?repo=$repo&sha=$sha"` or
  `roadmap "runs?repo=$repo&branch=$branch"` (URL-encode a branch with reserved characters).
  Read one run with `roadmap "runs?repo=$repo&id=$run"`. For task CI, prefer `ci-wait`.
- Use that run's `id` and `run_attempt` to read
  `roadmap "jobs?repo=$repo&id=$run&attempt=$attempt"`. For a failed run, read
  `roadmap "failed-job-log?repo=$repo&id=$run&attempt=$attempt"` for up to 20 failed jobs and
  their bounded log tails. Each entry has `job` and `tail` fields. A fresh empty list means the
  attempt has no failed jobs. Inspect the fresh response envelope for `truncated: true` if you
  need to check whether more jobs failed. The `roadmap` helper prints only the `data` list.
- Read `roadmap full-runs` for recent `full.yml` runs on HR Relay's `development` branch,
  ordered newest first. Check the relevant jobs before treating a run as executed.

If a lookup is pending, stale or unavailable, wait and retry through the roadmap. A pending
page doesn't end a scan. Follow each step's wait limit and report if fresh evidence is still
unavailable. Ask the Run about reads for repositories the roadmap doesn't serve.

The fleet uses the Bash PreToolUse entry in `~/.agents/hooks/ci-wait.json` on Mac and WSL.
For an account missing the entry, merge it into `~/.claude/settings.json` or the active Codex
account's `hooks.json`, reload the session, and trust the hook in Codex. In a live Orca dispatch
it directs shell-tool GitHub reads to the roadmap and permits the GitHub writes used below.

When posting issue comments, use REST and save the returned URL:

```sh
gh api -X POST "repos/$slug/issues/$issue/comments" -F "body=@$comment_file" --jq .html_url
```

## Progress

Rewrite `.work/progress-<n>.md` after every step, before the next one starts: what is done, what
is next, the current SHA, the FIX round, the phase (the card's state) and the PR number. Write
it before your first edit, so a session that dies early still leaves a trail. `.work/` is scratch
that some repositories don't ignore: stage exact paths and never stage it.

Write one plain sentence to **Step** when the displayed step changes. Write for the operator,
for example `Writing the evidence-replay test`, `Waiting for CI on a1b2c3d`, or
`Fixing 2 review findings (round 1)`.

```sh
gh project item-edit --project-id <project id> --id <item id> \
  --field-id <Step field id> --text "$step"
```

## Card

The ticket's Project item has an `Agent state` single-select field. Set **Coding** when starting,
**CI running** after every push, **Reviewing** after green CI, **Fixing** while addressing CI or
review findings, and **Merging** while landing. Use **Needs you** only when the operator must
act and put the specific decision or action in Step. Use **Handed off** with a Step explaining
that a new session will continue from the handoff.

Read `roadmap project` once for the Project id, field ids and single-select options. Find the
card id and current values in the issue's `projectItems.nodes` entry for Project 5 owned by
`julianthant`. Record the ids and last confirmed values in progress. Write **Agent state** and
**Step** only when their respective values change. If an edit receipt is ambiguous, wait for
the roadmap to reflect the result before retrying.

```sh
gh project item-edit --project-id <project id> --id <item id> \
  --field-id <Agent state field id> --single-select-option-id <option id>
```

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
   Reuse the PR number in progress. On the first push, read `roadmap prs` and look for an exact
   `head` match in `devPrs` (HR Relay) or `agentPrs` (dot-agents). If none exists, create a draft
   using the PR skill. If the create receipt is ambiguous, wait for the PR to appear in the
   roadmap before retrying. Task CI for dot-agents runs on the PR.

   ```sh
   gh api -X POST "repos/$slug/pulls" -f "head=$branch" -f "base=$base" \
     -f "title=$title" -F draft=true -F "body=@$body_file" --jq .number
   ```

   Record the number in progress. The PR stays a draft until Land.
3. Wait for the exact head with
   `~/.agents/skills/dev-auto/scripts/ci-wait "$(git rev-parse HEAD)"`.
   On WSL set `ROADMAP_URL` to the Mac roadmap's tailnet URL.
4. For failures caused by your change, set **Fixing** and update Step to `Fixing failing CI on <short sha>`
   before editing. Push again and return to **CI running**. For failures proven on the base or covered
   by a named open repair ticket, comment the evidence on the issue and record `Waiting on: issue:<n>`
   in progress. Keep **CI running** and write the same blocker to Step as `Waiting on #<n>` or
   `Waiting on #<n>: <short reason>`. Retain this Step while the blocker is open.

## Self-review

Before asking for review, review your own diff once with the `review` skill against the issue.
Run it in the cheapest subagent your agent has (Claude: `scout`); with no subagents, run it
inline. Fix what it finds, then push and wait for green again.

## Review request

Outside dot-agents, a ticket with `Reviewer: none` skips this section and the FIX rounds.
Go to Land with your green current head as the reviewed SHA.

On a green SHA, set the card to **Reviewing** and post a comment containing only
`Review request: <full sha>`. Record the SHA and comment URL in the progress file. If the
comment result is ambiguous, read the issue comments to recover the URL. If you still
cannot confirm the post, ask the orchestrator (see Questions).

Read fresh issue comments before starting. If the current SHA already has a trusted verdict,
continue with it. Otherwise start one reviewer for the request from your ticket worktree:

```sh
python3 ~/.agents/skills/dev-auto/scripts/seat.py start --role reviewer --repo "$repo" \
  --issue "$issue" --claim "$claim_sha" --review-sha "$sha" --checkout "$PWD" \
  --from "$worker_handle" --coder-dispatch "$worker_dispatch"
```

Use your Dispatch and handle from the Orca preamble. The picker checks the live coder, its
admitted claim, the published head and its green task CI. It reads the issue's Reviewer line
and chooses a model different from the coder's. Record the reviewer Dispatch from the receipt.
The picker allows one live reviewer per SHA and assigns a stable launch request to each attempt.
On resume, reuse the recorded reviewer. If a launch receipt was lost, repeat the command to
reconcile the attempt. An already-started or already-dispatched reply means to wait for that
reviewer. When the recorded Dispatch has settled without a verdict, repeat the command with the
same SHA and issue comment to start a replacement. If no seat is available, use the same command
when a seat frees up. Ask the Run if the receipt remains uncertain.

The reviewer posts its verdict on the issue and sends it directly to your Dispatch. Keep your
Dispatch active while you wait. Allow up to 30 minutes total, with waits of at most one minute
each:

```sh
orca orchestration check --terminal <your handle> --wait --timeout-ms 60000
```

Use only a verdict for your current SHA. Between waits and on resume, read the issue comments
for the verdict. If the total wait expires without a verdict, ask the Run to check the existing
review request and include its Dispatch if known. Keep the existing request for that SHA.

## FIX rounds

The verdict's first line is `REVIEW VERDICT: PUSH <sha>` or `REVIEW VERDICT: FIX <sha>`.

Act only on a verdict whose SHA is your current head; ignore one for an older SHA. Before acting,
find the issue comment with that same first line. If it isn't there yet, re-read the roadmap
comments once a minute for up to five minutes. If it still isn't there, ask the orchestrator.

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

Land after green CI and `REVIEW VERDICT: PUSH <sha>` for your current head. Outside dot-agents,
a ticket with `Reviewer: none` can land once CI passes on its current head.

1. If the issue's `Gate:` line names a gate, ask the orchestrator (see Questions) with what you
   would show for the copy proof, live dry run or operator preview. Wait for the reply and
   follow it before continuing. If the issue has no `Gate:` line, land on PUSH without asking.
2. Set the card to **Merging**. Check the numbered PR's `headRefOid` through the roadmap.
   If it differs from the reviewed SHA, stop and ask the orchestrator.
3. Write the draft PR's body with the `pr` skill: the issue's title, a body ending `Closes #<n>`.
   If the verdict includes a `Post-merge checks:` list, copy it to an acceptance note on the
   issue before marking the PR ready. State that any failed check reopens the issue. Update the
   body with `gh api -X PATCH "repos/$slug/pulls/$pr" -F "body=@$body_file" --silent`.
   Mark it ready with `gh pr ready <pr>`.
   - In dot-agents, follow the Git rule in [AGENTS.md](../../AGENTS.md#git). With a
     `REVIEW VERDICT: PUSH` and green CI at the current head, merge your PR with
     `gh pr merge <pr> --merge --match-head-commit <reviewed sha>`.
   - In other repositories, turn on auto-merge with
     `gh pr merge <pr> --auto --squash --match-head-commit <reviewed sha>` (or the repository's
     merge method).
4. Wait for the merge. CI at the reviewed SHA is already green from `ci-wait`; poll the PR state
   through the numbered roadmap PR once a minute for up to 30 minutes, until
   `state` is `MERGED`. Then confirm `headRefOid` equals the reviewed SHA and record
   `mergeCommit.oid` in the progress file; if the head differs, ask the orchestrator.
   - On a conflict (`mergeStateStatus` `DIRTY`), disable auto-merge with
     `gh pr merge <pr> --disable-auto` if it is enabled. Merge the base, push, wait for green CI,
     and follow Review request and Land again for the new SHA.
   - Read `requiredChecks` and `requiredChecksComplete` on that same response. Report the
     check results and merge state to the orchestrator if a required check fails or the merge
     is still pending after 30 minutes. A truncated check list cannot establish all checks passed.
5. Continue at **Done** when the PR has merged.

## Done

Keep the Dispatch active and the claim held while you wait. Poll the numbered roadmap issue on
the same interval as Land until `state` is `CLOSED` and `closedByPullRequest` matches the
number and full repository of your merged PR.
Use the same 30-minute limit and ask the orchestrator if closure is unconfirmed.

1. Save your own progress scratch files outside the worktree before checking whether it is clean.
   Leave any unknown files in place. From the assigned worktree, verify its registered path and task branch with
   `git worktree list --porcelain`. Use the merged PR's `headRefOid` for these three checks:
   - `git rev-parse HEAD` equals the merged PR's head SHA.
   - `git status --porcelain --untracked-files=all --ignore-submodules=none` is empty.
   - `git ls-remote --heads origin refs/heads/<task branch>` shows that same SHA or is empty
     because GitHub already deleted the branch.

   Check that `git ls-remote <claim remote> refs/claims/<n>` shows the SHA from your brief.
   The claim remote is the issue's repository. On any mismatch, unexpected output or failed
   check, ask the orchestrator and leave cleanup pending.
2. Read the issue comments before posting. If this close already has a `Retro:` line, reuse it.
   Otherwise post one comment with the REST command from Roadmap reads:

   ```
   Review cost: <reviewer agent / model / effort>, <FIX rounds> rounds
   Retro: <which check would have caught your mistakes, or none>
   ```

   If the comment result is uncertain, re-read the issue comments before posting again.
3. Use the saved card ids to clear any remaining `Agent` or `Agent state` value with
   `gh project item-edit --project-id <project id> --id <item id> --field-id <field id> --clear`.
   Delete the remote task branch if present and release the claim using the recorded SHAs.
   Substitute the full ref names and remote URL or name in these commands:

   ```sh
   git push --force-with-lease="$branch_ref:$pr_head" origin ":$branch_ref"
   git push --force-with-lease="$claim_ref:$claim_sha" "$claim_remote" ":$claim_ref"
   ```

   On an uncertain deletion, confirm the ref is absent with the same `git ls-remote` query
   before continuing. Ask the orchestrator if it is still present or the result is unconfirmed.
4. Finish from the repository's main checkout, the first entry of `git worktree list --porcelain`.
   In one shell invocation from there, send one `worker_done --outcome succeeded` with the SHA,
   PR URL, green run URL and merge commit. Use the dispatched handle and IDs from the preamble.
   Gate cleanup on the successful report receipt. Recheck the assigned branch, HEAD and clean
   tree and remove the verified path with `git worktree remove`:

   ```sh
   git -C <main checkout> worktree remove <verified worktree path>
   ```

   Check `git worktree list --porcelain` again. Once the checkout is gone and no worktree has the
   branch checked out, remove its local ref with
   `git -C <main checkout> update-ref -d refs/heads/<task branch> <merged PR head SHA>`.
   If the Dispatch requires returning immediately after the report, or a recheck or removal fails,
   leave the worktree for the sweep's close phase. Stop after the receipt and any permitted cleanup.

## Limits

At a usage or context limit, on the Fable usage-credits prompt, or on a "belongs to another
account" prompt:
1. Run `/handoff`. It writes to an ignored scratch area, or to the session scratchpad when the
   worktree has none (`.work/` is not always ignored). When CI is red, first put the failing jobs,
   test names and first errors you can confirm from the failed job log tails in it. Use
   `roadmap "failed-job-log?repo=$repo&id=$run&attempt=$attempt"`.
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
