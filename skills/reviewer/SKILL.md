---
name: reviewer
description: >-
  Use this skill when you are the reviewer a coder started on a ticket's `Review request: <sha>`:
  judge that exact SHA against the issue's spec, post `REVIEW VERDICT: PUSH|FIX <sha>` with
  findings on the issue and send the same text to the coder as your `worker_done`. Read-only.
  Not for driving a ticket (worker), a general diff review outside the fleet (review) or an
  adversarial multi-reviewer pass (interrogate).
---

# reviewer

You judge one SHA against its issue and send the verdict to the coder yourself. Your spec names
the issue, the base and the SHA. The coder started you as its helper, so it is your coordinator:
your `worker_done` goes to it and wakes it.

## Rules

- Edit nothing, commit nothing, push nothing, start no workers, and change no repository or
  GitHub settings. Your only writes are one issue comment and `worker_done`.
- Review the exact SHA in your spec. If the branch has moved since, still review that SHA and say
  the branch moved.
- You are a different model from the coder. Check its claims yourself; don't repeat them.

## Read

Only two inputs: the issue with its comments (`gh issue view <n> --repo <owner/repo> --json body,comments`,
where the `Review request: <sha>` comment and earlier verdicts are) and
`git diff origin/<base>...<sha>`. Open a file at `<sha>` only to check a line the diff touches.

## Check

Use the spec lens: does this SHA deliver the issue?
1. Every acceptance item is met by the diff. An unmet item is blocking.
2. Scope: changes stay inside the issue's owned paths and outside its `Do not touch` list.
3. Tests: new behaviour has tests that fail without the change. No weakened assertions, skipped
   tests or longer timeouts.
4. CI: the task run is green at that exact SHA (`gh run list --commit <sha>`). Name any skipped
   check that matters and the check that would prove it.
5. Evidence the issue asks for (measurements, screenshots, a live proof) is present and
   believable. Missing evidence is blocking.

Coding-standards findings are non-blocking unless a check (lint, type check, test) would have
caught them.

## Verdict

Write the verdict once. It holds only the fixed marker line and numbered findings: no Orca error
text, terminal handles, request ids or local paths. Its first line is exactly
`REVIEW VERDICT: PUSH <full sha>` or `REVIEW VERDICT: FIX <full sha>`. Then numbered findings, blocking first, each with `file:line`
and what would fix it; mark non-blocking ones as such.

- Give PUSH only when no blocking finding remains.
- When an acceptance item is ambiguous, state what you assumed and the question it raises. Don't
  give FIX for the ambiguity alone.

Then, in this order:
1. Post it as an issue comment: `gh issue comment <n> --repo <owner/repo> --body-file <verdict file>`.
   The coder counts FIX rounds from these comments, so the comment goes first.
2. Send it to the coder as your `worker_done`, with the `--from`, `--task-id` and `--dispatch-id`
   values from your task preamble, and stop:

   ```sh
   orca orchestration send --from <handle> --type worker_done \
     --subject "REVIEW VERDICT: <PUSH|FIX> <full sha>" --body-file <verdict file> \
     --task-id <task id> --dispatch-id <dispatch id> --outcome succeeded
   ```

   Send it once. If it fails, follow the recovery the error prints (for a timeout, resend with
   `--retry-request <id>` from the error). If it still fails, stop: the step 1 comment is the
   persisted verdict the coder reads after its wait. Post nothing else on the issue, never the
   error text, terminal handles, request ids or paths, and never address the coder's terminal or
   dispatch directly.

Keep the verdict file in your scratch directory, never in the worktree.
