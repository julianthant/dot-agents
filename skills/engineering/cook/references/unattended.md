# Unattended

**You own the exit condition. Define done, then drive to it without stopping.**

Before the operator leaves, the conversation must hold four things. Ask once for any that is missing:

- The goal, and done as checks every iteration can run. A duration is not a finish condition.
- Where the work happens: a fresh worktree off a named base.
- What is pre-approved, such as committing without asking.
- The exit: stop and write up why when truly stuck.

Do not loop until the task has been done once by hand or watched, the checks you would use yourself are available, and every stage can stop the line. Until then, run it attended.

1. State the exit condition as a predicate before the first iteration.
2. Choose how you wake: on the event you are waiting for (CI, a merge) when the host can watch one, with a long timed check as the fallback; otherwise a timed check sized to when the result is worth looking at.
3. Each iteration: check the predicate, make the smallest change the evidence justifies, verify on the real artifact, commit if it advanced, discard if it did not.
4. Discoveries that serve the goal are yours: a flaky verifier, a related bug, broken tooling. Fix them in their own change and return to the predicate. Surface only irreversible actions, product calls no run can settle, or a real dead end.
5. Log one row per iteration with `decision-log`.
6. Stop when the predicate is met. A plateau is not a stop: change approach. Never relax the predicate to declare victory.

**Reply:** the exit condition, iterations run, what landed, what was discarded, the final predicate state, and the Attention section from `decision-log`.
