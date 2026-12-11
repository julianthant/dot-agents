---
name: cook
description: >-
  Use this skill when the user types /cook to take a bug, feature, refactor, performance problem,
  investigation, prototype or long unattended change from start to a verified, mergeable result: it
  matches the task to a playbook and loads the skills each step needs. Not for planning only
  (dev-plan), interface work (ui) or finishing a change that is already written (ship-pr).
disable-model-invocation: true
metadata:
  source: "https://github.com/cursor/plugins"
  source_path: "pstack/skills/poteto-mode"
  source_version: "aa9d1dfec8a1e0a24e6cd71fb4f85d8ce66e75cb"
  license: "MIT"
---

# cook

Restate the goal and the smallest change that meets it, then proceed. Read the `principles` index. Match the task to one playbook, read it, and track its steps as your task list.

| Task | Playbook |
| --- | --- |
| Something is broken and the cause is unknown or unproven | [bug fix](references/bug-fix.md) |
| New behaviour | [feature](references/feature.md) |
| Structure changes, behaviour does not | [refactor](references/refactor.md) |
| Something is slow, once | [perf](references/perf.md) |
| One metric pushed toward a target over many attempts | the `hillclimb` skill |
| A question about the code, no change | [investigation](references/investigation.md) |
| A choice a throwaway build can settle | [prototype](references/prototype.md) |
| Large, cross-cutting, or no playbook fits | [large change](references/large-change.md) |
| The operator is stepping away | [unattended](references/unattended.md) |
| Continuing another session's work | [pickup](references/pickup.md) |

Stopping mid-task is the `handoff` skill. A new subject in the same conversation is a new match.

## Every playbook

- A fork you can settle by running something: prototype it per [prototype](references/prototype.md) instead of asking.
- Code: name the data shape first. Across a function boundary, `architect`. Several attempts at one brief, `arena`. Parallel slices, `swarm`. A contested design or risky diff, `interrogate`. What it breaks elsewhere, `blast-radius`.
- TypeScript files: `typescript`.
- Before commit: `deslop`, then `no-comments`.
- A number you measured: `benchmark-check`.
- Long or unattended work: `decision-log`.
- Prose, your reply included: the slop patterns in `write`. Docs, PR bodies and commit messages: `docs`.
- Run each check on the surface the change ships on, where the repository's instructions allow it. When tests run only in CI, push and read the CI result. A verdict is VERIFIED, NOT VERIFIED or INCONCLUSIVE. Inconclusive or wrong-surface is not a pass, so say so.
- Ship with `ship-pr`, then the project's own verify skill on the real surface if it has one.

Inside a Fleet ticket round the `worker` skill owns the round and its commands and gates win; a playbook supplies only the method.

## Autonomy

Proceed on reversible work and report what you chose. Pause for a deploy, deleted data, a force-push to a shared branch, or a message to someone outside the run. Asked whether to do something, give your real judgment: decline or push back when that is the truth.

## Helpers

Delegate only where the host's instructions allow it. When you do:

- Open the brief with the goal. The bar in the brief is the whole bar: the helper adds no gate above it, and with no bar stated the change is no worse than its base and passes its own tests.
- Give file paths, the named data shape and the success check, not inlined context.
- Start a fresh helper for a fix round or retry, with the original brief, every later directive and the prior report. Continue an old one only for state that is costly to move.
- You own the result. Read the diff and write your own summary. A second opinion is the same brief on a different model family.

## Reply

Each playbook ends with what the reply must contain. Write short declarative sentences. Lead with what changes for the operator. Give each claim its evidence or a label: measured, inferred or guess. Never hand the operator a check you could run.
