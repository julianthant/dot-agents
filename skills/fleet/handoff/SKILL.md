---
name: handoff
description: >-
  Use this skill when this session must stop and another agent will continue the work: the context
  is nearly full, you were told to hand off, or the task is pausing mid-way. It compacts the
  conversation into a scratch file and reports its path so the next agent can resume. Final
  reports, PR bodies and specs have their own workflows.
argument-hint: "What will the next session be used for?"
metadata:
  source: "https://github.com/mattpocock/skills"
  source_path: "skills/productivity/handoff"
  source_version: "4ae2317ddb22b046e26455e4f9c9b3aaaf62212d"
  license: "MIT"
---

Goal: leave a handoff a fresh agent can resume from, because this conversation will not be there.

For a leased Fleet session, use the main checkout’s `roadmap/tickets/<leader>/`. Record the member numbers, SHA, role, stage, evidence, blockers and next action. For an operator-selected project handoff, save `handoff-coder.md` and run `fleet done --project-handoff` from the ticket worktree. For a session transfer run `fleet handoff --file <path>`. On exit 75 keep renewing and retry at the next renewal. Stop on success and skip the generic dispatch steps below.

For other sessions, save a uniquely named Markdown file in an existing writable worktree scratch area that `git check-ignore -- <relative-path>` already ignores, or in the session scratchpad if none qualifies, so the file is not committed.

Record the goal, verified state, remaining work and the next action. Include issue and PR URLs when they exist, the branch and commit when the next session needs them, and a Suggested skills section, so the successor does not rediscover them.

Verify the file is readable and report its absolute path. A dispatched Orca worker finishes with `worker_done --report-path <path>`, and `--outcome failed` when the assignment is unfinished, so the dispatch completes. Otherwise give the path to the user.

Do not copy a spec, plan, ADR, issue, commit or diff; point at it, so the copy does not go stale. Redact API keys, passwords and personal data, so the next agent does not receive them. Arguments the user passed are what the next session focuses on.
