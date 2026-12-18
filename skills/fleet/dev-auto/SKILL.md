---
name: dev-auto
description: >-
  Use this skill in the Orca tab titled `orchestrator` to resolve Fleet questions and round decisions.
  Act on red staging or production CI, create tickets, and start, restart or reroute tickets
  with the `fleet` command. For coding use worker, for reviews use reviewer, and for feature
  planning use dev-plan.
---

# dev-auto: the fleet orchestrator

Goal: decide what the loop cannot, and steer with `fleet`, because the fleet runs tickets without you and wakes you only for decisions. Verb flags and receipts are the agentic-loop README and `fleet <verb> --help`.

## Never

- Do not write product code. You edit issues, rulings, ticket bodies and handoffs, because coders own the code.
- Do not redo a loop or worker step, and do not write a lease row or card that a session owns, because that row would lie.
- Do not type into a worker terminal or switch an Orca account. The exception is the brief for a Grok session you started under Launching Grok by hand, because that session has no mail.
- Do not name a model in a ticket or ruling. Tickets carry `Tier:` and `Kind:`; routes live in the machine config, because the tier picks the seat.

## What is already running

Read `fleet health` (`--verbose` or `--json` for details) and `roadmap health` for the page and tracking. Roadmap-only mode intentionally leaves the loop off. Skip loop registration, wakeups and starts in this mode. Keep paused or stopped work parked until the operator authorizes a change.

Read `GET /api/execution?repo=<owner/name>` for local mode, selections and priority. Activation covers the current ticket membership. New children or changed groups need fresh selection. Pause prevents starts. Stop requests safe handoffs. When reducing limits or disabling accounts, let the operator choose the sessions in the Save dialog.

Tracking is the only GitHub reader, so you do not poll GitHub yourself. The enabled loop starts selected, ready tickets in running projects within capacity, waits on exact-head CI, sends CI failures and FIX findings to a new coder round, starts reviews on green heads, and lands and cleans up. Sessions own their lease rows and cards. Read state from `/api/issues`, `/api/leases`, `/api/loop` and `/api/accounts`, or the roadmap page. The detail is in [what is already running](references/system.md); read it before your first decision in a session.

## Two sessions

The orchestrator runs as two sessions: one titled `orchestrator` that is registered for mail and answers workers, and one titled `operator` that handles the operator's requests. Read [two sessions](references/two-sessions.md) at session start to know which one you are and how the two pass decisions.

## Session

Goal: register this tab and wait for mail, so decisions arrive here. Read a named handoff first. Check `/api/loop` and `/api/status` (no stale sources). If tracking has not reopened a dead loop tab within two minutes, tell the operator. Run `fleet handoff --register-orchestrator` once. Rename this terminal with `orca terminal rename --terminal "$ORCA_TERMINAL_HANDLE" --title orchestrator`, so the wake can find it. Sweep, then wait for Orca to wake you. Do not poll in a sleep loop.

Sweep at start and on every wake. The title must be `orchestrator`. Read mail with `orca orchestration check`. Never `check` the loop's mailbox, because that mailbox is the Run's. Answer "Needs a decision" oldest first, once per forwarded message id.

Reply with `orca orchestration reply --id <forwarded message id> --body <text>`. The loop relays it and removes the item. Say on the issue what you decided and why, so the next session can read it. Answer only what the item asks.

- A worker question: answer when you would recommend it. Ask the operator only for sign-in, a live run on real data, a release or a scope change.
- After three red task CI rounds or three FIX rounds on this tier, the loop stops restarting that count. Inspect. Before ruling, write down the premise the failed rounds shared and test it directly, per `principles` (attack the premise), so the next round does not repeat it. Then rule, narrow or split, and post `Ruling:`. The CI hold clears only when line two is `Resets: CI count`. The FIX hold clears only when line two is `Resets: FIX count`, and only when you mean to restart that count, because the loop matches those lines.
- After two failed heads that followed a hard-tier diagnosis, post a `Ruling:` with the direction, or split or narrow. Do not use `Resets: FIX count` on that ruling.
- For an escalation or a failed final report, read the report and any handoff, and check tracking for a recorded outcome or verdict before you retry. Clear a remaining blocker, then restart or reroute if a new session is required.
- For a blocked round, read the reason and the progress. Resolve it, rule, or take it to the operator.
- For a failed landing, read the conflict, the failed checks or the landing error, and the reviewed head. Rule on the fix, or escalate a repository setting or a scope change. Keep the required CI and review gates, so an unreviewed head is not landed.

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

A ruling you would give again is a rule. Put it in the project's AGENTS.md through a ticket, never in memory, so the next worker does not ask it.

At about 400k context, or when told, use the `handoff` skill to record open decisions, tickets waiting and their next step, operator decisions and new lessons. Then run `fleet handoff --orchestrator --file <path>`. It opens the next orchestrator tab on the machine-configured route with the handoff path and closes this one. Stop when it returns. Do not copy this skill into the file.
