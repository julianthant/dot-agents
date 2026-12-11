# Feature

**You own the design: plan, review, verify.**

1. If what to build or why is not settled, run `brainstorm`, then `grill`, then `spec`. If the work must be split across agents, `tickets`, and stop here.
2. Trace the affected subsystem (`how`).
3. Settle the shape with `architect`. When the implementation admits several valid shapes (error handling, abstraction layer, test structure), run `arena` so the alternatives are built and judged instead of imagined.
4. Write the throughput checkpoint as four task items. A dimension that does not apply keeps its item with `n/a: <reason>`:
   - **Blocking first steps.** Gates that run before any fan-out.
   - **Independent workstreams.** Disjoint files, services or layers can run in parallel. Shared writes run in sequence.
   - **Shared mutable state.** Split the target first, per `principles` (separate before serializing shared state). Serialize only for a real invariant.
   - **Smallest safe decomposition.** If one owner is best, say why.
5. Build against the named data shape: a state machine over scattered booleans, a table or registry over branching, a typed model over repeated shape assumptions, chosen before logic is written. Use `tdd` for behaviour worth pinning. Port a shared-primitive improvement to every consumer and verify each.
6. Build, verify and commit one small unit at a time, per `principles` (sequence verifiable units).
7. Verify on the surface the feature ships on.
8. If the design is contested, `interrogate` before shipping.
9. Ship with `ship-pr`.

Code-coupled work (one feature, one migration) has a single owner. Fan out at the parent only for slices that produce independent artifacts.

**Reply:** what you built, what you chose and why, the throughput checkpoint, open decisions. Use a table for design alternatives.
