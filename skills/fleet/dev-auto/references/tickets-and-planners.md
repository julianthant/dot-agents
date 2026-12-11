# Tickets and planners

Write the body with the `tickets` skill (`Tier:` and `Kind:`, never a model) and publish with `fleet ticket --project <repo> --body-file <file>`. It sets type, milestone, parent, card and blockers. It refuses a missing, empty or repeated required line, or an unknown milestone, before it writes (`fleet/github/tickets.py`). On a partial failure, rerun the printed command with `--issue <n>`, so you do not create a second issue.

`fleet plan start --issue <n>` only when the operator asks, or for red CI below. The planner runs `dev-plan` and publishes with `fleet ticket`.

Clear Strays. An open issue with complete ticket lines is admitted with `fleet ticket --project <repo> --body-file <file> --issue <n>`, the file being `# <issue title>` plus the body. Close any other stray into the ticket that covers it, and name that ticket in a comment.
