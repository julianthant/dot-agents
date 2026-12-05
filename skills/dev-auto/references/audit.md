# Codebase audit

A read-only pass over one project for dead code, stale flags and high-risk bugs, delivered as one
ranked report. Run it when the operator asks, or when a run of FIX rounds or red CI suggests a
part of the codebase has drifted.

## Start

From the project's checkout:

```sh
fleet audit start
```

It starts one audit lead on the machine config's audit-lead route. The lead's brief names the
audit-worker routes from the same config. A repeat on the same UTC day finds the running lead, so
the command is safe to rerun. The lead holds no lease and the loop does not restart it; if it
dies, start it again the next day or read what it left.

## What the lead does

The brief tells the lead to:

1. Split the codebase into areas that together cover every source directory, sized so each takes
   one worker about the same effort. Large or tangled directories get split; small related ones
   are grouped.
2. Spread the areas over the audit-worker routes so no route and no account carries more than its
   share. A worker whose account runs out hands its remaining areas to another route, not to a
   worker that is already loaded.
3. Have every worker report `file:line` facts only, each with its risk and the evidence.
4. Merge the findings into one report ranked by risk and send it as its final report.

## Exclusions

Spend the audit on what nothing else catches. Before the lead splits the work, give it the list
of what the project's checks already find, and tell it to drop findings of those kinds:

- anything the linters and type checker in the project's CI report (unused imports, formatting,
  type errors, unreachable code a linter flags);
- size and architecture limits that a dedicated check enforces (file size ceilings, import
  rules);
- dependency and secret scans that CI already runs;
- issues already open for the same `file:line`.

Read the project's CI workflow and AGENTS.md to build that list. Send it with
`orca orchestration send --to <lead terminal> --subject "Audit exclusions" --body <list>` right
after the start receipt names the lead's terminal.

## Acting on the report

Present the ranked findings to the operator; they pick. Each pick becomes a ticket through the
`tickets` skill and `fleet ticket`; group findings in one area into one ticket. The audit opens
no issues itself.
