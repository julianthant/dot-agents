# Tick and picker reference

How `seat.py` and the launchd `tick.py` behave. The orchestrator workflow is in `../SKILL.md`.

## Account picker

Use `seat.py start` for hand starts. It launches as the caller, so a worker
starting a reviewer helper runs it from its live Dispatch with the Orca
environment intact. Fill, review and watch use the same start function.

```sh
python3 scripts/seat.py claim --issue 123 --repo hr-relay --checkout /path/to/checkout
python3 scripts/seat.py start --role coder --issue 123 --claim <sha> --checkout /path/to/checkout --host local \
  --route codex/gpt-6.2-sol/medium --worktree path:/path/to/worktree --spec-file brief.md
python3 scripts/seat.py due --host local
```

`claim` is the only admission point for a start. It reads every claim on both
repositories whose issue is still open and refuses when one shares the ticket's
Project Area or `total_target_tickets` (top level of `accounts.toml`, default
10) claims are live. It then pushes the claim to the issue's repository and
checks again with its own claim published; a starter that now sees a conflict
deletes its claim and refuses. `claim` prints the claim's ref, SHA and request
id, and exits 1 when another starter holds the ticket or admission refuses it.
A coder start appends `Claim: julianthant/<repo> refs/claims/<n> <sha>` to the
brief and starts with the claim's request id. With `--task` it starts only if
that Task's brief already names the claim; `--retry-request` must be the
claim's request, and `--retry-of` starts a new attempt keyed by the claim and
the replaced Dispatch.

Each start locks `~/.local/state/dev-auto/seat-<host>.lock` on the Mac, even
for a paired host. It prunes dead holds on the target host, reads usage, applies
the plan limits and usage handoffs, selects the account, starts the worker,
records its hold, and restores the previously active account before unlocking.
The watch retries pending restores on the Mac and remote hosts. A start also
replays any pending restore for its host before selecting a seat. WSL account
selection runs on WSL through a remote terminal.

Use the same `DEV_AUTO_ACCOUNTS` file across callers. The shared `holds.json`
and `usage-handoffs.json` files live beside it. The picker reads accounts in
configuration order, with each plan's `prefer_models` first, and applies
`limits.toml` to the newest reading for each window. For Codex it uses Orca's
per-account reading. A recorded usage handoff blocks starts through the
affected window's reset even when the reading lags. Grok and Cursor keep their
signed-in accounts and use the configured local Mac slots. Grok also needs a
weekly usage reading below 85%.

Antigravity uses the current `agy` login on each host with a three-session
cap across models. It can start a model listed by that login and takes its
effort from the model ID.

The picker tries the issue's named route first, then the role's chain from
`limits.toml`. Tier chooses the UI coder and hard reviewer chains. A
`wait` entry ends a chain. The picker records each coder model and skips
reviewer choices that reuse any of them. The named multi-step UI advisor
pairing can reuse Sonnet while every recorded coder model is Sonnet. A
usage handoff uses the same chain, with account preference limited to the
previous route.

When a fallback starts, the Agent field and issue comment name the route
that ran. The receipt contains the account label, route, dispatch and
terminal. Use `--repo dot-agents` for hand starts on dot-agents issues.
If a host has ticket capacity and every route is unavailable, the picker
leaves the card stage in place.
It records one wait comment and sends one mail to the Run after 60 minutes
of waiting. The tick retries on each pass. A hand start exits 1 and prints
the seat reasons to stderr.
`due` lists live workers at their plan's handoff threshold and exits 0 when
any are due.

## Fill and startup recovery

Run `python3 scripts/tick.py fill --repo-path <checkout> --dry-run` to see the plan.
A routed Task or Bug is ready when its branch and seat are available and its
card is ready. It starts when its claim is admitted: no live claim on either
repository shares its Project Area, and fewer than `total_target_tickets`
claims are live (see Account picker). A claim stays live until its issue
closes or the claim is deleted.
Fill posts one comment on a newly started ticket if its owned
paths overlap live work. The comment names the live tickets and their
overlapping paths. The PR that merges second resolves any conflict.
A real tick fetches the selected issue's base and verifies the new checkout's
commit.

A ticket with `Branch: none` and
`Reviewer: none` starts once from a detached local checkout pinned to
`origin/development`. The brief limits the worker to read-only work and
sends its `worker_done` report to the owning Run for the orchestrator to
act on. The review tick skips it. The detached checkout stays available
for inspecting findings and can be removed after the report is handled.

Before any start, fill claims the ticket through the same admission: it pushes
a new parentless commit to `refs/claims/<issue>` on the issue's repository
(hr-relay for every fill ticket, whichever repository its code is in) without
force. The commit message holds the repository, issue, Area, the time, a
nonce, the starter (`tick`, its Run and host) and a request id. A rejected push means another starter holds the
ticket, so fill starts, writes and sends nothing for it. After the push, fill
reads the ref back and starts only on its own claim. Hand starts claim too:
`seat.py start --role coder` refuses without `--claim <sha>` of a claim it
reads on `--checkout`'s origin (see Account picker). `git ls-remote
https://github.com/julianthant/<repo>.git 'refs/claims/*'` lists the claims; a
claimed ticket never fills again until its claim is deleted.

The claim's request id makes every start repeatable. Fill creates the Orca
Task with a request derived from it and passes the claim's request to
worker-start as `--retry-request`. `seat-requests.json` beside `holds.json`
records the account and route before Orca is called and the receipt after.
On an uncertain response fill keeps the claim. The next fill from the same
Run resumes each of its own claims whose card has no Agent yet: it finds the
worktree, replays the Task and the start (Orca returns the first worker
instead of starting a second, on the account the first attempt used), checks
the Dispatch's Run, Task and worktree, and records the hold and Project
fields. A claim from another Run is reported as pending there, and its
recorded seat stays held. A preparation error or an explicit no-effects
refusal releases the claim, unless an earlier attempt of the same claim already
sent worker-start: that resumed start keeps its claim, Task and worktree until
it is reconciled. A preparation error also cancels the Task and
removes a worktree fill created, and the error names the worktree (and the
Task, if the cancel failed). Inspect any prepared worktree before reusing or
removing it. After inspecting a stuck start and confirming a replacement
would be safe, run `python3 scripts/tick.py fill --release <issue> --repo-path <checkout>`
to delete just that ticket's claim. Release exits without launching anything.

For Codex workers, fill sets `notice.hide_rate_limit_model_nudge = true` in
the new worktree's project config and adds `.codex/` once to the clone's shared
`info/exclude` (`git rev-parse --git-path info/exclude` resolves to the common git
directory), so normal staging leaves untracked `.codex/` settings out in the main
checkout and every worktree of that clone; Git still permits force-adding them. Codex applies project settings in trusted
workspaces. The installed 0.171.0 TUI reads this preference before showing its
model-switch menu. Startup hook consent depends on the hooks' trust state.
An operator reviews new or changed hooks. [Model nudge](https://github.com/openai/codex/blob/rust-v0.171.0/codex-rs/tui/src/chatwidget/rate_limits.rs#L475-L480) · [Hook review](https://github.com/openai/codex/blob/rust-v0.171.0/codex-rs/tui/src/startup_hooks_review.rs#L283-L293)

If a startup prompt appears, fill forwards the observed prompt to the owning
Run once (the send's request id is derived from the claim and the prompt),
sets the Project's Agent state to **Needs you**, and keeps the hold and
claim. After the operator answers in the worker pane, the next real tick
checks that same Dispatch before recording Coding.

Grok startup also needs an observed turn or assistant activity in its exact
Orca transcript. If Orca only accepted the input, fill marks **Needs you**
on the same claim and asks the Run to inspect the worker. The next
tick checks that Dispatch again.

## Issue snapshot

Every tick verb reads open issues from one snapshot,
`~/.local/state/dev-auto/issues.json`, refetched at most once a minute. A
Project write the tick makes is copied straight into the snapshot (a failed
write, or one on a card, open or closed, or field the snapshot cannot place,
marks it stale),
and fill's check right before a start always refetches. Closed issues (the
newest 400) are read in full every ten minutes and only the recently updated
ones in between.

`python3 scripts/roadmap.py > data.json` renders the roadmap from the same snapshot;
for each open Task and Bug it adds `ready` and `holdReason` from the same
read-only plan used by fill. Readiness is computed per checkout for the next
fill of `~/Projects/hr-relay` or `~/.agents`.
The roadmap page in `skills/dev-auto/roadmap-app/` polls this JSON. From that
folder on the Mac, run `pnpm install && pnpm run publish` to deploy the page
to `~/.orca/bots/subaru-2/roadmap/`.
`com.relay.roadmap-serve` keeps `scripts/github_poller.py` running; it is the one
GitHub poller the roadmap, tick and `ci-wait` read (cadence: the interval constants at the
top of the script). It polls issues (`since=`), PRs and workflow runs with `If-None-Match` and keeps the ETags in
`roadmap.json` beside the snapshot; a 304 costs no quota. The issue poll's
`since=` moves every ten minutes with a minute of overlap, and a change is a
different set of (number, `updated_at`) after it. A changed issue refetches
the snapshot (a refused refetch stays owed to the next run), any change
rebuilds the release pipeline, and both
otherwise refresh once a minute, which also catches Project edits made outside
the tick (they do not change an issue's `updated_at`). The Project's id and its field and
option ids are cached in `project.json` beside it (`gh project field-list`
costs about 100 GraphQL points); an unknown field or option refetches them, and
a failed Project edit drops the cache.

## Watch

Run `python3 scripts/tick.py watch` from the coordinating Run (or pass its launchd
`--anchor` and `--run`). Watch checks the current attempts on the Mac and paired hosts and
logs one `watch` line:

- The Project 5 **Lease** is a Unix timestamp. The worker refreshes it after each progress
  update and `ci-wait <sha-or-branch> --issue <n>` refreshes it every 10 minutes. A new card with a blank Lease
  gets 30 minutes from the first observation. A replacement gets at least 30 minutes from launch.
- An account due for handoff on any host, or a near-limit screen, gets one handoff request.
  A worker that has settled on a **Handed off** card can be restarted immediately. A confirmed
  limit screen also rotates the account through the seat picker.
- After 30 minutes without a lease refresh, an exited worker can be restarted. For an
  unverifiable worker, the watch first checks a complete terminal list on the execution host.
  A missing terminal allows a restart. A terminal still listed sends the card to **Needs you**
  and sends the Run one message.
- An expired lease on a live worker sends one nudge. If another 30 minutes pass without renewal,
  or the renewed lease later expires, the watch sets **Needs you**.
- Restarts use the same host and worktree through the seat picker. The replacement reads the
  newest handoff and `.work/progress-<issue>.md`. Orca retries the failed Task when it can and
  uses a new Task when the preceding attempt cannot be retried. A second stop at the same
  branch head sets **Needs you** and posts one issue comment.
- The limited account comes from the worker's hold, remembered while it runs.
  With none recorded, the watch stops nothing and escalates to the Run.
- The card shows **Handed off** until the replacement starts; with no seat it
  stays there and each tick retries.
- A permission prompt goes to the Run and the card goes to **Needs you**.

The watch never types into a pane or answers a menu. A restart whose
`worker-start` response was lost is never repeated. The next tick adopts the
successor by checking the Task, Dispatch, host and worktree in the same Run,
and resends the retry's resume note until Orca returns a receipt.
Otherwise it escalates: inspect the Run, then delete that terminal's row from
the `watch` table in `starts.sqlite`. A failed worker of a **Merging** ticket
is still current when the review state names its Dispatch.

### Worker-driven review

On a `Drive: worker` ticket, the sweep uses the latest `Review request: <sha>` posted after
the latest verdict. It checks task CI on that exact branch head and comments once per request
if the SHA is not green. For a green request, the seat picker excludes the coder's current
and recorded models. A live reviewer for the SHA blocks another start. The sweep records
the request before launch so an uncertain receipt cannot start a second reviewer.

The reviewer posts its verdict on the issue and reports it to the Run as `worker_done`.
The sweep reads the Run inbox without marking mail read and relays only the matching
reviewer's verdict and SHA to the requesting Dispatch. If the relay receipt is lost, the
worker can recover the verdict from the issue comment. The worker owns FIX rounds and landing.
The sweep uses no legacy review row for this path.

### Legacy review

A `codex / gpt-6.2-astra` Reviewer line with no Astra seat starts the
reviewer as `claude / claude-opus-5-5 / medium` on a picked Claude account,
unless the coder ran Opus. The review row's hold and reviewer and the card
name the route that ran. An explicit Opus Reviewer line stays Opus.

The review tick moves a ticket to **Needs you** on an invalid verdict or a
reviewer's failed `worker_done` (unless watch is restarting it from a
handoff). It logs an unconfirmed review reservation as **Needs you** for that
ticket and continues with the rest. A newer coder report can supersede an old
reservation when its Dispatch traces back to the coder and no matching
reviewer Task exists. A PUSH whose branch head moved or whose task CI is not green
goes back to the coder with that reason. Third-FIX mail goes to the Run as `status`.

### Close

For `Drive: worker` tickets, the worker keeps its claim through merge and owns cleanup.
The local sweep starts cleanup only for a closed ticket with a verified task worktree whose workers
have exited or already relinquished their terminals. A live worker or incomplete liveness evidence
leaves the worktree, branch, claim and card alone. The sweep can retry a cleanup it recorded before
worktree removal.

Both paths check that the worktree HEAD is the merged PR head, the worktree is clean and any
remaining remote task branch points to that same SHA. Branch and claim deletions use Git leases
pinned to the verified PR head and the claim SHA in the worker brief, respectively. The sweep
records `Close finished by sweep` once for a recovered worker-driven close. It clears Agent and
Agent state once cleanup succeeds. Legacy tickets still use tick-driven close.

A blocked close sends `status` to the Run and logs its reason and retry command once per blocked
state.

## launchd cutover

The launchd Run is local to this machine.

Pause manual fleet ticks and starts. Keep the coordinating Run and its live
workers in place. Use a plain shell outside the worker sessions to create a
shell anchor in a long-lived worktree, then bind it to the existing Run.

```sh
orca terminal create --worktree path:<main-checkout> --title "dev-auto supervisor" --json
orca orchestration run-use --id <existing-run> --from <anchor> --json
python3 scripts/install_tick.py --run <existing-run> --anchor <anchor> \
  --repo-path <hr-relay-root> --repo-path <dot-agents-root>
```

Run the installer from a checkout that will stay on disk. When trialing from
a worktree, set `DEV_AUTO_ACCOUNTS` to the fleet's existing `accounts.toml`
so launchd uses the holds beside it. The installer validates the anchor and
installs `com.relay.dev-auto` in the current user's GUI domain.
launchd starts the job at load and every 180 seconds (`StartInterval` in
`com.relay.dev-auto.plist`). Each invocation holds the
same lock as the standalone commands and runs watch, review, close and fill
against the existing Run and local state. After those, a `full-run` step runs
`gh workflow run development.yml --ref development` in julianthant/hr-relay at
most once every 20 minutes (stamp in `~/.local/state/dev-auto/full-run.json`),
and skips while a full run is queued or running, because GitHub never fires
that schedule. The workflow's decide job judges whether CI is idle and the head
untested. The tick dispatches nothing else: staging, production and release
workflows stay operator-only. Existing dispatches keep their hold
records and Project cards. The tick saves its anchor for this Run in
`~/.local/state/dev-auto/anchor.json`. If the anchor closes, the tick checks
the Run's owner and the live terminal inventory, then opens a replacement in the
first configured checkout and binds it to the same Run. If another live terminal
owns the Run, the tick reports that and stops before any fleet action.

The full-run step adds the run id `gh workflow run` prints to the stamp's
`pending` list. A `signal` step before it reads attempt 1 of each pending run
straight from GitHub (`gh api repos/<repo>/actions/runs/<id>/attempts/1`), so a
manual rerun under the same id changes nothing. Once that attempt has concluded
`failure`, the tick starts one research worker on the `loop_worker` chain in the
first configured checkout, with the `signal` skill, the run id and the attempt,
and drops the run from the list; a green or cancelled attempt is dropped with no
worker. Each pending run is handled on its own: a lookup or start error is logged, the
run stays pending and later runs still proceed. Before starting, the tick saves
the run as `starting` and names the Task `signal <run> attempt 1`. A start with no
clean receipt is never repeated blindly: the next sweep looks that title up in
`task-list` and treats a match as started.

A `retro` step after the full-run step starts one research worker a week on the
`loop_worker` chain in the first configured checkout, with the `retro` skill, and
names the Task `retro <date>`. Its stamp is `~/.local/state/dev-auto/retro.json`.
The account config and the supervisor are read first, and a failure there fails only
this phase and leaves the stamp, so the next sweep retries. The stamp is written just
before the start: a seat or Orca refusal restores it, while a start with no clean
receipt keeps it, so the tick waits a week rather than risk a second retro worker. The
worker records its proposals issue in the same stamp, and the next brief names that
issue, so only it supplies the operator's ticks.

Disable automatic starts with one command. This persists across logins and
unloads the running job.

```sh
launchctl disable "gui/$(id -u)/com.relay.dev-auto" && launchctl bootout "gui/$(id -u)/com.relay.dev-auto"
```

Use `~/.local/state/dev-auto/tick.log` to capture the two-hour run. Its UTC
start and end records show the observed cadence. Record the issue number
from the automatic start, its merged PR, and the original dispatches that
finished during the run. Keep local paths, terminal handles, account data
and raw CLI diagnostics out of the PR log excerpt.

Each roadmap render reads `tick.lastRun` and `tick.errors` from the latest
finished invocation. `tick` is `null` before the first run. An error lists
its phase and exception type. The matching local `tick.log` entry has the
CLI diagnostic.

## WSL accounts and fill placement

Keep one `[[account]]` row per managed login in the private, untracked
`accounts.toml`, in picker preference order within each plan. Get the ID from
`orca account list --json` **on WSL**. Disabled rows stay in the file.

```toml
[[account]]
host = "Juzzark-WSL"
agent = "codex"
id = "<WSL Orca account ID>"
label = "wsl-codex-1"
plan = "plus"
enabled = true
```

Set `local_target_tickets` at the top level and `target_tickets` in
`[hosts.Juzzark-WSL]`. A missing or zero remote target disables overflow.
For hr-relay, fill counts distinct live agent worktrees on task branches
and its pending claims, tries the Mac first, then uses the registered hr-relay
checkout on WSL. Dry-run output includes the selected host. The Task and
Run stay on the coordinator. Account selection, Git preparation, worker
settings, terminal reads and holds belong to the execution host.

Orca's account commands operate on the machine running the CLI. The picker
reads active and inactive WSL windows through a short-lived WSL terminal and
closes it after the read. Use the picker's returned selection command so the
account switch runs on that host.
