---
name: fix-ci
description: "Use this skill when CI or PR checks are failing and need to go green: find the failing jobs, read the logs down to the first real error, apply the smallest safe fix, push and repeat. Use it for 'CI is red', 'fix the build', a failing GitHub Actions job, or when babysit hits a failed check. Not for shepherding a whole PR through reviews and conflicts (use `babysit`) or a bug whose cause is unknown outside CI (use `diagnose`)."
disable-model-invocation: true
metadata:
  source: "https://github.com/kdoroszewicz/cursor-plugins-claude"
  source_path: "cursor-team-kit/skills/fix-ci"
  source_version: "37e5b44be6861c9228c718145cbfcda98cae8e8c"
  license: "MIT"
---

# Fix CI

## Trigger

Branch or PR CI is failing and needs a fast, iterative path to green checks.

## Workflow

1. Resolve the active PR and inspect `gh pr checks --json name,bucket,state,workflow,link`.
2. Inspect failed jobs and extract the first actionable error. Use GitHub Actions logs when available; otherwise use the check link to identify the failing command or service.
3. Apply the smallest safe fix.
4. Push, re-check the PR check set, and repeat until green.

## Guardrails

- Fix one actionable failure at a time.
- Prefer minimal, low-risk changes before broader refactors.
- Keep `gh pr checks` as the source of truth for overall PR CI state.

## Output

- Primary failing job and root error
- Fixes applied in iteration order
- Current CI status and next action
