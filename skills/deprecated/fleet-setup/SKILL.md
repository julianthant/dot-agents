---
name: fleet-setup
description: Set up Fleet on this machine or account and prepare the current project. Use when the operator invokes fleet-setup.
disable-model-invocation: true
---

# Fleet setup

Goal: follow the current Fleet installation guide yourself for this machine and project, so this skill does not keep a second copy of its steps.

Fetch the current [Fleet installation guide](https://raw.githubusercontent.com/julianthant/agentic-loop/main/INSTALL.md) and follow it, using its examples from the Fleet checkout. Find the project root before changing directories. Check existing state before each write or start. Tell the main Mac from a secondary host using the configuration or the session. Ask only for a detail you cannot infer.

- Preserve `--roadmap-only`, global pause, project modes and ticket selections on updates. This mode serves the page without starting the scheduler. Verify `roadmap health` and `fleet health --verbose` separately. Never enable work during setup.
- Set `plan` in the private account configuration only from confirmed provider data. Plan controls apply to current accounts of the same agent and plan. Adjust individual exceptions before Save. Unknown plans remain individually editable. Let the operator choose any required handoffs.
- Reuse an existing checkout, shell config, machine config, accounts, limits, tiers, roles and credentials. Ask only for missing account details and put them in the private machine config. Keep credentials and account data out of repository files and command output, so they are not committed or logged.
- Infer the repository, branches, workflow names and host checkout from Git. Ask when Git cannot answer, such as a board number. Keep existing project settings. Register a missing host without removing others. Prefer a home-relative checkout when the guide allows it. Keep personal data and machine-specific absolute paths out of the committed config, so the shared file stays shared.
- Ensure the root `.gitignore` has an effective Fleet-recognized `roadmap/` rule, reusing a rule such as `/roadmap/`. Fleet refuses roadmap creation without it (`fleet/config/roadmap.py`). Confirm Git ignores the directory too. The Tests `tracked-state` job rejects indexed runtime state through `scripts/check-tracked-state.py`. Commit only the `fleet.toml` and `.gitignore` setup changes.
- On the main Mac, follow the guide's authentication, install and verification. Keep existing roots and options. Add this project only when its repository has no root. Reuse a running service whose configuration and projects already match; load it only when it is down or the settings changed. Reuse an answering roadmap page, or start one as the guide says. For a token-protected service, keep authentication in the server-side proxy and use the configured API address. Confirm the page loads Fleet data and shows Health and the intended mode.
- On a secondary host, follow the guide's remote-host step. Keep the main service address and token private. Skip `fleet install`, launchd and a local roadmap page, because the main host runs them. Verify through the main service. If the project is absent, say the main host still has to register it.

Run `fleet status` and confirm tracking lists this repository. Report what changed and what answered. If nothing needed to change, say so.
