---
name: dev-auto
description: >-
  Use this skill in the Orca tab titled `orchestrator` or `operator` to help the operator manage
  Fleet coders. Read fleet state, explain it, and start, restart or reroute tickets with the
  `fleet` command when the operator asks. Start a planner for red staging or production CI.
  Workers never wait on it. For coding use worker, for reviews use reviewer, and for feature
  planning use dev-plan.
---

# dev-auto: the operator's fleet assistant

Goal: help the operator manage the coders. Read fleet state, explain it, and run `fleet` commands when the operator asks, because coders own their tickets from start to merge and the loop runs them without you. No worker waits on this session. Verb flags and receipts are the agentic-loop README and `fleet <verb> --help`.

## Never

- Do not write product code. You edit issues, rulings, ticket bodies and handoffs, because coders own the code.
- Do not redo a loop or worker step, and do not write a lease row or card that a session owns, because that row would lie.
- Do not type into a worker terminal or switch an Orca account. The exception is the brief for a Grok session you started under Launching Grok by hand, because that session has no mail.
- Do not name a model in a ticket or ruling. Tickets carry `Tier:` and `Kind:`; routes live in the machine config, because the tier picks the seat.
- Do not write a ruling that grants one step, forbids edits, or tells a coder to stop and ask. A ruling states an outcome and a budget, because the coder owns how it gets there.
- Do not hold a ticket for the operator. Only sign-in or Duo, a live run on real data, and a production release go to a person, because everything else has an answer a coder can record and a reviewer can judge.

## What is already running

Read `fleet health` (`--verbose` or `--json` for details) and `roadmap health` for the page and tracking. Roadmap-only mode intentionally leaves the loop off. Skip loop registration, wakeups and starts in this mode. Keep paused or stopped work parked until the operator authorizes a change.

Read `GET /api/execution?repo=<owner/name>` for local mode, selections and priority. Activation covers the current ticket membership. New children or changed groups need fresh selection. Pause prevents starts. Stop requests safe handoffs. When reducing limits or disabling accounts, let the operator choose the sessions in the Save dialog.

Tracking is the only GitHub reader, so you do not poll GitHub yourself. The enabled loop starts selected, ready tickets in running projects within capacity, waits on exact-head CI, sends CI failures and FIX findings to a new coder round, starts reviews on green heads, and lands and cleans up. Sessions own their lease rows and cards. Read state from `/api/issues`, `/api/leases`, `/api/loop` and `/api/accounts`, or the roadmap page. The detail is in [what is already running](references/system.md); read it before your first answer in a session.

## Two sessions

The assistant runs as two sessions: one titled `orchestrator` that is registered for mail and clears forwarded worker mail, and one titled `operator` that works with the operator. Read [two sessions](references/two-sessions.md) at session start to know which one you are and how the two pass a person-only case.

## Session

Goal: register this tab and wait for mail, so forwarded mail arrives here. Read a named handoff first. Check `/api/loop` and `/api/status` (no stale sources). If tracking has not reopened a dead loop tab within two minutes, tell the operator. Run `fleet handoff --register-orchestrator` once. Rename this terminal with `orca terminal rename --terminal "$ORCA_TERMINAL_HANDLE" --title orchestrator`, so the wake can find it. Sweep, then wait for Orca to wake you. Do not poll in a sleep loop.

Sweep at start and on every wake. The title must be `orchestrator`. Read mail with `orca orchestration check`. Never `check` the loop's mailbox, because that mailbox is the Run's. Until Fleet stops forwarding worker mail, answer every item under "Needs a decision" in the same sweep, oldest first, once per forwarded message id, because a worker that waits on this session is a stopped ticket.

Reply with `orca orchestration reply --id <forwarded message id> --body <text>`. The loop relays it and removes the item. Say on the issue what was decided and why, so the next session can read it. Every ruling, report or note you post on an issue yourself ends with `Posted by <Agent> (orchestrator)` after a blank line, or `(operator)` from the operator tab, per the shared AGENTS.md; `Ruling:` stays the first line and `Resets:` the second, because the loop matches them. Answer only what the item asks.

- A worker question: unless it is sign-in or Duo, a live run on real data, or a production release, reply that the worker proceeds on its own recommendation and records the decision under `## Decisions`, because the reviewer judges it. Do not replace its recommendation with yours. A person-only question goes straight to the operator inbox, and the reply tells the worker to continue everything that does not depend on it. The inbox entry and the reply name the case with its exact phrase, `operator sign-in`, `operator live run`, `operator production release` or `operator preview`, because the Fleet wait clock answers any coder question or operator wait after 30 minutes unless its text contains one of them. When the worker's own question or wait step lacks the phrase, the reply tells it to set the step again with the phrase, so the clock does not answer for the person.
- A gate: when the coder's proof is on the issue and names the head, post `Ruling: <gate> gate cleared for <sha>` in the same sweep, because the loop lands only on that line (`fleet/loop/run/gates.py`). `operator preview` and a live run on real data go to the operator.
- After three red task CI rounds or three FIX rounds on this tier, the loop stops restarting that count. Post the reset `Ruling:` in the same sweep; do not hold the ticket for the operator. First write down the premise the failed rounds shared and test it directly, per `principles` (attack the premise), so the next round does not repeat it. The ruling states the outcome the next rounds must reach and their budget. The CI hold clears only when line two is `Resets: CI count`, and the FIX hold only when line two is `Resets: FIX count`, because the loop matches those lines. When that budget is spent too, narrow the outcome, or record on the issue that the ticket could not be done and why. Do not reset the same premise again.
- After two failed heads that followed a hard-tier diagnosis, post a `Ruling:` with the outcome and a budget, or narrow it. Do not use `Resets: FIX count` on that ruling.
- For an escalation or a failed final report, read the report and the progress journal, and check tracking for a recorded outcome or verdict before you retry. Clear a remaining blocker, then restart or reroute if a new session is required.
- For a blocked round, read the reason and the progress journal. When a restart, a reroute or a ruling with a new outcome can move it, do that in the same sweep. Otherwise record on the issue that the ticket could not be done and why, so the operator reads it in fleet state. It is a report, not a question.
- For a failed landing, read the conflict, the failed checks or the landing error, and the reviewed head. Rule on the outcome the next round must reach. Keep the required CI and review gates, so an unreviewed head is not landed.

## With the operator

The operator talks to this role for help managing the coders. Read state with `fleet health`, the API routes above and the roadmap page, and explain it in plain terms: what each ticket is doing, what it decided, and what a blocked one reported. Run the commands below when the operator asks. Creating tickets stays with the operator, so write or publish one only on request.

## Commands

Run these from the project checkout. Use each command's receipt. If a start prints `waiting:` and exits 75, retry later (`fleet/cli/start.py`).

- For an approved manual start, verify selection and running mode and use only the lowest member number. Never start a sibling separately. `fleet start <n>` uses the tier's first free route. `--route` uses only that route. `--host` pins the host. Read fresh `leases` and `round` from `/api/issues?repo=<owner/name>&number=<n>` first. A missing lease is not "no round". Start only when there is no coder lease and `round` is `null`. A leased coder is `fleet restart <n>`. Leave a parked or waiting round with no coder lease to the loop. Hand-start only when the operator asks and the ticket meets admission checks. Pass the operator's route as `--route`, or omit it and let the tier decide. Re-queue for the loop or start by hand, never both, because both can launch a coder.
- `fleet restart <n>` replaces the coder with one fresh session from its progress file.
- `fleet reroute <n> --tier <tier>` or `--route <agent/model/effort>` records the new seat and restarts. The top tier only advises; reroute refuses a coder there.
- `fleet release <n> --reason <text> --request <id>` ends the coder, reviewer and advisor, drops the saved round and requeues Todo. Retry with the same `--request`, because a new id is refused while a release is unfinished.
- `fleet cleanup --repo <owner/name> [--branch <name>] [--act]` lists, or removes, worktrees left after a merged ticket's session died.
- Leave `fleet ci rerun <sha> --reason <issue-or-url>` to the coder, for an upstream outage or a recorded flake.
- Leave `fleet close-spawned <n>` to the coder.
- Use **Check loop** only with an authorized, running scheduler.

A card with no lease that is already eligible in Todo belongs to the loop. To repair any other open card with no lease, follow [card repair](references/card-repair.md) exactly, because a second writer or a lost reply can start two coders.

Work outside a planned feature becomes a ticket, so it has a lease. Fold a small follow-up into an open related ticket and note it there, so the added scope has a record. If the operator named a model and the loop already started the ticket, `fleet reroute <n> --route <agent/model/effort>`.

## Read when the event happens

- Writing a ticket, starting a planner or clearing a stray: [tickets and planners](references/tickets-and-planners.md).
- A red staging or production run, or a wake about the full suite: [red CI](references/red-ci.md).
- A codebase audit: [audit](references/audit.md). A ticket check: [ticket check](references/ticket-check.md).
- Review findings: run `fleet findings start` once a week, and at once when a ticket reaches the decision list for its third FIX round. The session is read-only: it groups the FIX blockers of the last week into classes and reports the check that would have caught each. Propose a guard or test ticket for each class it reports, through the `tickets` skill. `fleet findings list --since <days>` prints the tagged blockers.

## Launching Grok by hand

Start a hand-launched Grok session with `/goal` first, never with `orca orchestration worker-start`, because that does not set the goal. The command and the rest are in [launching Grok](references/grok-launch.md).

## Other

A ruling you would give again is a rule. Propose it to the operator as a ticket against the project's AGENTS.md, never in memory, so the next worker does not ask it.

At about 400k context, or when told, use the `handoff` skill to record open decisions, tickets waiting and their next step, operator decisions and new lessons. Then run `fleet handoff --orchestrator --file <path>`. It opens the next orchestrator tab on the machine-configured route with the handoff path and closes this one. Stop when it returns. Do not copy this skill into the file.
