# Fleet cutover

Fleet serves both project boards from one Mac. Its tracking service runs under launchd
and opens the `fleet loop` tab in Orca. Each project keeps its lease database and
ticket handoffs in the ignored `roadmap/` directory. Dot-agents uses the Tests workflow
for task PRs and main pushes, and has one integration branch, `main`.

## What was done

The switch ran on 2026-12-05 with no ticket session live on any host.

1. The legacy accounts and limits files were copied to the Fleet machine configuration
   directory and to a private backup directory, together with both installed legacy
   plists and the skills revision (`8caacfd`). The originals stay where they were and are
   byte-identical to the preserved copies. They stay until the next ticket removes the
   old code.
2. The private `config.toml` ([schema][config]) carries the enabled Claude and Codex accounts of the Mac
   and of the paired WSL host with their legacy per-account session caps and the one
   Opus override, `local_host = "mac"`, the WSL host's Orca environment under `[hosts]`,
   and `[loop] paused = true`. The second Mac and the cursor, grok and antigravity rows
   were not carried over. `fleet accounts check` read every configured account.
3. `com.relay.dev-auto` was unloaded first, then `com.relay.roadmap-serve`. The skills
   checkout was fast-forwarded to the merged Fleet skills, and the canonical HR Relay
   checkout to its merged `fleet.toml`.
4. Fleet runs from its own checkout of [agentic-loop][install]. `fleet install` wrote
   `agentic-loop.fleet-serve` for both project roots. The service binds beyond loopback
   with an API token so the WSL host can reach it over the private network, so every
   Fleet client needs `FLEET_API_TOKEN`; shells load it from a private file in the
   machine configuration directory. `/api/projects` lists both projects, `/api/loop`
   shows fresh checks and the `fleet loop` tab is open.
5. The orchestrator previewed the roadmap page for the operator and approved it. The
   page runs as a Vite dev server in an Orca tab with a private proxy config that adds
   the token.
6. Mac canary: dot-agents #189 was published with `fleet ticket`, started with
   `fleet start` on Sonnet and merged as PR #190. Its lease row was created in stage
   Coding, updated through CI running and Merging, and deleted at finish; the card went
   to Done and the worktree was removed.
7. WSL canary: hr-relay #2250 was started on the WSL host through Fleet's own start
   path. Its lease heartbeats arrived through `/api/leases`, and the WSL host's active
   account was the same before and after the start although the seat was another
   account. Its PR was reviewed by hand (see Known issues). The start used a short
   driver around Fleet's `start()`, because `fleet start` then seated only the local host.
8. Both unloaded legacy plists were moved from the LaunchAgents directory to the backup.
   `launchctl list` shows `agentic-loop.fleet-serve` and neither legacy label.
9. On the WSL host Fleet was cloned and put on the PATH, and login shells load
   `FLEET_API_URL` and `FLEET_API_TOKEN`. Its skills checkout had uncommitted legacy
   edits; they are saved as a patch with the old revision and that host's limits file
   in the WSL private configuration directory, and the checkout was fast-forwarded.

## State at landing

The loop is paused; the orchestrator unpauses it. Fleet runs at the revision that
includes [agentic-loop #55][fixes]: the loop starts only Task and Bug issues, holds
tickets labelled `later` or in Agent state Needs you, reads the branch alone from a
`Branch:` line, and `fleet start <n> --host <key>` seats any project host. A hand
start on the WSL host from a plain terminal (hr-relay #2252) confirmed it.
Usage-dependent and weighted account caps are not in Fleet yet
([agentic-loop #51][caps]); only the static session caps apply.

## Known issues

- Fleet's worktree creation is refused by the installed Orca, which accepts
  `--retry-request` only for a request it has already seen. Until that is fixed,
  create the ticket worktree with `orca worktree create` on the ticket's branch
  before the start. The Mac canary and both WSL starts needed this.
- A hand start is refused from an agent's own terminal, because Orca does not let
  an agent act as the loop tab. Run `fleet start` from a plain terminal.
- `fleet finish` did not remove the Mac canary's worktree; `fleet cleanup --repo
  <owner/name> --branch <branch> --act` did.
- The WSL host has no reviewer seat: its only Claude account reads "usage source
  unavailable" and its sign-in ends between 2026-12-06 and 2026-12-09. The operator
  signs it in again. Both WSL tickets were reviewed by hand. One Mac Claude account
  reads the same way.
- The API token was shown in terminal output during the WSL setup. Rotate it by
  changing the private file on both hosts and running `fleet install` again.

## Legacy state cleanup

The tracked sweep and roadmap implementation is retired. CI rejects tracked
databases, locks, backups, runtime directories and JSON outside the source
file list. Keep live project state in the ignored `roadmap/` directory and
keep machine configuration and rollback backups in their private directories.

## Roll back

While the legacy code is still present, drain Fleet workers and pause manual starts.
Run `fleet uninstall` and the bootout command it prints, then close the `fleet loop`
tab and the page tab. Use `agents` for the user LaunchAgents directory and `backup` for the private
backup directory. Restore the saved skills revision from a shell outside that
checkout. Git stops on conflicting local changes. Resolve those before loading
the old roadmap and sweep.

```sh
git -C "$dot_agents_root" switch --detach "$(cat "$backup/legacy-skills-revision")"
```

```sh
domain="gui/$(id -u)"
for label in com.relay.roadmap-serve com.relay.dev-auto; do
  cp -p "$backup/unloaded/$label.plist" "$agents/$label.plist" &&
    launchctl bootstrap "$domain" "$agents/$label.plist" || break
done
```

Check that both legacy entries are running and the old roadmap returns fresh data
before resuming starts. Keep Fleet's databases and ticket handoffs available.

[config]: https://github.com/julianthant/agentic-loop/blob/main/docs/config/README.md
[install]: https://github.com/julianthant/agentic-loop/blob/main/INSTALL.md#6-confirm-the-service-the-loop-and-the-page-main-host
[fixes]: https://github.com/julianthant/agentic-loop/issues/55
[caps]: https://github.com/julianthant/agentic-loop/issues/51
