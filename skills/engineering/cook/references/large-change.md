# Large change

**When no narrower playbook fits, design one.** The deliverable before any code is the workflow: phases that scale rigour to the task and leave a trail a person can audit after stepping away.

## Frame

Ground first. Do not start until you can state:

- Done, as a predicate that can pass or fail.
- Scope, in numbers: rough units and effort, and the blockers grounding surfaced.
- The rigour level. One-way doors and wide blast radius get more. Reversible low-stakes steps get less. Rigour is gates and artifacts, not effort.

Present the framing and trade-offs once before a multi-hour run.

## Design the workflow

- Decompose into units that can each land alone. Order the riskiest unknown first. Scaffold and verification come before features.
- Build the verification harness before the work, with the baseline captured from the pre-change state, so each check reads "old value against new value".
- For a one-way-door design decision, `architect`. Skip it for mechanical work whose shape is already concrete.
- Decide what fans out. Parallelize only across seams, each worker in its own worktree or branch.
- Write the phase list down. That list is what the operator reviews.

## Run

Each unit is an experiment: state the hypothesis, make the smallest change, measure against the predicate on the real artifact, keep it if it advanced, revert it if it did not. Verify each unit before the next.

- Verify by inspecting the artifact, never a self-report. When something passes too easily, suspect the observation method first.
- Pair delegated work with an independent check. If a worker games the gate, reset and tighten the brief. If the gate is wrong, fix the gate in its own change.
- Log one row per unit with `decision-log`.

## Hand back

Check the whole against the predicate on the real product, not only the harness. Encode any recurring correction as a gate, lint, check or script.

**Reply:** the playbook you designed, the rigour level and why, the decision-log path, what is verified against the predicate, what is still open.
