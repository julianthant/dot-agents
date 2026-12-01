---
name: signal
description: >-
  Use this skill when the tick started you for a red development full run: given a run id and
  its repository, group the run's failures by root cause, comment the run on the open Bug that
  already covers each group or file one new Bug per uncovered group, and report the Bugs you
  touched. Not for fixing the failures (the Bugs' coders do that), red task CI on one branch
  (fix-ci) or an unknown bug outside CI (diagnose).
---

# signal

Input: a run id and its repository, such as `46625022677` in `julianthant/hr-relay`. You change
no repository files and make no branches, commits or PRs; you only read logs and write issues.

## 1. Read the failures

```sh
gh run view <run> -R <repo> --json conclusion,headSha,createdAt,url,jobs
gh run view <run> -R <repo> --log-failed
```

For a large log, read one failed job at a time with `--log-failed --job <id>`, taking the ids
of the failed jobs from `.jobs[] | select(.conclusion == "failure") | .databaseId` in the JSON above. For each failing
test record: the job (platform), the test file and name, the first error line, and the source
file and line that error points at (the top stack frame inside the repository, not in
`node_modules` or the test runner).

## 2. Group by root cause

The grouping key is **the first error line plus the source file it points at**, not the test name.
Normalise the error line before comparing: drop ids, timestamps, temp paths, durations and
counts. Tests that fail with the same normalised error in the same source file are one group,
however many test files and platforms they span. An error with no source frame (a timeout, a
missing module) is keyed by its normalised text and the test file that raised it.

## 3. Match each group or file it

List the open Bugs once:

```sh
gh issue list -R <repo> --search "type:Bug" --state open --limit 200 --json number,title,body
```

A group **matches** an open Bug when that Bug's title or body names the group's source file
(or, for a keyless group, its test file) and describes the same error. Then:

- **Match**: comment on that Bug with the run link, the head SHA, the failing tests and their
  jobs: `gh issue comment <n> -R <repo> --body-file <file>`. File nothing new.
- **No match**: file one Bug for the group. Never file two Bugs for one group, and never fold two
  groups into one Bug.

A new Bug follows the ticket format of the `tickets` skill:

```
Outcome: the development full run is green on <tests>.

Now (full run <run> at <short sha>, <date>):
- <source file>:<line>: `<first error line>` in <test files> (<jobs>).
Job logs: `gh run view <run> -R <repo> --log-failed --job <id>`.

Acceptance:
- [ ] <tests> pass in the development full run.

Stop when: the PR is merged.
Owned paths: <the source file and the failing test files>
Checks: <the commands that run those tests>
Coder: <route>
Reviewer: <route>
Tier: backend
```

Take the routes from the operator's instructions for a backend fix of that size. Title it
`tests / <short-cause>: <what is red>`. Create it, then set its type:

```sh
gh issue create -R <repo> --title "<title>" --body-file <file>
gh api -X PATCH repos/<repo>/issues/<n> -f type=Bug
```

Add it to the Project as the `tickets` skill publishes a ticket. When the ticket whose change
caused the group is known (its PR landed between the last green full run and this run and touched
the source file), add the edge with the `tickets` skill's `dependencies/blocked_by` call and name
that ticket under `Now`. Leave the edge out when the cause is a guess.

## 4. Finish

Send one `worker_done` listing every Bug you commented on and every Bug you filed, each with
its group key, for example `#1350 filed: src/queue.ts ERR_MODULE_NOT_FOUND (3 tests)`.
