---
name: arena
description: "Use this skill when one attempt at a non-trivial artifact would lock in the wrong shape. Use it for 'arena this', a second opinion on a design, or an implementation with several valid shapes. Not for covering independent slices (use `swarm`) or attacking a finished diff (use `interrogate`)."
metadata:
  method: "run several candidates on the same brief in parallel, have an outside judge score them against a rubric, pick a base, graft the best parts of the others into it and verify the result."
  source: "https://github.com/cursor/plugins"
  source_path: "pstack/skills/arena"
  source_version: "aa9d1dfec8a1e0a24e6cd71fb4f85d8ce66e75cb"
  license: "MIT"
  exposed: "true"
---

# Arena

Track one task per phase (Frame, Fan out, Cross-judge, Pick, Graft, Verify) before launching anything.

## Phase A: Frame

Every candidate gets the same brief, so the brief is the contract.

1. State the artifact each candidate produces.
2. Derive the rubric: 3 to 6 concrete, gradeable criteria for success on this task. It is the picker's tool in Phase D. Candidates see only the task.
3. Pick the runners: one candidate per distinct model family the host offers, and at least two candidates. Add more for several design directions. Repeat one model when the work is bound by generation, not judgment. Say which runners ran.
4. Give each candidate its own output location: a git worktree where possible, otherwise its own scratch directory.

## Phase B: Fan out

Start all candidates together, each with the task, the path to the shared grounding, its own output path, and an instruction to produce the artifact plus a short rationale naming the alternatives it considered and rejected.

If a candidate produces nothing, proceed with the rest and note the dropout.

## Phase C: Cross-judge

After every candidate finishes, start one read-only judge from a different vendor than the model running this skill. When no other vendor is reachable, skip the judge and say the outside check did not run. The judge scores each candidate, by path label, on each rubric criterion and recommends a base. It runs while you read in Phase D.

## Phase D: Pick a base

Read every candidate end to end before picking. Score each against the rubric criterion by criterion, not on overall feel, and compare with the judge. Agreement confirms the pick. Disagreement means one of you is biased or the rubric was ambiguous, so read both rationales before deciding.

Pick the base a future maintainer can extend most easily without breaking invariants. When two feel tied, prefer the cleaner boundary or the smaller interface.

## Phase E: Graft

Walk each losing candidate once more for what is worth porting into the base, usually one or two things each. Fold each graft in by hand so the result stays coherent under one mental model.

If the candidates converge on one shape, note the agreement and ship it. If they diverge wildly, the brief was under-specified: reframe and rerun instead of averaging.

## Phase F: Verify

Verify the synthesized artifact like any other output. If verification finds a problem the arena missed, either the brief was wrong (reframe and rerun) or a candidate caught it and you missed the graft (return to Phase E).

## Output

One synthesized artifact and a short synthesis note: the base and why, the judge's verdict or that the judge was skipped, each graft with its source candidate, what was rejected and why, convergence or dropouts, and the verification result.
