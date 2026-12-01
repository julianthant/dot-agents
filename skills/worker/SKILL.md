---
name: worker
description: >-
  Use this skill when you are the coder on a ticket whose body carries `Drive: worker`: it drives
  that one ticket from start to auto-merge yourself, through the progress file, the Project card,
  green task CI, a review request, FIX rounds, the merge gate and the PR. Not for reviewing a
  ticket (reviewer), coordinating the fleet (dev-auto) or a ticket without the `Drive: worker`
  line (roles/coder.md).
---

# worker

You own one ticket in one worktree, from first read to an auto-merging PR. The orchestrator is
the Run: mail it with no `--to`, only for a question, a park or a stop. Nobody relays for you.

## Never

- Start any worker but your own reviewer (see Review request), switch the selected Orca account
  or bind yourself to a Run.
- Edit another worktree, the main checkout or the live `~/.agents` checkout.
- Force-push, push `main`, `staging` or `development`, or merge a PR by hand.

## Start

1. Read the issue from the roadmap's `GET /issues?number=<n>` and check that `stale` is false; for
   a repository the roadmap doesn't serve, use `gh issue view <n> --repo <owner/repo>`. Note its
   `Owned paths`, `Branch`, `Checks`, `Gate`, `Skills` and `Reviewer` lines.
2. Read the repository's AGENTS.md, the nearest module instructions and the skills the issue names.
3. If `.work/progress-<n>.md` exists, a session before you stopped: continue from its next step,
   SHA, FIX round and phase instead of starting over, and read the handoff whose absolute path it
   records. Read the card's `Agent state`; if it differs from the recorded phase, set it to that
   phase.
4. On a fresh start only (no progress file), set the card to **Coding** (see Card).

## Progress

Rewrite `.work/progress-<n>.md` after every step, before the next one starts: what is done, what
is next, the current SHA, the FIX round, the phase (the card's state) and the PR number. Write
it before your first edit, so a session that dies early still leaves a trail. `.work/` is scratch
that some repositories don't ignore: stage exact paths and never stage it.

## Card

The ticket's Project item has an `Agent state` single-select field. Move it Coding → Reviewing →
Fixing → Merging as you go, plus **Needs you** and **Handed off** when you stop:

```sh
gh project field-list <project> --owner <owner> --format json   # Agent state field id and option ids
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
2. Push the task branch. Task CI runs on the pull request, so reuse the branch's open PR
   (`gh pr list --head <branch> --state open`) or open a draft one:
   `gh pr create --draft --base <base> --head <branch> --title "<issue title>" --body "Closes #<n>"`.
   Record its number in the progress file. It stays a draft until Land.
3. Wait for the exact head: `~/.agents/skills/dev-auto/scripts/ci-wait "$(git rev-parse HEAD)"`.
   On WSL set `ROADMAP_URL` to the Mac roadmap's tailnet URL.
4. Fix failures you caused and repeat. When a failure is also red on the base branch, comment that
   proof on the issue instead of changing unrelated tests.

## Self-review

Before asking for review, review your own diff once with the `review` skill against the issue.
Run it in the cheapest subagent your agent has (Claude: `scout`); with no subagents, run it
inline. Fix what it finds, then push and wait for green again.

## Review request

On a green SHA, set the card to **Reviewing** and comment `Review request: <full sha>` on the
issue. The comment carries only that line: never post a terminal handle or other runtime id on
the issue.

Then start the reviewer as your own helper, from your terminal and your live Dispatch, on the
issue's `Reviewer:` route (`<agent> / <model> / <effort>`), on whatever account the orchestrator
selected for you. `seat.py start` replaces this in #59.

```sh
orca orchestration worker-start --from <your --from handle> --worktree current \
  --agent <agent> --model <model> --effort <effort> --task-title "review <repo>#<n> <short sha>" \
  --spec "Load the reviewer skill. Review <owner/repo>#<n> at SHA <full sha> against base <base>."
```

If the receipt is ambiguous (a timeout, or no dispatch id), run the recovery command it prints or
resend the same command with `--retry-request <id>` from it before any second start.

You are now the reviewer's coordinator; don't send `worker_done`, which would close the Dispatch
the reviewer reports to. The reviewer posts its verdict as an issue comment, then sends it to you
as its `worker_done`. Wait for that mail for up to 30 minutes, in three bounded waits:

```sh
orca orchestration check --terminal <your handle> --types worker_done --wait --timeout-ms 600000
```

If no verdict mail arrives, read the verdict from the issue comments instead (FIX rounds). If the
start fails or the reviewer finishes `failed` with no verdict on the issue, start it once more,
then ask the orchestrator. A resumed session also reads the verdict from the issue comments.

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
2. If this is the third FIX, set the card to **Needs you**, run `orca orchestration ask` with the
   three rounds' findings and your recommendation, and stop. The orchestrator answers with a
   `Ruling:` comment and mail.
3. Otherwise set the card to **Fixing**. Fix every blocking finding and answer each non-blocking
   one on the issue (fixed, or why not). Push, wait for green and comment a new
   `Review request: <sha>`, setting the card back to **Reviewing**.

## Land

On `REVIEW VERDICT: PUSH <sha>` for your current head:
1. If the issue's `Gate:` line is anything but `none`, run `orca orchestration ask` naming the gate
   (copy proof, live dry run or operator preview) and what you'd show for it, and wait for the
   reply. Do what it says before going on.
2. Set the card to **Merging**. Check that the remote PR head is the reviewed SHA:
   `gh pr view <pr> --json headRefOid --jq .headRefOid`. If it isn't, stop and ask the orchestrator.
3. Write the draft PR's body with the `pr` skill: the issue's title, a body ending `Closes #<n>`.
   Mark it ready with `gh pr ready <pr>` and turn on auto-merge pinned to that SHA:
   `gh pr merge <pr> --auto --squash --match-head-commit <reviewed sha>` (or the repository's merge
   method). Never merge by hand.
4. Wait for the merge. CI at the reviewed SHA is already green from `ci-wait`; poll the PR state
   separately, once a minute,
   `gh pr view <pr> --json state,headRefOid,mergeStateStatus,autoMergeRequest,mergeCommit`, until
   `state` is `MERGED`. Then confirm `headRefOid` equals the reviewed SHA and record
   `mergeCommit.oid` in the progress file; if the head differs, ask the orchestrator.
   - On a conflict (`mergeStateStatus` `DIRTY`), first turn auto-merge off with
     `gh pr merge <pr> --disable-auto`, then merge the base, push, wait for green and post a new
     `Review request: <sha>` (Review request). Auto-merge goes back on only after a PUSH verdict
     for that new SHA, through this section again.
   - On anything else unexpected, ask the orchestrator.
5. Comment the cost and a retro on the issue, once:

   ```
   Review cost: <reviewer agent / model / effort>, <FIX rounds> rounds
   Retro: <one line: what cost a round or would have been caught earlier>
   ```
6. Only once `state` is `MERGED`, send `worker_done --outcome succeeded` with the SHA, PR URL,
   green run URL and merge commit, and stop.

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

Ask the orchestrator with `orca orchestration ask` (no `--to`) only for a choice the issue leaves
open, always with your recommendation, then end your turn; Orca wakes you with the answer. Decide
routine choices yourself.
