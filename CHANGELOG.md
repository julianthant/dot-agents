# Changelog

## Unreleased

- Removed the Fleet cutover guide and outdated workflow instructions from the skill index.
- The Claude settings template turns off `analyze`, the duplicate `anthropic-skills:write` and the
  `codex` plugin. `arena`, `swarm`, `hillclimb` and `decision-log` are listed by name only.
- Fleet no longer runs work. The `ci-wait` hook is gone, so `gh` reads run directly in every project.
  `dev-auto`, `fleet-setup`, `worker` and `reviewer` moved to `deprecated`. The shared instructions,
  `tickets`, `handoff` and `dev-plan` no longer name `fleet` commands. Roadmap keeps tracking projects.
- Fleet has no orchestrator session: `dev-auto` is one operator's-assistant session that answers listed
  questions with `fleet decisions answer` on the operator's word, and `two-sessions` is gone.
  `worker`, `tickets`, `dev-plan`, the shared `AGENTS.md` and Claude's instructions describe the
  "Needs you" list, the wait clock, the failure ladder and gates cleared by `Evidence: <gate>`.
- Every issue or pull request comment an agent posts itself ends with `Posted by <Agent> (<role>)`;
  `worker`, `dev-auto` and `tickets` say where.
- Skills, hooks and shared instructions change on a worktree branch and land through a pull request,
  never in the live checkout; `skills` and `update` follow.
- A `Kind: ui` ticket gets a reviewer after green task CI; `reviewer` loads `ui-review` and judges
  the rendered interface.
- `dev-auto` says when to run `fleet findings start` and what to do with its report.
- Ten more exposed skills (nine `ui-*` skills and `architect`) carry the shorter description with
  `metadata.method`. `tdd` says that in a ticket round the seams are the ones the ticket names.
- A ticket's `Skills:` line is picked by ticket shape in `tickets`, may be `none`, and never names a
  role skill. `expose --check` validates a line. `worker` and `reviewer` read the line accordingly.
- `dev-auto`, `why` and `brainstorm` keep what every use needs; rare procedures move to references.
- `fix-ci`, `babysit` and six unused playwright reference skills move to `deprecated` and are
  typed-only. `cook`, `fleet-setup`, `find-skills`, `update` and `feedback` are typed-only.
- Exposed skills carry a shorter description; how each works moved to `metadata.method`, which
  `expose` prints. `ship-pr` applies outside Fleet tickets only and drops its stale PR rules.
- `cook` is a router over playbooks (bug fix, feature, refactor, perf, investigation, prototype,
  large change, unattended, pickup), each ending in what the reply must contain.
- New skills adapted from pstack: `principles`, `arena`, `swarm`, `no-comments`, `typescript`,
  `decision-log`, `hillclimb`, `create-formal-verification-skill`,
  `maintain-formal-verification-skill`, `sharpen`, `reframe`, `teach`, `recall`, `no-prose`.
- `arena` leaves `architect`; `interrogate` proves a finding with a run before it can be acted on.
- `diagnose` gains the shared-premise check and a forensics reference; the blind-run procedure,
  `status-report` and the learn procedure gain smaller additions.

## 0.1.0 - 2026-12-05

- Skills sit in buckets: `skills/<bucket>/<name>/`.
- `README.md` lists every skill and is generated from the skill headers.
- Claude Code plugin and marketplace manifests in `.claude-plugin/`.
- `SCOPE.md`, `VERSION` and this changelog.
- One `THIRD_PARTY_NOTICES.md` replaces the licence files inside skill folders.
- CI checks skill headers, names, `SKILL.md` size, the manifest and README drift.
