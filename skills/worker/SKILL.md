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

- Start a worker or a reviewer, switch the selected Orca account or bind yourself to a Run. Only
  the sweep and the orchestrator do that.
- Edit another worktree, the main checkout or the live `~/.agents` checkout.
- Force-push, push `main`, `staging` or `development`, or merge a PR by hand.

## Start

1. Read the issue from the roadmap's `GET /issues?number=<n>` and check that `stale` is false; for
   a repository the roadmap doesn't serve, use `gh issue view <n> --repo <owner/repo>`. Note its
   `Owned paths`, `Branch`, `Checks`, `Gate`, `Skills` and `Reviewer` lines.
2. Read the repository's AGENTS.md, the nearest module instructions and the skills the issue names.
3. If `.work/progress-<n>.md` exists, a session before you stopped: continue from its next step,
   SHA and FIX round instead of starting over. Read the newest handoff in `.work/` too.
4. Set the card to **Coding** (see Card).

## Progress

Rewrite `.work/progress-<n>.md` after every step, before the next one starts: what is done, what
is next, the current SHA and the FIX round. Write it before your first edit, so a session that
dies early still leaves a trail. `.work/` is scratch: never stage it.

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

- Stay inside the issue's owned paths. When the change needs a file outside them, keep that change
  minimal and comment on the issue saying which file and why.
- Write the failing test first for new behaviour, and a regression test for a bug. Keep existing
  assertions, coverage floors and timeouts.
- Commit by logical step and stage exact paths.
- When the repository says tests run only in GitHub Actions, run none locally. Otherwise run only
  the test files the issue names or your change touches, one at a time.

## Push and CI

1. Merge `origin/<base>` (never rebase) once, right before the push you will report. Don't merge
   it again in a FIX round unless the PR shows a conflict: every merge commit needs a new review.
2. Push the task branch.
3. Wait for the exact head: `~/.agents/skills/dev-auto/scripts/ci-wait "$(git rev-parse HEAD)"`.
   On WSL set `ROADMAP_URL` to the Mac roadmap's tailnet URL.
4. Fix failures you caused and repeat. When a failure is also red on the base branch, comment that
   proof on the issue instead of changing unrelated tests.

## Self-review

Before asking for review, review your own diff once with the `review` skill against the issue.
Run it in the cheapest subagent your agent has (Claude: `scout`); with no subagents, run it
inline. Fix what it finds, then push and wait for green again.

## Review request

On a green SHA, set the card to **Reviewing** and comment on the issue:

```
Review request: <full sha>
```

Then end your turn and wait. The sweep starts a reviewer on a different model, and its verdict
arrives as mail to you. Read it with `orca orchestration check` when Orca says you have messages.

## FIX rounds

The verdict's first line is `REVIEW VERDICT: PUSH <sha>` or `REVIEW VERDICT: FIX <sha>`.

On FIX:
1. Count the round: the number of issue comments starting `REVIEW VERDICT: FIX` since the last
   comment starting `Ruling:` (all of them when there is no ruling). Write it to the progress file.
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
2. Set the card to **Merging**. Open the PR with the `pr` skill: the issue's title, a body ending
   `Closes #<n>`. Turn on auto-merge with `gh pr merge <pr> --auto --squash` (or the repository's
   merge method). Never merge by hand.
3. Comment the cost and a retro on the issue, once:

   ```
   Review cost: <reviewer agent / model / effort>, <FIX rounds> rounds
   Retro: <one line: what cost a round or would have been caught earlier>
   ```
4. Send `worker_done --outcome succeeded` with the SHA, PR URL and green run URL, and stop.

## Limits

At a usage or context limit, on the Fable usage-credits prompt, or on a "belongs to another
account" prompt:
1. Run `/handoff` into the worktree's `.work/`. When CI is red, first put the failing job, test
   name and first error from `gh run view <id> --log-failed` in it.
2. Set the card to **Handed off**.
3. Send `worker_done --outcome failed` with the handoff path, and stop.

## Mail

`worker_done` is `orca orchestration send --type worker_done --subject <status> --body <text>
--task-id <id> --dispatch-id <id> --outcome <succeeded|failed>`, with the ids from your task
preamble. Send it once.

## Questions

Ask the orchestrator with `orca orchestration ask` (no `--to`) only for a choice the issue leaves
open, always with your recommendation, then end your turn; Orca wakes you with the answer. Decide
routine choices yourself.
