# Tickets and planners

Write the body with the `tickets` skill (`Tier:` and `Kind:`, never a model) and follow its native GitHub grouping rules. For approved explicit branches publish with `fleet ticket --project <repo> --body-file <file>`. It sets type, milestone, parent, card and blockers. It refuses a missing, empty or repeated required line, or an unknown milestone, before it writes (`fleet/github/tickets.py`). On a partial failure, rerun the printed command with `--issue <n>`, so you do not create a second issue.

`fleet plan start --issue <n>` only when the operator asks, or for red CI below. The planner runs `dev-plan` and follows the approved publication path.

Preview unmatched issues with their native parent, milestone, card, blockers and labels. Ask for a decision on uncertain scope. Never infer a closure, new parent or batch from title similarity.
