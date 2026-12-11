---
name: tickets
description: >-
  Use this skill when a spec, plan or conversation has to be split into work for other agents:
  tracer-bullet vertical slices with blocking edges, each published with `fleet ticket` as a GitHub
  issue that carries its brief, the skills its worker loads, its milestone, tier and kind. Use it
  whenever work is handed to other sessions, even if the user only says "break this up"; not for
  writing the spec (spec) or doing the work.
metadata:
  source: "https://github.com/mattpocock/skills"
  source_path: "skills/engineering/to-tickets"
  source_version: "4ae2317ddb22b046e26455e4f9c9b3aaaf62212d"
  license: "MIT"
---

# To Tickets

Break a plan, spec, or conversation into a set of **tickets**: tracer-bullet vertical slices, each declaring the tickets that **block** it.

Publish each ticket with `fleet ticket`, which creates a Task issue in its milestone, attaches it to
its parent when specified, adds its board card in Todo and sets its blockers. The loop starts each ready ticket on
the first free route of its tier; the orchestrator (the `dev-auto` skill) handles what the loop
cannot.

## Process

### 1. Run `expose`

Load the `expose` skill and read its whole output. Every ticket's `Skills:` line names skills from that list only.

### 2. Gather context

Work from whatever is already in the conversation context. If the user passes a reference (a spec path, an issue number or URL) as an argument, fetch it and read its full body and comments.

### 3. Explore the codebase (optional)

If you have not already explored the codebase, do so to understand the current state of the code. Ticket titles and descriptions should use the project's domain glossary vocabulary, and respect ADRs in the area you're touching.

Look for opportunities to prefactor the code to make the implementation easier. "Make the change easy, then make the easy change."

### 4. Draft vertical slices

Break the work into **tracer bullet** tickets.

<vertical-slice-rules>

- Each slice cuts a narrow but COMPLETE path through every layer (schema, API, UI, tests): vertical, NOT a horizontal slice of one layer
- A completed slice is demoable or verifiable on its own
- Each slice is sized to fit in a single fresh context window
- Size every slice as focused work of uniform, predictable difficulty: break the work down until
  each ticket fits the `normal` tier. Name `hard` or `top` only for a real edge case that cannot be
  split further, and say why in the brief
- Any prefactoring should be done first

</vertical-slice-rules>

Give each ticket its **blocking edges**: the other tickets that must complete before it can start. A ticket with no blockers can start immediately.

**Wide refactors are the exception to vertical slicing.** A **wide refactor** is one mechanical change (rename a column, retype a shared symbol) whose **blast radius** fans across the whole codebase, so a single edit breaks thousands of call sites at once and no vertical slice can land green. Don't force it into a tracer bullet; sequence it as **expand–contract**. First expand: add the new form beside the old so nothing breaks. Then migrate the call sites over in batches sized by blast radius (per package, per directory), each batch its own ticket blocked by the expand, keeping CI green batch to batch because the old form still exists. Finally contract: delete the old form once no caller remains, in a ticket blocked by every migrate batch. When even the batches can't stay green alone, keep the sequence but let them share an integration branch that all block a final integrate-and-verify ticket; green is promised only there.

**Deepenings follow their own rules.** A **deepening** reshapes an existing module behind a smaller
interface (the `codebase-design` vocabulary). A file's **size ceiling** is the repository's own. In
hr-relay a file is over its ceiling when the size guard lists it in
`tests/architecture/tooling/helpers/source-size-ceilings.json` on the ticket's base ref.

- **T1, order.** A deepening is three kinds of ticket, each blocked by the one before: tests at
  the seam with no production change; then move-only changes with no assertion change; then
  interface cleanup.
- **T2, reading budget.** A coder reads at most 4,000 lines of source. A ticket inside a larger
  file names the symbols it changes and the one internal module it extracts.
- **T3, no shared oversized file.** Two open tickets never own the same file over its size
  ceiling: give it to one ticket and let the others own what it extracts. The loop refuses to
  start a ticket while a live ticket owns such a file with it. Ready tickets can run in parallel
  within host targets and available account capacity. When a smaller shared file causes a conflict,
  the coder whose PR merges second resolves it.
- **T4, operator picks the shape.** A deepening of a file over 1,500 lines carries the interface
  the operator picked, written into the ticket; the coder does not choose the shape.

List the over-ceiling files with `git show <ref>:tests/architecture/tooling/helpers/source-size-ceilings.json`
and count a file's lines with `git grep -I -c '' <ref> -- <path>`. Check each
deepening ticket against T1 to T4 before quizzing the user.

For example, deepening a 3,000-line `run-queue.ts` around its `projectRunQueue` function,
behind the `RunQueue` interface the operator picked, is three tickets in a chain:

1. `Run queue / Seam tests`: owns a new test file; tests the projection through `RunQueue` with
   no production change.
2. `Run queue / Extract projection`: owns `run-queue.ts` and the new `run-queue-projection.ts`;
   moves `projectRunQueue` there with no assertion change; blocked by 1.
3. `Run queue / Interface`: owns `run-queue-projection.ts` and the callers outside `run-queue.ts`;
   callers use `RunQueue`; blocked by 2.

Each ticket names its files and symbols, reads under 4,000 lines and carries the
picked interface (T2, T4); the three run in T1 order; only ticket 2 owns `run-queue.ts`, and
`run-queue-projection.ts` stays under the ceiling (T3).

For each ticket also choose the skills its worker needs, its tier and kind, and its milestone.
A ticket checked by task CI and a reviewer omits `done-check`, and names `benchmark-check` only
when an acceptance item reports a measured number.
Name no model: the tier picks the coder and reviewer. Tickets that can run at the same time may
share files at or below their size ceilings. Give each over-ceiling file to one ticket (T3). Every
ticket has a milestone; group tickets into open milestones of the target repository by their
blockers.

### 5. Check move feasibility

Before publishing any move, split or extraction ticket, perform the literal change described in
the brief on a scratch branch from the current base. Follow the repository's verification rules
to run its architecture tests and typecheck. Measure each capped part of the resulting interface
(for example, hook inputs, captured values or parameters). Record the base SHA, check results
and measured counts against their caps in the brief.

Include any required guard edits in `Owned paths` or link to the repository's standing rule that
grants those implied paths. If the move fails a guard that must stay intact or exceeds a cap,
redesign and recheck it or drop it. Publish only after the check passes. Draft dependent tickets,
including interface follow-ups, only after their prerequisite move passes.

In briefs, cite symbols and repo-relative files. Omit line numbers.

- For a ticket that adds a storage table, trace how an existing table is registered and list every
  required registration file in `Owned paths`, including schema lists, migration lists,
  inventories, and guards.
- For a ticket that touches an enum or schema that feeds DDL or any other stored shape, name the
  schema-shape risk in the brief. Identify member order and membership as part of the stored shape,
  and require in acceptance that a store created before the change still opens afterward.
- For a ticket that touches migrations, direct the coder to leave shipped migrations intact and
  put schema changes in a new migration.

For each acceptance item that names evidence, say exactly what must be posted on the issue.
For example, write “Links to all 4 passing shard runs are posted on this issue.” The coder must
post and verify each required pre-merge result before handing the completed scope back with
`fleet done --pushed`. Put evidence obtainable only after merge on a separate ticket that depends
on the landing ticket so the loop can close the original issue on merge.

### 6. Quiz the user

Present the proposed breakdown as a numbered list. For each ticket, show:

- **Title**: `<feature> / <lane>`
- **Blocked by**: which other tickets (if any) must complete first
- **What it delivers**: the end-to-end behaviour this ticket makes work
- **Skills, tier, kind**
- **Milestone and parent**: the open milestone and the parent issue, if any

Ask the user:

- Does the granularity feel right? (too coarse / too fine)
- Are the blocking edges correct: does each ticket only depend on tickets that genuinely gate it?
- Should any tickets be merged or split further?

Iterate until the user approves the breakdown.
Repeat the feasibility check for any move, split or extraction changed during this iteration.

### 7. Publish the GitHub issues

Write each approved ticket to a file that starts with `# <title>` followed by the body below, and
publish it, starting with blockers:

```sh
fleet ticket --project <owner/name> --body-file <file>
```

It prints the new issue's `number` and `url`. It refuses a body whose label lines are missing,
empty or repeated, and an unknown milestone, parent or blocker, before anything is written. A ticket
it refused is fixed and published again. When it fails partway, it reports what it created and the
`--issue <n>` rerun that resumes; run that. Report each issue's URL and its blockers.

The loop can start any ticket whose blockers are all complete. For a linear chain that means top to bottom.

Leave the parent issue's content and state as they are.

<issue-body-template>

Outcome: the end-to-end behaviour this ticket makes work, from the user's perspective, not a layer-by-layer implementation list.
Stop when: the final coder round pushes the completed scope and hands it to the loop with `fleet done --pushed <sha>`. The loop lands the ticket.
Owned paths: the repo-relative paths this worker may change.
Always allowed (no question): lowering or removing a source-size ceiling entry to the measured size; one docs/guard-inventory.json row for a new architecture test; naming a new test file after the tracked module stem the layout guard requires; the doc entry that describes the changed behavior; import-only edits in files that import a moved name. List each in the PR body.
Branch: `task/<feature>/<lane>`
Checks: the commands that prove the outcome.
Milestone: <open milestone title>
Parent: <owner/name#n, or none>
Blocked by: <comma-separated owner/name#n or #n, or none>
Do not touch: paths, systems and decisions outside this ticket. It never overrides the Always allowed line.
Acceptance:
- [ ] Criterion 1
- [ ] <Required evidence> is posted on this issue.

Skills: a, b, c
Tier: normal | hard | top
Kind: backend | ui
Gate: none | copy proof | live dry run | operator preview

</issue-body-template>

Each label line occurs once. A `ui` ticket starts on its tier's Claude model and has no reviewer;
green task CI clears it. Use `Gate:` to name any proof or approval the coder must clear through
`fleet ask` before `fleet done --pushed`.

Outside the owned paths, avoid specific file paths or code snippets: they go stale fast. Exception: if a prototype produced a snippet that encodes a decision more precisely than prose can (state machine, reducer, schema, type shape), inline it and note briefly that it came from a prototype. Trim to the decision-rich parts, not a working demo, just the important bits.
