---
name: ship-pr
description: >-
  Use this skill to take a change written outside a Fleet ticket from cleanup to an open pull
  request: it chains deslop, no-comments, review, done-check and pr, adding interrogate for hard
  work. Not for writing the change (cook) or for reviewing a diff on its own (review).
---

# ship-pr

For a change made outside a Fleet ticket. Inside a ticket round the `worker` skill owns the round and the loop owns CI, review and landing, so this skill does not apply.

Load each skill in order; stop when the request is met.

1. `deslop`, then `no-comments`
2. `review`
3. Hard work only: `interrogate`
4. `done-check`, where the repository's instructions allow the checks to run
5. `pr`

After the pull request is open, watch its checks and land it the way the repository's instructions say. Never merge by hand where the repository lands through required checks.
