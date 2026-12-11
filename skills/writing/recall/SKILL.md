---
name: recall
description: "Rebuild recent working context from this workspace's conversation history, live git and forge state, and the shared record, then hand back a current-state brief with a next move. Use for /recall, 'catch me up on X' or 'where did I leave off', before starting or resuming work."
disable-model-invocation: true
metadata:
  source: "https://github.com/cursor/plugins"
  source_path: "pstack/skills/recall"
  source_version: "aa9d1dfec8a1e0a24e6cd71fb4f85d8ce66e75cb"
  license: "MIT"
---

# Recall

**Before you start or resume work, rebuild the operator's recent working context and hand back a tight brief of where things stand and what to do next.**

Read only what the in-scope threads need, then stop.

Context lives in two records. Your own conversation history holds what was done and decided. The shared record holds everything that happened around the same code under other names: what users keep reporting, fixes that shipped and were reverted, errors still firing. That record lives in source control, the issue tracker, handoff and progress files, long-form docs and error tracking. A feature with a long bug tail keeps most of its story there.

Each agent keeps transcripts in its own place; the `skills` skill's learn procedure lists them. Read only the active workspace's transcripts unless asked.

1. **Classify, then route.** One specific prior session to resume is the pickup playbook in `cook`. Turning habits into a durable skill is the `skills` skill. A report on the project is `status-report`. If the operator already gave a full state capsule (paths, branch, the change), use it and skip the mining.
2. **Lock the scope before searching.** Pin the window ("recent" defaults to the last 7 days), the topic if named, and the workspace. State the scope back. Never turn "all" into "recent".
3. **Mine the conversation history.** Order candidates by real modification time. Search for the topic first, then read only the matching conversations and only their relevant parts. Skip the current conversation and obvious noise such as helper and test sessions. For each conversation collect: topic, the operator's goal, decisions, open threads, struggles and corrections, and artifacts (PRs, tickets, branches), each citing the conversation id. With many conversations and where the host allows helpers, give slices to read-only helpers and keep only their findings.
4. **Sweep the shared record** whenever the topic names a feature, file, subsystem, area or bug. For each source ask: what is the current state, what was tried and did not hold, what are users still reporting. A source with nothing is a finding. Say which sources were unavailable. Skip this step only for pure activity recall with no named target.
5. **Verify against live state.** Check the PRs, branches and tickets the mining and the sweep surfaced with `git` and the forge's command line.
6. **Write the brief** to the contract below, grouped by thread, on the named topic.

## Output contract

- **Capsule.** At most 5 bullets: what this work is and where it stands.
- **Threads.** One line each, with exactly one status tag: `[merged #N]`, `[open PR #N]`, `[in flight <branch>]`, `[verified, uncommitted]`, `[reverted #N]` or `[planned, not started]`.
- **Problems.** At most 5, the recurring ones. Include what users keep reporting and any fix that shipped and was reverted, so the next attempt starts where the last one failed.
- **Next move.** The single most useful next action, concrete.

An adjacent feature or ticket stays out unless it blocks this one. When the brief outgrows a screen, cut detail before you cut threads. Cite conversation findings by id and shared-record findings by source. Remove private context before any public output.

**Reply:** the brief, to the contract above.
