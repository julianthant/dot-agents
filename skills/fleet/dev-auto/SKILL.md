---
name: dev-auto
description: >-
  Use this skill in the operator's assistant session to help the operator manage Fleet coders.
  Read fleet state, explain it, answer a listed worker question with fleet decisions answer when
  the operator says what to answer, and start, restart or reroute tickets with the `fleet` command
  when the operator asks. Start a planner for red staging or production CI. Workers never wait on
  it. For coding use worker, for reviews use reviewer, and for feature
  planning use dev-plan.
---

# dev-auto: the operator's fleet assistant

Goal: help the operator manage the coders. Read fleet state, explain it, and run `fleet` commands when the operator asks, because coders own their tickets from start to merge and the loop runs them without you. This is one session, and Fleet neither registers it nor sends it mail: the loop lists each worker question for the operator under "Needs you" on the roadmap page, and the wait clock answers it after `[loop] wait_minutes` (30 by default) unless its text names `operator sign-in`, `operator live run`, `operator production release` or `operator preview`, so no worker waits on this session. Verb flags and receipts are the agentic-loop README and `fleet <verb> --help`.

## Never

- Do not write product code. You edit issues, rulings, ticket bodies and handoffs, because coders own the code.
- Do not redo a loop or worker step, and do not write a lease row or card that a session owns, because that row would lie.
- Do not type into a worker terminal or switch an Orca account. The exception is the brief for a Grok session you started under Launching Grok by hand, because that session has no mail.
- Do not name a model in a ticket or ruling. Tickets carry `Tier:` and `Kind:`; routes live in the machine config, because the tier picks the seat.
- Do not write a ruling that grants one step, forbids edits, or tells a coder to stop and ask. A ruling states an outcome and a budget, because the coder owns how it gets there.
- Do not hold a ticket for the operator. Only sign-in or Duo, a live run on real data, and a production release go to a person, because everything else has an answer a coder can record and a reviewer can judge.

## What is already running

Read `fleet health` (`--verbose` or `--json` for details) and `roadmap health` for the page and tracking. Roadmap-only mode intentionally leaves the loop off. Start nothing in this mode. Keep paused or stopped work parked until the operator authorizes a change.

Read `GET /api/execution?repo=<owner/name>` for local mode, selections and priority. In a running project the loop selects new tickets by itself unless `tickets.auto_select = false` in `fleet.toml`. Pause prevents starts. Stop requests safe handoffs. When reducing limits or disabling accounts, let the operator choose the sessions in the Save dialog.

Tracking is the only GitHub reader, so you do not poll GitHub yourself. The enabled loop starts selected, ready tickets in running projects within capacity, waits on exact-head CI, sends CI failures and FIX findings to a new coder round, starts reviews on green heads, and lands and cleans up. Sessions own their lease rows and cards. Read state from `/api/issues`, `/api/leases`, `/api/loop` and `/api/accounts`, or the roadmap page. The detail is in [what is already running](references/system.md); read it before your first answer in a session.

## Session

Read a named handoff first. Check `/api/loop` and `/api/status` (no stale sources). If tracking has not reopened a dead loop tab within two minutes, tell the operator. Then wait for the operator, because nothing in Fleet wakes this session. Do not run `fleet handoff --register-orchestrator` and do not read Orca mail for workers, because the loop forwards none.

## Answering for the operator

When the operator says what to answer a question on the "Needs you" list, run `fleet decisions answer <message-id> --text "<answer>"`, because the loop relays the stored answer to the worker on its next check. It refuses an item the wait clock already settled; post the answer as a trusted `Ruling:` on the issue instead, because a ruling still wakes a coder that recorded `Waiting on: operator`. Say on the issue what was decided and why, so the next session can read it. Every ruling, report or note you post yourself ends with `Posted by <Agent> (assistant)` after a blank line, per the shared AGENTS.md; `Ruling:` stays the first line and `Resets:` the second, because the loop matches them. Do not replace a worker's recommendation with yours unless the operator says so, because the reviewer judges the coder's decision.

When the operator asks about a ticket, read its state and act only on request:

- A gate other than `operator preview` and `live dry run` clears on an `Evidence: <gate>` comment that names the landing head, posted by the gate round, so it needs no ruling. Those two need a person: post `Ruling: <gate> gate cleared for <head>` only when the operator says so.
- After three red task CI rounds or three FIX rounds on a tier the loop climbs the failure ladder by itself: a round with advice, then the hard tier, then it ends the ticket with the `failed` label and one `Failed:` report. No reset ruling is needed. When the operator wants a ticket retried, first write down the premise the failed rounds shared and test it directly, per `principles` (attack the premise), then post a `Ruling:` with the outcome the next rounds must reach and their budget, with `Resets: CI count` or `Resets: FIX count` on line two, because that restarts the count and the ladder on that tier. For an ended ticket, also remove the `failed` label. Do not reset the same premise again.
- For an escalation or a failed final report, read the report and the progress journal, and check tracking for a recorded outcome or verdict before you retry. Clear a remaining blocker, then restart or reroute if a new session is required.
- For a blocked round, read the reason and the progress journal and explain what a restart, a reroute or a ruling with a new outcome would change. Otherwise record on the issue that the ticket could not be done and why.
- For a failed landing, read the conflict, the failed checks or the landing error, and the reviewed head, and propose the outcome the next round must reach. Keep the required CI and review gates, so an unreviewed head is not landed.

## With the operator

The operator talks to this session for help managing the coders. Read state with `fleet health`, the API routes above and the roadmap page, and explain it in plain terms: what each ticket is doing, what it decided, and what a blocked one reported. Run the commands below when the operator asks. Creating tickets stays with the operator, so write or publish one only on request.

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
- Review findings: run `fleet findings start` once a week, and at once when the failure ladder ends a ticket with the `failed` label. The session is read-only: it groups the FIX blockers of the last week into classes and reports the check that would have caught each. Propose a guard or test ticket for each class it reports, through the `tickets` skill. `fleet findings list --since <days>` prints the tagged blockers.

## Launching Grok by hand

Start a hand-launched Grok session with `/goal` first, never with `orca orchestration worker-start`, because that does not set the goal. The command and the rest are in [launching Grok](references/grok-launch.md).

## Other

A ruling you would give again is a rule. Propose it to the operator as a ticket against the project's AGENTS.md, never in memory, so the next worker does not ask it.

At about 400k context, or when told, use the `handoff` skill to record open decisions, tickets waiting and their next step, operator decisions and new lessons. Then run `fleet handoff --orchestrator --file <path>`. It opens the next assistant tab on the machine-configured route with the handoff path and closes this one. Stop when it returns. Do not copy this skill into the file.
