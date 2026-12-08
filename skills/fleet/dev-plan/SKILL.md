---
name: dev-plan
description: >-
  Use this skill when the user types /dev-plan to take a feature idea all the way to approved,
  published tickets: it chains brainstorm, grill, spec and tickets, adding architect for hard work.
  Not for one planning step on its own (load that skill directly) or for building (cook).
---

# dev-plan

Load each skill in order; stop when the request is met.

When the operator requests a planner, the orchestrator starts one with
`fleet plan start --issue <n>`. The orchestrator also dispatches planners for red staging or
production CI. Otherwise the orchestrator writes the tickets itself with the `tickets` skill.
Both publish only with `fleet ticket`.

Start Grok explorers as described in [Launching Grok by hand](../dev-auto/SKILL.md#launching-grok-by-hand) in the `dev-auto` skill.

1. `brainstorm`
2. `grill`
3. `spec`
4. Hard work only: `architect`, up to its agreed sketch; implementation waits for the tickets.
5. `tickets`

Before drafting tickets, give the operator a complete before-and-after of the proposed changes
and get approval. Get approval of the ticket breakdown before publishing.
