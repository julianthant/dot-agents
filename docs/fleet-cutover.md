# Fleet cutover

Fleet serves both project boards from one Mac. Its tracking service runs under launchd
and opens the `fleet loop` tab in Orca. Each project keeps its lease database and
ticket handoffs in the ignored `roadmap/` directory. Dot-agents uses the Tests workflow
for task PRs and main pushes, and has one integration branch, `main`.

## Switch

1. Ask the coordinator to drain both projects and confirm the go-ahead. Check live
   coder and reviewer sessions on every host. Keep manual starts paused during the switch.
2. Copy the legacy accounts and limits files to the Fleet machine configuration
   directory with private permissions. Populate the `accounts` and `limits` tables in
   `config.toml` using the [Fleet configuration schema][config]. Set the account local
   host to `mac` and confirm `fleet accounts check` records configured accounts and
   that the required routes have usable seats. Retain the original files in place.
3. Save the installed `com.relay.dev-auto` and `com.relay.roadmap-serve` plists to
   a private backup directory. Save the current skills revision there with
   `git -C "$dot_agents_root" rev-parse HEAD > "$backup/legacy-skills-revision"`.
   Unload the sweep first, then the old roadmap, which uses Fleet's default port.
   Fast-forward the dot-agents skills checkout to deploy the merged Fleet skills.
4. Run `fleet install "$dot_agents_root" "$hr_relay_root"` with the configured
   project checkouts and run the bootstrap command it prints. Check both projects in
   `/api/projects`, the loop's last check in `/api/loop`, and the `fleet loop` tab.
   Open the [roadmap page][install] for the coordinator's preview.
5. Run one small ticket through `fleet finish`. Record its lease when created, again
   after a heartbeat or stage update, and after finish. Confirm the PR merged, the
   lease row is gone, and the worktree is no longer registered.
6. Move the two unloaded legacy plists out of the LaunchAgents directory. Confirm
   `launchctl list` shows `agentic-loop.fleet-serve` and neither legacy label.
   Compare the original accounts and limits files with their preserved copies.

## Roll back

While the legacy code is still present, drain Fleet workers and pause manual starts.
Run `fleet uninstall` and the bootout command it prints, then close the `fleet loop`
tab. Use `agents` for the user LaunchAgents directory and `backup` for the private
backup directory. Restore the saved skills revision from a shell outside that
checkout. Git stops on conflicting local changes. Resolve those before loading
the old roadmap and sweep.

```sh
git -C "$dot_agents_root" switch --detach "$(cat "$backup/legacy-skills-revision")"
```

```sh
domain="gui/$(id -u)"
for label in com.relay.roadmap-serve com.relay.dev-auto; do
  cp -p "$backup/$label.plist" "$agents/$label.plist" &&
    launchctl bootstrap "$domain" "$agents/$label.plist" || break
done
```

Check that both legacy entries are running and the old roadmap returns fresh data
before resuming starts. Keep Fleet's databases and ticket handoffs available.

[config]: https://github.com/julianthant/agentic-loop/blob/main/docs/config/README.md
[install]: https://github.com/julianthant/agentic-loop/blob/main/INSTALL.md#6-confirm-the-service-the-loop-and-the-page-main-host
