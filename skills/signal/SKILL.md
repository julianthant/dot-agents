---
name: signal
description: >-
  Use this skill when the sweep started you for a red staging push full run: given a run id and
  its repository, group the run's failures by root cause, comment the run on the open Bug that
  already covers each group or file one new Bug per uncovered group, and report the Bugs you
  touched. Not for fixing the failures (the Bugs' coders do that), red task CI on one branch
  (fix-ci) or an unknown bug outside CI (diagnose).
---

# signal

Input: a run id, its attempt and its repository, such as run `46625022677` attempt `1` in
`julianthant/hr-relay`. GitHub keeps the run id across reruns, so read only that attempt: a
manual rerun has a separate attempt and log. You change no repository files and make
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

Read a fresh tracking sample from `GET /api/issues?repo=<owner/repo>` on `FLEET_API_URL`
with the configured credentials. Use open issues with `type.name` equal to `Bug`. For a
new hr-relay Bug, take the milestone from the newest open Bug by `created_at`. Use
`Staging cut` if that Bug has no open milestone or there are no open Bugs.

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

Use this template for a new signal Bug.

```
Outcome: the staging push full run is green on <tests>.

Now (full run <run> attempt <attempt> at <short sha>, <date>):
- <shared source>:<line>: `<first error line>` in <test files> (<jobs>); the class it covers.
Job logs: `gh run view <run> --attempt 1 --job <id> -R <repo> --log-failed`.

Acceptance:
- [ ] <tests> pass in the staging push full run.

Stop when: the PR is merged.
Blocked by: <#n of the confirmed causing issue if open, or none>
Branch: `task/tests/<short-cause>`. PR into development.
Owned paths: <exact repo-relative source path>, <exact repo-relative test path>
Checks: <the commands that run those tests>
Milestone: <selected open milestone title>
Skills: worker, <other skills needed for the fix>
Kind: backend
Coder: <route>
Reviewer: <route>
Tier: backend, <easy or hard>
```

List all owned files on the one `Owned paths:` line, separated by commas. Use a glob only
when the fix owns the whole directory. List any additional fix skills after `worker`. Choose
`easy` or `hard` and fill in both routes from the operator's instructions for that size.
Title the Bug `tests / <short-cause>: <what is red>`.
If a known PR introduced the failure, name its ticket under `Now` even if it has closed.

### Publish and verify the Bug

```sh
gh issue create -R <repo> --title "<title>" --body-file <body-file> --milestone "<milestone title>"
gh api -X PATCH repos/<repo>/issues/<n> -f type=Bug
fleet ticket --project <repo> --body-file <ticket-file> --issue <n>
```

Use the same milestone title in the body and in `--milestone`. For `<ticket-file>`, put
`# <title>` above the same body as in `<body-file>`. Use the created issue number with
`--issue` so Fleet adds the existing Bug to the Project in Todo and sets any declared blocker.
If a step fails after creation, repair the existing issue by number.

Before `worker_done`, read the issue back from `GET /api/issues?repo=<owner/repo>&number=<n>`.
Confirm the saved `Blocked by:`, `Branch:`, `Owned paths:`, `Coder:`, `Reviewer:` and
`Tier:` lines match the filled template. Confirm the saved milestone, Bug type, Project
card and any blocker link. Correct discrepancies and read the issue back again.

## 4. Finish

Send one `worker_done` listing every Bug you commented on and every Bug you filed, each with
its group key, for example `#1350 filed: src/queue.ts ERR_MODULE_NOT_FOUND (3 tests)`.
