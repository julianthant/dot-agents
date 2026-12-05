# Fleet sweep

The Mac LaunchAgent `com.relay.dev-auto` runs `sweep.py scheduled` every 180 seconds.
It uses the existing Orca Run and its coordinator. If the coordinator is absent,
a plain shell anchor holds the Run until the orchestrator binds it again.

- **Start.** Read ticket readiness and occupied worktrees, claim a ready ticket,
  and start its coder through `seat.py`. The claim's open-issue check and the start's
  issue lookup use GitHub REST. A lost launch receipt is reconciled
  against the same claim and request. Fleet spec story 18 allows ready tickets
  to run in parallel up to each host's target and available account capacity.
  Worktrees for closed tickets and merged task PRs are excluded from the host
  counts, including those with an agent terminal still present. The `ticket capacity`
  line records each host's active count and target before fill.
  The Project Area groups tickets on the roadmap.
  A ticket that owns an over-ceiling file with a live ticket is skipped, with a
  reason naming the live issue and the file. The over-ceiling files are those
  `source-size-ceilings.json` lists on the ticket's base ref.
- **Goals.** Coder and reviewer briefs start with a `/goal` line followed by the `Role:` line.
  Hand starts through `seat.py start --spec-file` keep the file's own
  leading `/goal` and `Role:` lines and add whichever is missing.
  Orca manages the launch and delivers the wrapped brief. The worker or reviewer skill sets and
  confirms the session goal from the brief before starting the task. A session without a goal
  tool continues without one.
- **Watch.** Use Orca liveness and the execution host's terminal inventory to restart a dead
  coder in its worktree. Ask for operator attention when a retained terminal's liveness
  remains unverifiable for 30 minutes. A confirmed usage limit restarts
  the worker on another available account without using the same-commit restart
  allowance. A second stop at the same commit without a confirmed limit waits
  for operator action. A worker can resume from its handoff and progress file.
  On park, restart or handoff, the sweep writes a plain reason to Project Step
  and preserves a worker's existing operator-action message.
- **Cleanup.** On Mac and WSL, release settled Dispatches and remove their clean
  worktrees when the branch head is confirmed on GitHub. A matching merged PR,
  an ancestor of the published base, or an exact published branch head can supply
  that proof. When the task branch is the only published copy, preserve it.
  The sweep logs each removal. When closing out a ticket's claim and card, it
  records the outcome in Step while the card still tracks a worker.
- **Full run and follow-ups.** Start a signal worker when attempt 1 of an HR Relay
  staging push full run fails. The sweep tracks discovered and pending run IDs
  in `staging-signal.json`. Start the retro worker once a week.
- **Deepening audit.** Every three days while the `Simplify the core` Area has an
  open issue, start one read-only worker on the hr-relay checkout. It writes one
  candidates file per top-level `src/` directory of `origin/development` under
  `deepening/<date>/` in the state directory and opens no tickets. `deepening.json`
  holds the last start.

Coders own their review requests, including those they resume after a restart. The seat picker
uses the coder's Dispatch and admitted claim to validate the request. It allows one live
reviewer per issue and SHA, and can replace a settled reviewer when the issue has no verdict.
The reviewer posts the verdict on the issue and delivers `worker_done` to the coder.

The sweep retains one SQLite database, `starts.sqlite`, for restart receipts and partial cleanup.
The seat picker also uses it to record coder models observed at green review requests. The roadmap shows workers from Project Agent, Agent state
and Step. Workers update Agent state and Step when their values change. Workers and reviewers
read fresh issue, PR, comments and CI data through the roadmap. The roadmap displays
`Needs you` as `Waiting for the operator` and keeps the
Project option names for sweep decisions. Fixing a ticket's own CI failure shows
at Code. A coder's `Waiting on: issue:<n>` progress note becomes `Waiting on #<n>`
in Step and keeps the row waiting at Task CI. The scheduler keeps its existing
lock, log and roadmap status paths.

## Reinstall after merge

On the Mac, the orchestrator unloads the existing LaunchAgent and reinstalls it
from the merged checkout. Keep its Run, anchor, checkout arguments and account
configuration. Use the same label and interval.

```sh
python3 skills/dev-auto/scripts/install_sweep.py --run <run> --anchor <anchor> \
  --repo-path <first-checkout> --repo-path <second-checkout>
```

Look for the first `sweep end` line with an empty `errors` array in the existing
`tick.log` and post that line on the cutover issue.
