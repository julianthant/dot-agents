# Bug fix

**You own the task: plan, review, verify.** Every shipped line traces to runtime evidence. A change that "might help" is a hypothesis, not a fix, and does not ship. When evidence refutes a hypothesis, revert what it motivated.

1. Reproduce it yourself on the surface the bug shows on, with the `diagnose` skill's feedback loop. Ask the operator to reproduce only with a stated reason the surface cannot be reached, and after driving it as far as it goes. If it will not reproduce, synthesize the trigger, tighten conditions or instrument until it fires.
2. Find the cause by elimination. List candidate hypotheses, seeded by a trace of the subsystem (`how`) and the regression history (`why`). Each pass, take the split that removes the most remaining space, get runtime evidence, eliminate. After two failed fixes that share a premise, apply `principles` (attack the premise) before a third.
3. Confirm the surviving mechanism with runtime evidence before planning. If the fix crosses a function boundary, `architect` first.
4. Make the smallest change the evidence justifies.
5. Verify on the same surface: the original reproduction now passes. Unit tests show branch behaviour, not that the bug is gone.
6. Order the commits so the failing reproduction lands before the fix. Use `tdd` when the bug has a cheap local test path; skip it when the test would be expensive, integration-heavy or unclear, and use the closest executable check instead.
7. Ship with `ship-pr`.

**Reply:** what was broken, the root cause, the fix, how you verified. Paste the failing-then-passing reproduction output verbatim.
