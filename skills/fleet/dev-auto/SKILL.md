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

Tracking (`fleet serve`) is the only GitHub reader. It polls issues, cards, pull requests, heads and workflow runs, serves them, and is what `fleet install` keeps alive. It reopens `fleet loop` when the last check is over 2 minutes old, and it wakes you once per red staging or production run, so you do not poll GitHub yourself.

The lease store is `roadmap/project.sqlite3` in the main checkout, plus one machine database for accounts and pending decisions. Each coder and reviewer has one row (issue, role, stage, commit, session, host, account, route, tier, restarts, timestamps). Only that session's `fleet lease update` moves the update time. Sessions set their card with `fleet track`. A finished role deletes the row; a handoff moves it, so you do not edit the row by hand.

`fleet loop` checks every 60 seconds, or at once on **Check loop**. It reads tracking and the store and runs each action as a background job. Writes go through tracking or the store. Read `/api/issues`, `/api/leases`, `/api/loop` and `/api/accounts`, or the roadmap page.

The loop starts a ready ticket (open, Todo, a milestone, no open blocker, no live lease, no over-ceiling file shared with a live ticket, a free route) on the first free route of its tier. It waits on exact-head CI, sends CI failures and FIX findings to a new coder round, starts reviews on green heads, and lands and cleans up. No free route means wait. `fleet review` refuses a review until task CI is green, and it does not start one for a UI ticket. The loop tab owns the Run and forwards questions, escalations and failed final reports to "Needs a decision". Coders hand back with `fleet done`. Reviewers exit after `fleet verdict`. The picker prefers the account with the fewest live leases; a usage-limit restart holds that account for an hour, so do not start on a held account.

## Two sessions

The orchestrator runs as two sessions, because worker mail and operator requests compete for one context and mail arriving mid-request interrupts the operator's work.

- The mail session is titled `orchestrator` and is the one registered for mail. It answers worker mail as this skill describes. It never messages the operator session. A decision only the operator makes goes as one entry in `.work/handoffs/operator-inbox.md` in the project's main checkout: UTC time, issue, a one-line question, two lines of context with the comment URL, a recommendation, and the forwarded message id. Then it parks the worker with `Waiting on: operator`.
- The operator session is titled `operator`. It is not registered for mail, so Orca does not wake it for workers. It handles the operator's requests and reads the operator inbox only when idle, never in the middle of an operator request. It posts each answer as a `Ruling:` on the issue and removes the entry. The mail session answers the worker from that ruling on its next sweep.
- Each session sweeps on its own cron. The operator session also confirms the mail session's terminal is alive, and restarts it from its brief if it is gone.

## Session

Goal: register this tab and wait for mail, so decisions arrive here. Read a named handoff first. Check `/api/loop` and `/api/status` (no stale sources). If tracking has not reopened a dead loop tab within two minutes, tell the operator. Run `fleet handoff --register-orchestrator` once. Rename this terminal with `orca terminal rename --terminal "$ORCA_TERMINAL_HANDLE" --title orchestrator`, so the wake can find it. Sweep, then wait for Orca to wake you. Do not poll in a sleep loop.

Sweep at start and on every wake. The title must be `orchestrator`. Read mail with `orca orchestration check`. Never `check` the loop's mailbox, because that mailbox is the Run's. Answer "Needs a decision" oldest first, once per forwarded message id.

Reply with `orca orchestration reply --id <forwarded message id> --body <text>`. The loop relays it and removes the item. Say on the issue what you decided and why, so the next session can read it. Answer only what the item asks.

- A worker question: answer when you would recommend it. Ask the operator only for sign-in, a live run on real data, a release or a scope change.
- After three red task CI rounds or three FIX rounds on this tier, the loop stops restarting that count. Inspect, then rule, narrow or split, and post `Ruling:`. The CI hold clears only when line two is `Resets: CI count`. The FIX hold clears only when line two is `Resets: FIX count`, and only when you mean to restart that count, because the loop matches those lines.
- After two failed heads that followed a hard-tier diagnosis, post a `Ruling:` with the direction, or split or narrow. Do not use `Resets: FIX count` on that ruling.
- For an escalation or a failed final report, read the report and any handoff, and check tracking for a recorded outcome or verdict before you retry. Clear a remaining blocker, then restart or reroute if a new session is required.
- For a blocked round, read the reason and the progress. Resolve it, rule, or take it to the operator.
- For a failed landing, read the conflict, the failed checks or the landing error, and the reviewed head. Rule on the fix, or escalate a repository setting or a scope change. Keep the required CI and review gates, so an unreviewed head is not landed.

## Commands

Run these from the project checkout. Use each command's receipt. If a start prints `waiting:` and exits 75, retry later (`fleet/cli/start.py`).

- `fleet start <n>` uses the tier's first free route. `--route` uses only that route. `--host` pins the host. Read fresh `leases` and `round` from `/api/issues?repo=<owner/name>&number=<n>` first. A missing lease is not "no round". Start only when there is no coder lease and `round` is `null`. A leased coder is `fleet restart <n>`. Leave a parked or waiting round with no coder lease to the loop. Hand-start only when the operator asks or the loop cannot (a named model, or a ticket outside the readiness rule). Pass the operator's route as `--route`, or omit it and let the tier decide. Re-queue for the loop or start by hand, never both, because both can launch a coder.
- `fleet restart <n>` replaces the coder with one fresh session from its progress file.
- `fleet reroute <n> --tier <tier>` or `--route <agent/model/effort>` records the new seat and restarts. The top tier only advises; reroute refuses a coder there.
- `fleet release <n> --reason <text> --request <id>` ends the coder, reviewer and advisor, drops the saved round and requeues Todo. Retry with the same `--request`, because a new id is refused while a release is unfinished.
- `fleet cleanup --repo <owner/name> [--branch <name>] [--act]` lists, or removes, worktrees left after a merged ticket's session died.
- Leave `fleet ci rerun <sha> --reason <issue-or-url>` to the coder, for an upstream outage or a recorded flake.
- Leave `fleet close-spawned <n>` to the coder.
- **Check loop** on the roadmap page forces a check.

A card with no lease that is already eligible in Todo belongs to the loop. Any other open card with no lease is repaired so the loop can start it, not so you can. Exclude hand starts and competing edits from before the settlement check until the last write is confirmed. `fleet start` ignores Status and holds while the loop is paused, so keep the card ineligible until that write. If Status is Todo, pause the loop and confirm the replacement is paused and the previous dispatcher has stopped, or keep an intentional hold until Status is not Todo, because a blocker can close or a busy path can clear during the repair. An empty loop report is only the last check. Under that exclusive access, confirm every earlier card write and start has settled. Each Orca start request must have been refused with no worker, or its worker stopped and terminal released. Re-read the card and leases. An unknown outcome or a lease means write nothing.

Write with `POST /api/cards?repo=<owner/name>&number=<n>`. On a Todo card, send `{"field": "status", "value": null}` and confirm it before lifting the hold. With Status not Todo, send `{"field": "agent", "value": null}` unless Agent begins `claim ` (keep a claim so the loop replays it). Send `{"field": "stage", "value": null}` only when Stage is stale or its hold is resolved. Leave other holds. Send `{"field": "status", "value": "Todo"}` last. Confirm the outcome before releasing access and resuming a paused loop, so the loop starts the ticket. If the reply is lost, keep exclusive access and re-read Status, Agent and leases. Todo, a new claim or a lease means the repair is over. If Status is still out of Todo, retry only after the previous write settles and a fresh read confirms no lease or new claim, the card is still open and in the expected repair state, and the required pause or hold still prevents loop starts. Maintain exclusive access through that retry. Closed-ticket leases are the loop's to clear.

Work outside a planned feature becomes a ticket, so it has a lease. Fold a small follow-up into an open related ticket and note it there, so the added scope has a record. If the operator named a model and the loop already started the ticket, `fleet reroute <n> --route <agent/model/effort>`.

## Tickets and planners

Write the body with the `tickets` skill (`Tier:` and `Kind:`, never a model) and publish with `fleet ticket --project <repo> --body-file <file>`. It sets type, milestone, parent, card and blockers. It refuses a missing, empty or repeated required line, or an unknown milestone, before it writes (`fleet/github/tickets.py`). On a partial failure, rerun the printed command with `--issue <n>`, so you do not create a second issue.

`fleet plan start --issue <n>` only when the operator asks, or for red CI below. The planner runs `dev-plan` and publishes with `fleet ticket`.

Clear Strays. An open issue with complete ticket lines is admitted with `fleet ticket --project <repo> --body-file <file> --issue <n>`, the file being `# <issue title>` plus the body. Close any other stray into the ticket that covers it, and name that ticket in a comment.

## Launching Grok by hand

Start hand-launched explorers, investigators, auditors and researchers with `/goal` first. Never use `orca orchestration worker-start` for Grok, because it does not set the goal. Leave Fleet-started sessions to Fleet.

`orca agent launch --agent grok --model grok-4.7 --effort xhigh --surface terminal --worktree <selector> --prompt "/goal <one goal line>"`

Confirm the goal is set before sending the full brief with `orca terminal send --terminal <handle> --text "<brief>" --enter`. Expect no dispatch, `worker_done` or mail. Read the terminal, or the issue comment the brief names. When Grok has no room, use `cursor / grok-4.7-xhigh` and start with the goal line, then "Create this as your goal with your goal tool, update it as you work, and stop only when it is met."

## Red CI

You own release-branch CI. Tracking wakes you once per red run and lists the branch until a green run. Read failed jobs from `/api/runs?repo=…`, group by cause, and find or create one issue per cause. `fleet plan start --issue <n>` when the cause is not already one ticket; otherwise the loop starts it. Link the run in a comment on each issue, so the same failed run is traceable across its causes. Rerunning the same run does not wake you again.

Leave newly red WSL full-suite Bugs to the loop. One wake means the loop filed nothing: the run or host was down, too many files went red, the daily cap was hit, or one SHA disagreed with itself. Read the wake reason, find the shared cause and create or point to one ticket for it. A down host goes to the operator. Do not file per-file tickets by hand.

## Other

Codebase audit: [references/audit.md](references/audit.md). Ticket check: [references/ticket-check.md](references/ticket-check.md).

A ruling you would give again is a rule. Put it in the project's AGENTS.md through a ticket, never in memory, so the next worker does not ask it.

At about 400k context, or when told, use the `handoff` skill to record open decisions, tickets waiting and their next step, operator decisions and new lessons. Then run `fleet handoff --orchestrator --file <path>`. It opens the next orchestrator tab on the machine-configured route with the handoff path and closes this one. Stop when it returns. Do not copy this skill into the file.
