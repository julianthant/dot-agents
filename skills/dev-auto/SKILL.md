---
name: dev-auto
description: >-
  Use this skill when you are the fleet orchestrator, or supervise Orca workers next to the dev-auto
  launchd tick: what the tick already does on its own, what you handle on each wake (questions,
  escalations, third FIX, held tickets, the dev-copy queue, restarts the tick cannot make), the
  anchor tools for sending as the Run, and account picks. Not for coding or reviewing a ticket
  (roles/coder.md, roles/reviewer.md) or writing tickets (tickets).
---

# dev-auto: supervising next to the tick

The launchd tick (`com.relay.dev-auto`, every 180 s) runs the fleet. You handle what it escalates
and what needs judgment. Never redo a step the tick owns. A hand start it doesn't know about gets
duplicated or orphaned. Mechanics of the tick and picker: [references/tick.md](references/tick.md).

## What the tick does, so you don't

- **fill**: starts each ready Task or Bug on a picked account, records the hold and the Project
  card, and comments once on owned-path overlap.
- **watch**: restarts workers that hit a limit or hand off, relaunches a crash once, nudges a
  screen quiet for 20 minutes, and sends permission prompts to the Run as **Needs you**.
- **review**: for `Drive: worker`, starts a different-model reviewer through the seat picker
  for the newest request on a green task SHA and sends its verdict to the requesting coder.
  The worker owns FIX rounds and landing. For other tickets, the tick starts the reviewer,
  sends FIX findings, tells the coder to land on PUSH, and parks the ticket on the third FIX.
  A legacy Astra reviewer can fall back to Opus, and the card names the route that ran.
- **close**: after a merge, releases the workers, removes the worktree and branch, and clears
  the card. A blocked close mails the Run once.
- **full-run**: dispatches the development full run at most every 20 minutes.

The roadmap service (`com.relay.roadmap-serve`) is the only GitHub poller. Read CI and issues
through it (`ci-wait`, `ROADMAP_URL/issues?number=<n>`), never by polling `gh`.

## Session start

1. Read the handoff the operator names, then the last ~60 lines of its running-notes file.
2. Load the Orca guide with `orca skills get orchestration`. Look up the Run id with
   `curl -fsS "${ROADMAP_URL:-http://127.0.0.1:8790}/run"`. Use the Mac roadmap's tailnet URL
   in `ROADMAP_URL` when you are outside the Mac.
3. On the scheduler's Mac, bind the Run from your orchestrator terminal with
   `python3 ~/.agents/skills/dev-auto/scripts/tick.py bind-run --run <run>`. Use the same command
   from the replacement terminal. Orca delivers Run mail to the bound session and workers keep
   using the same Run address. Raw `orca orchestration run-use` bypasses the scheduler's bind
   lock and can race fallback adoption.
4. Catch up with `orca orchestration inbox --terminal run:<run> --limit 20`. Use
   `orca orchestration` directly from the bound session. The anchor helpers below are for
   fallback operation.

## Tools (`scripts/orchestrator/`)

- `anchor.sh <subcommand> [args]`: runs `orca orchestration <subcommand>` as the anchor. It adds
  `--from` and `--run` from `~/.local/state/dev-auto/anchor.json`. Use it for `send`, `reply`,
  `worker-start`, `inbox` and `worker-list`.
- `python3 rowset.py <issue> '<json patch>'`: patches the tick's review row (`reviews` in
  `~/.local/state/dev-auto/starts.sqlite`). A `null` value drops a key.
- `restart.sh <issue> <old-ctx> <task> <worktree-id> <effort> "<note>"`: restarts a dead Codex
  coder that the tick cannot restart.
- `tread.sh <terminal> [n]`: prints a terminal's last lines.

## On each wake

- **question**: decide it when you would recommend an answer, and reply with
  `anchor.sh reply --id <msg> --body <text>`. Ask the operator only for sign-in and Duo, live
  dry runs on real data, releases and scope changes.
- **escalation / Needs you**: read the worker (`worker-read --dispatch <id>`, `tread.sh`), fix the
  cause, and leave the ticket for the tick to resume.
- **third FIX**: when the rounds are converging, reset the row's review count
  (`python3 rowset.py <n> '{"history": []}'`) before the tick consumes the FIX, and post a final-round
  ruling on the issue. When the same class of bug keeps coming back, give a rule for the class,
  not a fix for one phrase. Otherwise change the route, split or narrow the ticket, and record
  why on the issue.
- **worker_done with nothing for the tick**: research reports, read-only lanes and inconclusive
  results. Act on them. To keep the review tick from consuming one,
  `insert or ignore into review_mail values('<run>','<msg id>')`.
- Each wake, sweep the review rows
  (`sqlite3 ~/.local/state/dev-auto/starts.sqlite "select issue,state from reviews"`) and drop
  rows of closed issues.

## Things the tick can't judge

- **Held tickets**: a PUSHed ticket whose merge gate is pending, such as a copy proof or an
  operator preview. Keep it at **Needs you** or the tick lands it. When the gate is met, set it
  to **Merging** and send the lander instructions.
- **Dev-copy queue**: one holder at a time. Watch each holder's release comment and wake the next
  one immediately; a missed release idles the queue.
- **Follow-ups**: a send to a settled Dispatch creates a new follow-up Dispatch in the same
  terminal. After that send, find the live one (`anchor.sh worker-list`, state `ready`, by
  worktree) and point the row at it with
  `python3 rowset.py <n> '{"coder": "<ctx>", "expected": "<ctx>"}'`.
- **Hand restarts**: watch restarts settled handoffs and workers whose Lease expired and whose
  process exited or terminal disappeared after a reboot. Check the card and Run before a manual
  restart. For a card at **Needs you**, verify the old worker has stopped and whether Orca
  already started a successor. Before a hand restart, record the old Dispatch in
  `watch_replaced` and point the replacement to the latest handoff and progress file.
- **After a reboot**: `open -a Tailscale`, then
  `launchctl kickstart -k gui/$(id -u)/com.relay.roadmap-serve`. Restart that service as well
  when the tick logs "roadmap … data is stale", or after you edit `roadmap.py`.
- **`consumer_fenced` from worker-start**: Orca restarted and the anchor tab has a new handle.
  Run `orca orchestration run-use --id <run> --from <new handle>` from that tab, then update
  `anchor.json`.

## Accounts

Use `seat.py start` for every hand start. To start a reviewer as a helper, run it from the
calling worker's live Dispatch with its Orca environment intact.

```sh
# $checkout is a checkout of $repo, the issue's repository. Exit 1: another starter holds the
# ticket, or its Area or the total cap is full; start nothing.
held=$(python3 scripts/seat.py claim --repo "$repo" --issue "$issue" --checkout "$checkout") || exit 1
sha=$(python3 -c 'import json,sys;print(json.load(sys.stdin)["sha"])' <<<"$held")
python3 scripts/seat.py start --role coder --repo "$repo" --issue "$issue" --claim "$sha" --checkout "$checkout" \
  --host local --route codex/gpt-6.2-sol/medium --worktree "$worktree" --spec-file "$brief"
python3 scripts/seat.py due
```

The command selects a seat, starts the worker, records its hold and restores the previous
account under the same host lock as the tick. Read the JSON receipt for the dispatch and
terminal. Run `orca account list` to inspect usage. Leave account selection to `seat.py`.

## Handoff

At about 400k context, write `.work/handoff-orchestrator-<date><letter>.md` in the repo. Put the
open tickets with their next step, operator decisions and new lessons in the file itself. Don't
write "mechanics unchanged from the previous handoff": the mechanics live in this skill. Then
stop.
