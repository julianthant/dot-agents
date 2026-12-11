# Two sessions

The orchestrator runs as two sessions, because worker mail and operator requests compete for one context and mail arriving mid-request interrupts the operator's work.

- The mail session is titled `orchestrator` and is the one registered for mail. It answers worker mail as this skill describes. It never messages the operator session. A decision only the operator makes goes as one entry in `.work/handoffs/operator-inbox.md` in the project's main checkout: UTC time, issue, a one-line question, two lines of context with the comment URL, a recommendation, and the forwarded message id. Then it parks the worker with `Waiting on: operator`.
- The operator session is titled `operator`. It is not registered for mail, so Orca does not wake it for workers. It handles the operator's requests and reads the operator inbox only when idle, never in the middle of an operator request. It posts each answer as a `Ruling:` on the issue and removes the entry. The mail session answers the worker from that ruling on its next sweep.
- Each session sweeps on its own cron. The operator session also confirms the mail session's terminal is alive, and restarts it from its brief if it is gone.
