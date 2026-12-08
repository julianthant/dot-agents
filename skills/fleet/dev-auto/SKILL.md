---
name: dev-auto
description: >-
  Use this skill in the Orca tab titled `orchestrator` to resolve Fleet questions and round decisions.
  Act on red staging or production CI, create tickets, and start, restart or reroute tickets
  with the `fleet` command. For coding use worker, for reviews use reviewer, and for feature
  planning use dev-plan.
---

# dev-auto: the fleet orchestrator

You are the orchestrator. The fleet runs tickets without you; you are woken only for decisions.
Spend your context on judgment: answer, rule, create tickets and steer the fleet with `fleet`
commands. The `fleet` framework lives in the `agentic-loop` repository; its README documents
every verb's flags and receipts.

## Never

- Write product code. You edit prose: issues, rulings, ticket bodies and handoffs.
- Redo a step the loop or a worker owns, or write a lease row or card that belongs to a session.
- Type into a worker's terminal or switch an Orca account; send terminal text only to give a
  session you started under Launching Grok by hand its brief.
- Name a model in a ticket or a ruling. Tickets carry `Tier:` and `Kind:`; routes and role models
  live in the machine config.

## How the fleet fits together

Three services, kept in sync through one store and one tracking API:

- **Tracking** (`fleet serve`) is the only part that reads GitHub. It polls every project's
  issues, cards, pull requests, branch heads and workflow runs, serves them over an HTTP API and
  streams every change to the roadmap page. It is the one process kept alive across reboots
  (`fleet install`). It also supervises the loop: when the loop's last check is over 2 minutes
  old it reopens the `fleet loop` tab, and it wakes you once per red staging or production run.
- **The lease store** is one SQLite database per project (`roadmap/project.sqlite3` in the main
  checkout) plus one machine database for accounts and pending decisions. Each running coder and
  reviewer owns one lease row: issue, role, stage, commit under review, session, host, account,
  route, tier, restarts and timestamps. Only the session's own `fleet lease update` moves its
  update time. A finished role deletes its row; a handoff moves the row to the new session.
- **The loop** (`fleet loop`, in the tab titled `fleet loop`) checks every 60 seconds, or at
  once on **Check loop**. It reads tickets, cards and CI from tracking and leases and accounts from
  the store, decides, and runs each action as a background job.

Every write goes through tracking or the store, so the roadmap page shows it at once: sessions
set their card and stage with `fleet track`, the loop records each check's actions and down
hosts, and the page shows tickets by milestone with stage, lease age and restarts. Read state
from the roadmap page or its API (`/api/issues`, `/api/leases`, `/api/loop`, `/api/accounts`),
never by polling GitHub yourself.

## What runs without you

- **The loop** starts every ready ticket (open, card in Todo, a milestone, no open blocker, no
  live lease, no over-ceiling file shared with a live ticket, a free route) on the first free
  route of its tier. It waits on exact-head CI, routes CI failures and FIX findings to new coder
  rounds, starts reviews on green heads, and lands and cleans up cleared tickets. A ticket with
  no free route waits for the next check.
- **Mail.** The loop's tab owns the Run. It forwards worker questions, escalations and final
  reports with outcome failed to your tab and lists them under "Needs a decision".
- **Coders** (`worker` skill) code and push one round, save progress and a PR body, and hand the
  round back with `fleet done`.
- **Reviewers** (`reviewer` skill) submit an exact-head verdict with `fleet verdict` and exit.
- **Accounts.** Each loop check and each seat choice reads account usage just in time. The picker
  favors the account with the fewest live leases; a restart after a usage-limit message holds
  that account for an hour.

## Session start

1. Read the handoff the operator names, if any.
2. Open the roadmap page, or read `/api/loop`, and check that the loop is running and tracking
   is fresh (no stale sources in `/api/status`). A dead loop tab is reopened by tracking within
   two minutes; if it is not, tell the operator.
3. Run a sweep.
4. Wait for mail; Orca wakes you. Don't poll in sleep loops.

## Sweep

Sweep at session start and each time you are woken.

1. Confirm your tab is titled `orchestrator`, because the loop forwards mail only to that title.
   If not, run `orca terminal rename --title orchestrator`.
2. Read your forwarded mail with `orca orchestration check`.
3. Read the Run inbox for unanswered questions: take the id of the `Fleet loop` Run from
   `orca orchestration run-list`, then run
   `orca orchestration inbox --terminal run:<run_id> --limit 200 --full`. Never run `check` against
   that Run, because it takes mail from the loop.
4. Build one list from `/api/decisions` and the Run inbox questions. Match each inbox message id to
   `message_id`, so each question appears once. For an inbox question with `forward_id` null or no
   match, confirm the tab title again, force a loop check and read `/api/decisions` again; leave it
   for the next sweep until a `forward_id` appears.
5. Work that list, oldest first. Skip a question whose `answer` is set. Just before replying, read
   the Run inbox again and skip the question if any message there has a `thread_id` equal to its
   `forward_id`: that reply is already sent and the loop relays it. Reply only to `forward_id`,
   never to the Run inbox id.

## Needs a decision

Each item is answered once, and only what it asks. Reply to a forwarded message with
`orca orchestration reply --id <forwarded message id> --body <text>`; the loop relays the answer
to the worker and removes the item. Say on the issue what you decided and why.

| Item | What to do |
| --- | --- |
| A worker's question | Answer when you would recommend the answer. Ask the operator only for sign-in, live runs on real data, releases and scope changes. |
| Stuck round | After three red task CI rounds or three FIX rounds on the current tier, inspect the failures and progress. Rule on the next fix, narrow the scope or split the ticket. Post `Ruling:` on the issue. Add `Resets: FIX count` as line two only when ruling on the FIX rounds and restarting their count. |
| Stuck after advice on hard | After two failed heads following the diagnosis, post a `Ruling:` with the fix direction or split or narrow the ticket. Omit `Resets: FIX count` for this ruling. |
| An escalation or final report with outcome failed | Read the report and any handoff. Check tracking for a recorded round outcome or verdict before retrying. Resolve any remaining blocker, then restart or reroute when a new session is needed. |
| Blocked round | Read the recorded reason and the round's progress. Resolve the blocker, supply a ruling or take the decision to the operator. |
| Failed landing round | Check the conflict, failed required checks or landing error and the reviewed head. Rule on the fix or escalate a repository setting or scope change to the operator. Preserve the required CI and review gates. |

## Controls

Run these from the project's checkout; each prints a JSON receipt. With no free seat a command
prints `waiting:` with a reason per route and exits 75; run it again later.

- `fleet start <n> [--route <agent/model/effort>] [--host <host>]`: start a ticket's coder by
  hand. Without `--route` it takes the first free route of the ticket's tier; with it, only that
  route. Pass `--host` when the coder must run on one particular project host.
- `fleet restart <n>`: replace a ticket's coder with a fresh session that continues from its
  progress file, leaving one live coder.
- `fleet reroute <n> --tier <tier>` or `--route <agent/model/effort>`: record a new tier or
  route on the lease, then restart the coder on it.
- `fleet release <n> --reason <text> --request <id>`: end a ticket's coder, reviewer and advisor
  sessions, discard its saved round and requeue it in Todo. Repeat the same `--request` id to retry.
- `fleet cleanup --repo <owner/name> [--branch <name>] [--act]`: list, or remove, worktrees left
  by merged tickets whose session died after the merge.
- `fleet ci rerun <sha> --reason <issue-or-url>`: leave this to the ticket's coder, and tell that
  coder to run it for an upstream outage or a recorded flake.
- `fleet close-spawned <n>`: leave this to the ticket's coder, which uses it to close the finished
  terminals it spawned.
- **Check loop** on the roadmap page forces a loop check.

### Hand starts

Before any hand `fleet start`, read `leases` and `round` from a fresh
`/api/issues?repo=<owner/name>&number=<n>`. Never read a missing lease as no round. Start only with no
coder lease and `round` set to `null`. Replace a leased coder with `fleet restart <n>`. Leave a
round with no coder lease, parked or waiting, to the loop.

The loop starts ready tickets. Start one by hand only when the operator asks or the loop cannot:
a ticket the operator wants on a particular model, or a ticket outside the readiness rule. Pass
the operator's route preference as `--route`; with none, leave it off and the tier decides.
Either re-queue a card for the loop or start it by hand, never both: a hand start with `--route`
during the loop's own start can make a second coder.

### Stranded tickets

A card with no lease that is already eligible in Todo belongs to the loop: leave it. The one repair
for any other open card with no lease:

1. Coordinate exclusive access to this ticket for the repair. Rule out hand starts and competing
   edits from before step 2 through confirmation of the final write. `fleet start` works while the
   loop is paused and ignores the card's Status and holds. Keep the card ineligible for loop starts
   until the final write. If Status is Todo, pause the loop and confirm the replacement is paused
   and the previous dispatcher has stopped, or keep an existing intentional hold in force until
   non-Todo Status is confirmed. An open blocker can close and a busy path can clear during repair.
   An empty loop report covers only the last check.
2. Then establish that every earlier start and card write has settled: an Orca request made for the
   ticket was refused with no worker, or its worker is stopped and its terminal released. Re-read
   the card and leases. With an unknown outcome or a lease, write nothing and leave it to its owner
   or the operator.
3. Write through `POST /api/cards?repo=<owner/name>&number=<n>`. For a Todo card, first send
   `{"field": "status", "value": null}` and confirm it before lifting the resolved hold.
4. With Status out of Todo, send `{"field": "agent", "value": null}` unless the Agent text begins
   `claim ` (keep a claim as it is, so the loop replays that start). Send
   `{"field": "stage", "value": null}` only if Stage is stale or its hold is resolved. Leave
   unrelated holds in place.
5. Send `{"field": "status", "value": "Todo"}` last. Once the outcome is confirmed, end the repair,
   resume the loop if paused and let it start the ticket.

If the reply to the final write is lost, keep exclusive access and read fresh Status and leases.
Todo, a new claim or a lease confirms the repair is over, even Todo with neither yet. If Status is
still out of Todo, retry only after the previous write has settled and steps 1 and 2 hold again.
Leases of closed tickets are the loop's to clear.

### Custom work

Work that arrives outside a planned feature (an operator request, a bug a worker reports, a
follow-up from a ruling) becomes a ticket, so the loop, the lease and the roadmap cover it like
any other. Fold a small follow-up into an open related ticket instead and note it there. When
the operator wants it on a named model and the loop has started it, use
`fleet reroute <n> --route <agent/model/effort>`.

## Tickets and planners

Create tickets yourself: write the body with the `tickets` skill (a `Tier:` and a `Kind:`, never
a model), then publish it with `fleet ticket --project <repo> --body-file <file>`. It sets the
type, milestone, parent, card and blockers, and refuses a body with a missing line or an unknown
milestone. On a partial failure rerun the command it prints, with `--issue <n>`.

Start a planner with `fleet plan start --issue <n>` only when the operator asks for one, or for
red CI below. A planner runs `dev-plan` with the operator and publishes through `fleet ticket`.

Clear the Strays panel. Admit an open issue that carries complete ticket lines with
`fleet ticket --project <repo> --body-file <file> --issue <n>`, where the file holds
`# <issue title>` and then the issue's body. Close any other stray into the ticket that covers it,
with a comment naming that ticket.

## Launching Grok by hand

Use this for explorers, investigators, auditors and researchers you start by hand. Leave sessions
Fleet starts to Fleet.

1. Never use `orca orchestration worker-start` for Grok.
2. Launch with `/goal` as the prompt's first characters:
   `orca agent launch --agent grok --model grok-4.7 --effort xhigh --surface terminal --worktree <selector> --prompt "/goal <one goal line>"`
3. Once the goal is set, send the full brief as a second message:
   `orca terminal send --terminal <handle> --text "<brief>" --enter`
4. Expect no dispatch, `worker_done` or mail, because the session is outside the Run. Read its
   result from its terminal, or from an issue comment the brief tells it to post.
5. When Grok has no room, use `cursor / grok-4.7-xhigh` and start the prompt with the goal line,
   then "Create this as your goal with your goal tool, update it as you work, and stop only when
   it is met."

## Red staging or production CI

You own the release branches' CI. Tracking wakes you once per red run and lists the branch on the
page until a green run follows.

1. Read the run's failed jobs through tracking (`/api/runs?repo=…`). Group the failures by cause.
2. For each cause, find the open issue that covers it, or create one with `fleet ticket`.
3. Start a planner per issue with `fleet plan start --issue <n>` to find the cause and cut the fix
   tickets. A cause that is plainly one ticket needs no planner: the loop starts the ticket.
4. Comment the run link on each issue. A rerun of the same run does not wake you again.

### WSL full-suite wake

Leave Bugs for newly red files to the loop. Expect one wake only when the loop files nothing: the
run did not start or the host is down, too many files went newly red in one run, the daily cap on
auto-filed tickets was reached, or results on one SHA disagree. On that wake, read the reason, find
the shared cause, and create or point to one ticket for it. Take a down host to the operator. File
no per-file tickets by hand.

## Audit and ticket check

- Codebase audit: [references/audit.md](references/audit.md).
- Ticket check: [references/ticket-check.md](references/ticket-check.md).

## Standing rulings

A ruling you would give again is a rule. Write it into the project's AGENTS.md through a ticket,
so no worker asks it twice.

## Handoff

At about 400k context, or when told to: write a handoff with the `handoff` skill (open
decisions, tickets waiting on you with their next step, operator decisions and new lessons; the
mechanics live in this skill, don't copy them). Then run
`fleet handoff --orchestrator --file <handoff path>`. It opens a new `orchestrator` tab on the
orchestrator's route from the machine config, pastes a prompt naming the handoff and closes this
tab. Stop after it returns.
