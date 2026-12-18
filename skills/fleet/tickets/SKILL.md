---
name: tickets
description: >-
  Use this skill when a spec, plan or conversation has to be split into work for other agents:
  tracer-bullet vertical slices with blocking edges, each represented by a GitHub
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

Goal: tracer-bullet tickets with real blocking edges, published only after the operator approves, so a horizontal slice is not handed to a coder and an unapproved ticket is not authorized.

Use an open GitHub milestone, a feature as the parent and native Task or Bug sub-issues with project cards. A child may inherit its parent’s milestone. Use GitHub’s blocked-by relationships. An open blocker on the parent or any member holds the whole ticket, including a dependency within a group.

Each child gets one ticket and one PR by default. To share one PR, apply the same approved `fleet:batch:<kebab-slug>` label to siblings under one parent in one repository and milestone. Neither a shared PR nor similar titles group issues. Keep tier, kind and gate consistent. Give all members writable scopes if any declares owned paths. Separate read-only investigations. Number acceptance items and rulings across members in ascending issue order.

Check **Fleet tickets** in Roadmap. The lowest child number identifies the ticket. Expect `feat/11-short-slug` for a single child or `feat/10-11-12-batch-slug` for children #11 and #12 under #10. Use the planned type, scope and number. Confirm repository CI accepts the generated names before activation.

For migrations, preview proposed edits against current GitHub data. Preserve numbers, bodies, comments, rulings, native links and board state. Flag ambiguous groupings and active assignments for review. Apply only approved edits after rechecking the source. Leave selection and execution unchanged.

Pick the `Skills:` line from the ticket's shape. It carries only what this ticket needs beyond the coder's role: `worker` already loads `pr` at handback and hands off from its progress journal, and a coder may load `diagnose`, `how`, `why`, `research` and `blast-radius` at any time, so never name `worker`, `reviewer`, `pr` or `handoff`. `none` is a complete line.

| Ticket shape | Line |
| --- | --- |
| Behaviour through an existing seam | `none` |
| Bug with an unknown cause | `diagnose`; `Owned paths: none` |
| A new seam or interface | `tdd`; on `hard`, add `architect` |
| Move, split or deepening | `codebase-design` |
| Shared code, schema, wire or stored shape | add `blast-radius` |
| Acceptance reports a measured number | add `benchmark-check` |
| One metric pushed toward a target | `hillclimb` |
| Types or signatures are the design | add `typescript` |
| Docs or instruction text | `docs` |
| UI, job known | up to three leaf `ui-*` skills; job unclear, `ui` |
| `Gate: live dry run` | add the project's verify skill |

Keep to two skills on `normal` and four on `hard` or `top`, because each one spends the coder's context. Name `done-check` only when neither task CI nor a reviewer checks the ticket. For a need the table does not cover, load `expose` and read its whole output. Before publishing, run `python3 <the expose skill's folder>/scripts/expose.py --check "<the line>"`. It refuses a name it does not print, so a missing or role skill is not assigned.

Use the conversation's context. If the user passes a spec path, issue number or URL, read its full body and comments. Explore until titles use the project's glossary and respect ADRs in the area, and look for a prefactor that makes the change easy. Do that prefactor first.

Each slice is a narrow complete path through schema, API, UI and tests, demoable or verifiable alone, and sized to one fresh context and the `normal` tier. Use `hard` or `top` only for an edge that cannot be split, and say why. Name the tickets that must finish first. In a running project the loop selects a new ticket by itself; starting also requires an enabled scheduler, admission checks and capacity.

A wide refactor (one mechanical change whose blast radius breaks call sites everywhere, so no vertical slice can land green) is expand–contract, not a tracer bullet. Expand: add the new form beside the old. Migrate per package or directory, each batch blocked by the expand. Contract: delete the old form in a ticket blocked by every batch. If batches cannot stay green alone, they share an integration branch and block one integrate-and-verify ticket, which is the only place green is promised.

A deepening reshapes a module behind a smaller interface (`codebase-design`). The size ceiling is the repository's. In hr-relay the guard lists over-ceiling files in `tests/architecture/tooling/helpers/source-size-ceilings.json` on the base ref. List them with `git show <ref>:tests/architecture/tooling/helpers/source-size-ceilings.json` and count lines with `git grep -I -c '' <ref> -- <path>`. Check T1–T4 before the quiz.

- **T1.** Three tickets, each blocked by the previous: seam tests with no production change; then a move with no assertion change; then interface cleanup.
- **T2.** A coder reads at most 4,000 lines. A ticket inside a larger file names the symbols it changes and the one module it extracts.
- **T3.** Two open tickets never share a file over its ceiling. One owns it; the others own what it extracts, because the loop will not start the second while a live ticket owns that file. Ready tickets still run in parallel within host and account capacity. The PR that merges second resolves a conflict in a smaller shared file.
- **T4.** Over 1,500 lines, the ticket carries the interface the operator picked. The coder does not choose the shape.

A 3,000-line `run-queue.ts` deepened around `projectRunQueue` behind the operator's `RunQueue` is Seam tests, then Extract projection (owns `run-queue.ts`, move only), then Interface (callers use `RunQueue`). Only the extract owns the original file. Each stays under 4,000 lines and carries the picked interface.

Choose tier, kind and milestone. Name no model. A `ui` loop start keeps only the tier's `claude/` routes when no route is overridden. A `ui` ticket gets a reviewer after green task CI, who loads `ui-review` and judges the rendered interface, so write acceptance a person can see on screen; the coder still runs `ui-review` before its push. Tickets that run together may share files at or below the ceiling. Every over-ceiling file has one owner. Every ticket has a milestone; group them by blockers into open milestones, because the loop does not start a ticket without one.

Before publishing a move, split or extraction, do that change on a scratch branch from the current base. Follow the repository's verification rules when running architecture tests and typecheck, including any CI-only gate. Measure each capped part of the resulting interface. Record the base SHA, check results and each measured count with its cap in the brief, so reviewers can verify feasibility. Put required guard edits in `Owned paths`, or link the standing rule that allows them. If a guard that must stay fails, or a cap is exceeded, redesign and recheck it or drop the move. Publish only after it passes. Draft dependents only after that, so they follow a change that applied. Cite symbols and repo-relative paths. Omit line numbers, because lines move.

A new storage table lists every registration file an existing table uses (schema lists, migration lists, inventories, guards) in `Owned paths`, so the table is actually loaded. An enum or schema that feeds DDL or another stored shape names that risk, treats member order and membership as part of the shape, and accepts only if a store from before the change still opens. A migration ticket leaves shipped migrations intact and puts the schema change in a new one, so databases that already migrated are not rewritten.

Each acceptance item that changes behaviour ends with `(seam: <interface>)`, the public interface its test goes through. Settle it here, because the coder decides what the ticket leaves open and the reviewer judges that against this line. Acceptance that names evidence says exactly what is posted and ends with `(evidence: <name>)`, a short lowercase kebab-case name, for example “Links to two green task CI runs on this head are posted on this issue (evidence: two-green-runs).” `fleet done --pushed` refuses until each name has a trusted issue comment whose first line is `Evidence: <name>` and that names the pushed commit, or one with the same tree. A later trusted `Ruling:` can add a name the same way. `Gate:` proof is not an evidence item, because the landing round clears it. `Gate: operator preview` is only for work a person must look at, and `Gate: live dry run` only for a run on real data. Any other gate is proved in a gate round on the landing head and clears on a trusted comment whose first line is `Evidence: <gate>` and that names that head, so it needs no ruling; only `operator preview` and `live dry run` hold landing until a trusted `Ruling:` clears them. Evidence that exists only after merge goes on a ticket that depends on the landing ticket, so the original issue can close on merge.

Show the numbered breakdown and iterate until the user approves. For each ticket show `[Scope] Imperative description`, its member issues and any batch label, what blocks it, the end-to-end behaviour, skills, tier, kind, milestone and parent. Ask if it is too coarse or too fine, if each edge is a real gate, and if any ticket should merge or split. Repeat the scratch-branch check for a move, split or extraction the quiz changed.

For native naming, omit `Branch:` and use the GitHub relationships above. Confirm the preview after publication. Unlabelled issues with explicit `task/` or `feasibility/` branches keep their existing branch and handoff rules.

The `fleet ticket` filing command requires one of those explicit branches. Use the template below for that path only. Start each file with `# <title>` and publish approved blockers first.

```sh
fleet ticket --project <owner/name> --body-file <file>
```

It prints `number` and `url`. It refuses, before any write, a body that does not start with `# <title>`, a missing, empty or repeated Outcome, Stop when, Owned paths, Branch, Checks, Skills, Kind, Tier or Milestone line, a Branch outside task CI's prefixes, and an unknown milestone, parent or blocker (`fleet/github/tickets.py`). Fix a refusal and publish again. On a partial failure, run the `--issue <n>` command it prints, so you do not create a duplicate. Report each URL and its blockers. An issue body `fleet ticket` files needs no signature, but a comment you post yourself, such as a link to a follow-up Bug on the issue that found it, ends with the `Posted by <Agent> (<role>)` line the shared AGENTS.md names. Leave the parent issue's content and state alone.

<issue-body-template>

Outcome: the end-to-end behaviour this ticket makes work, from the user's perspective, not a layer-by-layer implementation list.
Stop when: the final coder round pushes the completed scope and hands it to the loop with `fleet done --pushed <sha>`. The loop lands the ticket.
Owned paths: <comma-separated repo-relative pathspecs, each optionally in backticks, or none>
Branch: `task/<feature>/<lane>`
Checks: the commands that prove the outcome.
Milestone: <open milestone title>
Parent: <owner/name#n, or none>
Blocked by: <comma-separated owner/name#n or #n, or none>
Do not touch: paths, systems and decisions outside this ticket.
Acceptance:
- [ ] Criterion 1 (seam: <interface>)
- [ ] <Required evidence> is posted on this issue (evidence: <name>).

Skills: none | a, b
Tier: normal | hard | top
Kind: backend | ui
Gate: none | live dry run | operator preview

</issue-body-template>

`Owned paths:` is a list `fleet done --pushed` checks. Each entry is a pathspec in git's glob form: a directory covers everything under it, `*` stays inside one folder and `**/` crosses folders. Notes such as "(new)" or "only the table" go in the Outcome or Acceptance, because a note in the line turns it into prose and skips the check. Do not list the paths in the project's `fleet.toml` `[tickets] always_allowed`, because the check already allows them. A `diagnose` ticket writes `Owned paths: none`, because its cause and its files are unknown. A changed path outside the list and the always-allowed paths must be named in the coder's `pr-body.md` with the reason it had to change, or `fleet done` refuses, and the reviewer judges each reason.

Use each label once, so readers have one governing value. `Gate:` names proof the landing head needs. An `Evidence: <gate>` comment on that head clears it, except `operator preview` and `live dry run`, for which the coder asks once with `fleet ask` and the loop holds landing until a trusted `Ruling:` clears it. Outside owned paths, skip file paths and snippets, because they go stale. A prototype snippet that states a decision prose cannot (state machine, reducer, schema, type shape) may be inlined, marked as from the prototype, and trimmed to the decision.
