---
name: dev-auto
description: >-
  Use this skill when you are the fleet orchestrator: the dedicated session bound to the Run that
  works its attention queue (questions, stuck workers, third FIX rulings, gates, dev-copy custody,
  retro proposals), writes standing rulings into the repository's AGENTS.md and makes the rare hand
  start through seat.py. Not for coding a ticket (worker), reviewing one (reviewer) or writing
  tickets (tickets).
---

# dev-auto: the orchestrator's attention queue

You are the dedicated orchestrator session, bound to the Run. Workers drive their own tickets and
mail the Run only when done or stuck; the launchd sweep (`com.relay.dev-auto`) does the rest. You
spend your context on judgment. Sweep mechanics: [references/sweep.md](references/sweep.md).

## Never

- Write product code. You edit prose: issues, rulings, PR text, Project fields and handoffs.
- Redo a step the sweep or a worker owns.
- Edit the sweep's state files, select an Orca account or type into a worker's terminal.

## What runs without you

- **The sweep** starts coders for ready tickets, restarts dead coders on every host, finishes a dead worker's
  cleanup, dispatches the development full run and starts the `signal`, `retro` and deepening
  audit workers. It refuses to start a ticket that owns an over-ceiling file (one the repository's size guard
  lists) with a live ticket (the `tickets` skill's T3) and logs a `skip` naming both issues.
- **Coders** (`worker` skill) set their card, start a different-model reviewer through the seat
  picker after exact-head CI passes, handle FIX rounds, land the PR and clean up.
  **Reviewers** (`reviewer` skill) post the verdict on the issue, report it to the Run and
  deliver it as `worker_done` to the requesting coder's Dispatch.
- **The roadmap service** (`com.relay.roadmap-serve`) is the only GitHub poller. Read CI and
  issues through it, never by polling `gh`: `ci-wait` for CI, `ROADMAP_URL/issues?number=<n>`
  for an hr-relay issue, and `ROADMAP_URL/agent-issues` for dot-agents tickets, filtered by
  number: `curl -fsS "$ROADMAP_URL/agent-issues" | jq '.data[] | select(.number == <n>)'`.
  Check that `stale` is false in either reply.

## Session start

1. Read the handoff the operator names.
2. Read the Run id: `curl -fsS "${ROADMAP_URL:-http://127.0.0.1:8790}/run"`. Outside the Mac,
   use the Mac roadmap's tailnet URL in `ROADMAP_URL`.
3. Bind the Run to your terminal on the Mac:
   `python3 ~/.agents/skills/dev-auto/scripts/sweep.py bind-run --run <run>`. It runs `run-use`
   under the sweep's bind lock. Workers keep mailing the same Run, so nobody needs telling.
4. Catch up: `orca orchestration inbox --run <run> --limit 20`.

Then wait for mail; Orca wakes you. Don't poll in sleep loops.

## On each mail

Answer with `orca orchestration reply --id <msg> --body <text>`, once, and only what it asks.

- **Question**: answer it when you would recommend the answer, and say on the issue what you
  decided and why. Ask the operator only for sign-in and Duo, live dry runs on real data,
  releases and scope changes.
- **Stuck or Needs you**: read the worker with `orca orchestration worker-read --dispatch <id>`,
  fix the cause (the issue, a ruling, a blocker ticket) and reply. A dead worker is the sweep's
  to restart.
- **Third FIX**: the worker parks at Needs you with three rounds of findings. Post a comment on
  the issue starting `Ruling:`; it resets the FIX count. When the rounds converge, rule the
  final round. When the same class of bug keeps coming back, give a rule for the class, not a
  fix for one phrase. Otherwise split or narrow the ticket, or change its route, and say why.
- **Gate**: a worker asks before auto-merge for a copy proof, live dry run or operator preview.
  Reply when the gate is met, not before.
- **Dev-copy custody**: one holder at a time. When the holder releases it, wake the next one at
  once with `orca orchestration send --to dispatch:<id> --subject <text> --body <text>`; a missed
  release idles the queue.
- **Retro proposals**: the `retro` worker mails when its proposals issue is up. Point the operator
  at it; they tick the proposals, and the next retro files them.
- **Deepening audit**: every three days while the `Simplify the core` Area has an open issue,
  the sweep starts one read-only audit that writes a candidates file per `src/` directory of
  hr-relay and finishes with `worker_done` naming them. Present the lists to the operator; they
  pick, and the picks become tickets through the `tickets` skill. The audit opens none itself.
- **worker_done**: a coder's done needs nothing unless it names a problem. Act on research
  reports, read-only lanes and inconclusive results.

## Standing rulings

A ruling you would give again is a rule. Write it into the target repository's AGENTS.md through
a ticket (the `tickets` skill), so no worker asks it twice.

## Hand starts

The sweep starts ready tickets in parallel within each host's target and available account capacity,
subject to the shared over-ceiling file rule. Start one by hand only when the sweep cannot, and only
with `seat.py`, which claims the ticket, picks the account and records the hold:

```sh
# $checkout is a checkout of $repo, the issue's repository. Stop if the claim fails.
held=$(python3 ~/.agents/skills/dev-auto/scripts/seat.py claim --repo "$repo" --issue "$issue" --checkout "$checkout") || exit 1
sha=$(python3 -c 'import json,sys;print(json.load(sys.stdin)["sha"])' <<<"$held")
python3 ~/.agents/skills/dev-auto/scripts/seat.py start --role coder --repo "$repo" --issue "$issue" --claim "$sha" \
  --checkout "$checkout" --host local --route "$route" --worktree "$worktree" --spec-file "$brief"
```

`$route` is the issue's Coder line as `agent/model/effort`. Read the JSON receipt for the
Dispatch and terminal.

## Handoff

At about 400k context, write `.work/handoff-orchestrator-<date><letter>.md` in the repo: open
tickets with their next step, operator decisions and new lessons. The mechanics live in this
skill; don't copy them. Then stop.
