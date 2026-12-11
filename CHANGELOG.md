# Changelog

## Unreleased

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
