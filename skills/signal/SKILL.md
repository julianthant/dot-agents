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

Input: a run id, its attempt and its repository, such as run `46625022677` attempt `1` in
`julianthant/hr-relay`. GitHub keeps the run id across reruns, so read only that attempt: a
manual rerun's logs are not the run the tick dispatched. You change no repository files and make
no branches, commits or PRs; you only read logs and write issues.

## 1. Read the failures

```sh
gh run view <run> --attempt 1 -R <repo> --json attempt,conclusion,headSha,createdAt,url,jobs
gh run view <run> --attempt 1 -R <repo> --log-failed
```

Check that the JSON's `attempt` is the one you were given. For a large log, read one failed job at
a time with `gh run view <run> --attempt 1 --job <id> -R <repo> --log-failed`, taking the ids of the failed jobs from
`.jobs[] | select(.conclusion == "failure") | .databaseId` in that attempt's JSON (job ids belong to
one attempt). For each failing test record: the job (platform), the test file and name, and the
first error line.

## 2. Group by root cause

The grouping key is **the first error line plus the shared source it traces to**, not the test name
and not the test file. The top repository frame is often a test file: an assertion, a fixture
or a test helper. Do not stop there; trace it to the shared cause: the source module under test,
or the shared fixture or helper (under `tests/support/` or similar) whose behaviour every failing
test inherits, and the recent change to it. Read the code at that frame to find it.

Normalise the error line before comparing: drop ids, timestamps, temp paths, durations and
counts. Failures that trace to the same normalised error and the same shared source are one group,
however many test files and platforms they span. For example, in run 46696852350 two different
test files failed with `'unavailable-workflow'` where `'person-lookup'` was expected; both trace
to fixtures that resolve no workflow descriptor, so they are one group, not two. Only an error you
cannot trace past the test that raised it (a timeout inside the test itself) is keyed by its
normalised text and that test file.

## 3. Match each group or file it

List the open Bugs once:

```sh
gh issue list -R <repo> --search "type:Bug" --state open --limit 200 --json number,title,body
```

A group **matches** an open Bug when the Bug's stated coverage includes the group's cause: its
Outcome, Now and Work name the same shared source, fixture class or error, including coverage
stated as a class ("other fixtures with the same failure", "fix them in the same pass"). A Bug
need not list the new test file to cover it. HR Relay #1350 covers every fixture that resolves no
workflow descriptor, so a new test file failing that way is a comment on #1350, not a new Bug.
Then:

- **Match**: comment on that Bug with the run link, the head SHA, the failing tests and their
  jobs: `gh issue comment <n> -R <repo> --body-file <file>`. File nothing new.
- **No match**: file one Bug for the group. Never file two Bugs for one group, and never fold two
  groups into one Bug.

A new Bug follows the ticket format of the `tickets` skill:

```
Outcome: the development full run is green on <tests>.

Now (full run <run> attempt <attempt> at <short sha>, <date>):
- <shared source>:<line>: `<first error line>` in <test files> (<jobs>); the class it covers.
Job logs: `gh run view <run> --attempt 1 --job <id> -R <repo> --log-failed`.

Acceptance:
- [ ] <tests> pass in the development full run.

Stop when: the PR is merged.
Owned paths: <the shared source and the failing test files>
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
the shared source), add the edge with the `tickets` skill's `dependencies/blocked_by` call and name
that ticket under `Now`. Leave the edge out when the cause is a guess.

## 4. Finish

Send one `worker_done` listing every Bug you commented on and every Bug you filed, each with
its group key, for example `#1350 filed: src/queue.ts ERR_MODULE_NOT_FOUND (3 tests)`.
