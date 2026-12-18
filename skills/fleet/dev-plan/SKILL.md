---
name: dev-plan
description: >-
  Use this skill when the user types /dev-plan to take a feature idea all the way to approved,
  published tickets: it chains brainstorm, grill, spec and tickets, adding architect for hard work.
  Not for one planning step on its own (load that skill directly) or for building (cook).
---

# dev-plan

Goal: approved, published tickets. Stop when the request is already met. Chain `brainstorm`, `grill`, `spec`, then `architect` only for hard work and only up to the agreed sketch, then `tickets`, so each skill settles the next decision. Implementation waits for the tickets.

When the operator asks for a planner, the operator's assistant starts one with `fleet plan start --issue <n>`, and it does the same for red staging or production CI. Otherwise the assistant writes the tickets with the `tickets` skill. Preview native GitHub milestones, parent links, sub-issues, dependencies and PR groupings with the `tickets` skill. Approval to publish issues is separate from approval to start work.

Start Grok explorers as described in [Launching Grok by hand](../dev-auto/SKILL.md#launching-grok-by-hand), so the goal is set before the brief.

Before drafting tickets, show the operator the complete before-and-after of the proposed changes and get approval, so the breakdown reflects the agreed scope. Get approval of the breakdown before publishing, so an unapproved ticket is not authorized work.
