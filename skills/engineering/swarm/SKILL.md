---
name: swarm
description: "Use this skill when independent slices need the same check or task at once, or several workers should race one brief. Use it for 'swarm this', checking every package against one script, or parallel verification of a commit. Not for merging several attempts into one best artifact (use `arena`) or for work in separate Orca workers and worktrees (use `orchestration`)."
metadata:
  method: "fan out helpers inside this session, wait for all of them, and return one PASS, ISSUES or BLOCKED report instead of raw dumps."
  source: "https://github.com/cursor/plugins"
  source_path: "pstack/skills/swarm"
  source_version: "aa9d1dfec8a1e0a24e6cd71fb4f85d8ce66e75cb"
  license: "MIT"
  exposed: "true"
---

# Swarm

Track one task per phase before launching anything. Use it only where the host's instructions allow helpers.

## Phase A: Frame

1. State the done predicate and the artifact or report the swarm must return.
2. Choose the shape: partition into slices, race several workers on one brief, or both. For a race, declare the selection rule before starting: `first pass`, `rank all` or `best-of`.
3. Give each worker its own writable output when it writes. When workers verify or measure commits, each brief names the exact SHAs. A measurement brief also names the method: the sample count, what one sample is, and the order. The worker records both in its result.

## Phase B: Fan out

Start all workers together. Every brief stands alone: the goal, the scope, the exact slice or race arm, how to verify, and what to report. A report is `PASS`, `ISSUES` or `BLOCKED` with evidence. A worker that can prove a defect reports `ISSUES` and lists every issue it can prove, not only the first.

If a worker drops out, proceed with the rest and note it.

## Phase C: Aggregate

Read the final results. Drop a result that does not record the SHAs and method its brief named, and rerun that worker once. After a second miss, record a gap. A gap is not a pass. For coverage, every required slice needs a result. For a race, apply the rule declared up front.

## Phase D: Report

One consolidated report: a result table, each issue in one line, gaps and dropouts, and the race rule when one was used. No raw worker output.
