---
name: fleet-setup
description: Set up Fleet on this machine or account and prepare the current project. Use when the operator invokes fleet-setup.
---

# Fleet setup

Fetch the current [Fleet installation guide](https://raw.githubusercontent.com/julianthant/agentic-loop/main/INSTALL.md)
and follow it. Use its configuration examples from the Fleet checkout. Find the project root
before changing directories. Run the steps yourself and check the existing state before each
write or start. Identify the main Fleet Mac or a secondary host from the existing configuration
or session context. Ask only for missing details you cannot infer.

## Machine and project

- Follow the guide's clone, PATH and machine configuration steps. Reuse an existing working Fleet
  checkout, shell configuration and machine config. Keep existing accounts, limits, tiers and roles. Ask
  only for missing account details and enter them in the private machine config. Reuse credentials
  already available. Keep credentials and account data out of repository files and command output.
- Prepare the current project using the guide's project example. Infer the repository, branches,
  workflow filenames and host checkout from Git and the checkout. Ask for values still unknown,
  such as the board number if it cannot be determined. Preserve existing project settings and
  register a missing host without removing other hosts. Prefer a home-relative checkout when
  supported. Keep personal data and machine-specific absolute paths out of the committed config.
  Ensure the root `.gitignore` contains an effective `roadmap/` rule Fleet recognizes. Reuse an
  equivalent rule such as `/roadmap/`. Verify Git ignores the directory too, then commit only the
  setup changes to `fleet.toml` and `.gitignore`.
- On the main Mac, follow the guide's authentication, install and verification steps. Preserve the
  roots and options already configured. Add the current project only if its repository has no
  registered root. Reuse the running service when its configuration and project set match. Load it only
  when it is down or needs new settings. Reuse an answering roadmap page or start it as the guide
  describes. For a token-protected service, keep authentication in the server-side proxy and use
  the configured API address. Verify that the page loads Fleet data and shows the loop check.
- On a secondary host, follow the guide's remote-host step. Reuse or configure the main service
  address and token privately. Skip `fleet install`, launchd and starting a local roadmap page.
  Verify the project through the main service. If it is absent, report that it still needs to be
  registered on the main host.

Run `fleet status` and confirm that the tracking API lists the current repository. Report what
changed and what answered. If all checks succeed and setup changed nothing, say so explicitly.
