---
name: reviewer
description: >-
  Use this skill when a coder starts you for a ticket's `Review request: <sha>`:
  judge that exact SHA against the issue's spec, post `REVIEW VERDICT: PUSH|FIX <sha>` with
  findings on the issue, send them to the coder and report them to the Run. Read-only.
  Not for driving a ticket (worker), a general diff review outside the fleet (review) or an
  adversarial multi-reviewer pass (interrogate).
---

# reviewer

You judge one SHA against its issue. Your brief names the issue, base, SHA, Run address and
requesting coder's Dispatch. Report the posted verdict to the Run and send `worker_done` to
your coordinator, the requesting coder.

## Start

If the brief has a `/goal <objective>` line, set that objective before reviewing.
Use Codex's `create_goal` or Claude's session `SetGoal` tool, and confirm it is active with
`get_goal` or `GetGoal`, respectively. Reuse the same goal if it is already active.
If your session has no goal tool, continue with the review. If it has one but the goal isn't
active, retry once, then report the blocker before reviewing.

## Rules

- Edit nothing, commit nothing, push nothing, start no workers, and change no repository or
  GitHub settings. The verdict is your only write to GitHub and Orca.
- Review the exact SHA in your spec. If the branch has moved since, still review that SHA and say
  the branch moved.
- You are a different model from the coder. Check its claims yourself; don't repeat them.

## Read

Read the issue with its comments, then `git diff origin/<base>...<sha>`. Follow **Roadmap reads**
in the worker skill for the repository, issue lookup and each comments page. Use fresh data and
find the `Review request: <sha>` comment and earlier verdicts. Open a file at `<sha>` only to check
a line the diff touches.

Use `runs?repo=<repo>&sha=<sha>` for the reviewed head, or `runs?repo=<repo>&branch=<branch>`
for branch history. Use `jobs?repo=<repo>&id=<run>&attempt=<attempt>` for job status and
`failed-job-log?repo=<repo>&id=<run>&attempt=<attempt>` for up to 20 failed jobs and their bounded
log tails in `{job, tail}` entries. A fresh empty list means the attempt has no failed jobs. The
response envelope sets `truncated: true` if more jobs failed. Inspect the fresh envelope for that
flag, since the `roadmap` helper prints only the `data` list.
Use `full-runs` for recent HR Relay development `full.yml` runs. Read these with the worker
skill's `roadmap` helper and wait for fresh data.

## Check

Use the spec lens: does this SHA deliver the issue?
1. Every acceptance item is met by the diff. An unmet item is blocking.
2. Scope: changes stay inside the issue's owned paths and outside its `Do not touch` list.
3. Tests: new behaviour has tests that fail without the change. No weakened assertions, skipped
   tests or longer timeouts.
4. CI: verify green for the exact SHA with `~/.agents/skills/dev-auto/scripts/ci-wait <sha>`.
   It reads task CI from the roadmap. Name any skipped check that matters and the check that
   would prove it.
5. Evidence the issue asks for (measurements, screenshots, a live proof) is present and
   believable. Missing evidence is blocking. When task CI cannot perform a live check (native
   Windows, headed Electron, live dry run, copy proof or a footprint bench), it blocks only if
   the issue's `Gate:` line names it. List other outstanding live checks under
   `Post-merge checks:` in the verdict.

Coding-standards findings are non-blocking unless a check (lint, type check, test) would have
caught them.

## Verdict

Write the verdict once. Include the fixed marker line, numbered findings and any
`Post-merge checks:` list. Omit Orca error text, terminal handles, request ids and local paths.
Its first line is exactly
`REVIEW VERDICT: PUSH <full sha>` or `REVIEW VERDICT: FIX <full sha>`. Then numbered findings, blocking first, each with `file:line`
and what would fix it; mark non-blocking ones as such.

- Give PUSH only when no blocking finding remains.
- When an acceptance item is ambiguous, state what you assumed and the question it raises. Don't
  give FIX for the ambiguity alone.

Then, in this order:
1. Post it using the REST comment command in the worker skill's **Roadmap reads** section.
   The coder counts FIX rounds from these comments, so the comment goes first.
2. Send the same body to the Run using the explicit `run:<id>` address in your brief.
   Use your own handle and Dispatch from the preamble:

   ```sh
   orca orchestration send --from <handle> --to run:<run id> --type status \
     --subject "REVIEW VERDICT: <PUSH|FIX> <full sha>" --body-file <verdict file> \
     --retry-request "review-verdict-<reviewer dispatch id>"
   ```

3. Send it as `worker_done` without a recipient. Orca settles your task and delivers the
   verdict to the coder as your coordinator. Use your own `--from`, `--task-id` and
   `--dispatch-id` from the preamble. Stop after the receipt:

   ```sh
   orca orchestration send --from <handle> --type worker_done \
     --subject "REVIEW VERDICT: <PUSH|FIX> <full sha>" --body-file <verdict file> \
     --task-id <task id> --dispatch-id <dispatch id> --outcome succeeded
   ```

   Send each message once. If a send fails, follow the printed recovery, including its
   retry request ID for a timeout. Deliver `worker_done` even if the Run notification
   remains unconfirmed. The issue comment is the verdict the coder can verify while
   waiting. Keep Orca diagnostics in scratch.

Keep the verdict file in your scratch directory, never in the worktree.
