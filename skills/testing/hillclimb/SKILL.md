---
name: hillclimb
description: "Use this skill when one measurable thing must improve toward a target over many attempts. Use it for 'hillclimb this', 'get X under Y' or a sustained performance push. Not for a one-off slow path (use `diagnose`) or vetting a single number (use `benchmark-check`)."
metadata:
  method: "startup time, bundle size, a latency percentile, a pass rate. Freeze a harness that reproduces the complaint, then loop one hypothesis, one change, one measurement, keep or revert, with a stop rule that pairs the target with a floor on attempts."
  source: "https://github.com/cursor/plugins"
  source_path: "pstack/skills/poteto-mode/playbooks/hillclimb.md"
  source_version: "aa9d1dfec8a1e0a24e6cd71fb4f85d8ce66e75cb"
  license: "MIT"
  exposed: "true"
---

# Hillclimb

**You own the metric and the experiment's integrity.** One change, one measurement, keep or revert. Never stack untested changes, and never claim a win from reading code.

1. **Ground the workload before choosing the metric.** Trace the target, name the realistic dimensions that move the result (data size, history, state, concurrency), and pick a case that reproduces the user's complaint. If no case reproduces it, fix the reproduction first. Then fix one metric, the direction that counts as better, and a stop predicate that pairs a target with a floor on attempts, so a lucky early win cannot end the run: "at least 50% better than baseline and at least 10 iterations". Use the operator's numbers when given.
2. **Build the harness, prove it is sensitive, then freeze it.** Run contrasting realistic workloads and confirm the target case shows the symptom while easier cases separate as expected. If it cannot tell them apart, change the workload or the metric. Vet it with `benchmark-check`, and make it print its error count and a count of the work done. Once frozen, one repeatable command emits the metric, sampled enough to clear the noise: the median of several runs, not one. Record the baseline and a green run of the regression gate before any change. Measure where the repository's instructions allow measurement.
3. **Open the log** with `decision-log`, one row per attempt: hypothesis, change, before, after, delta, gate result, kept or reverted. Read it before each attempt.
4. **Ground each hypothesis in a mechanism**: "defer X off the boot path because it blocks first paint", not "try memoizing something". For a performance metric, try them cheapest first: don't do it, don't do it again, do it less, do it later, do it when nobody is waiting, do it concurrently, do it cheaper.
5. **Loop, one hypothesis per iteration.**
   - Make the change with a tight scope. Independent hypotheses may run in parallel, each in its own worktree.
   - Measure before and after with the frozen harness, and run the regression gate.
   - Accept only when the metric moves past the noise and the gate stays green. Otherwise revert in full. A tweak that "might help" is not kept.
   - One commit per accepted change, staging only the files you changed. Log the row either way.
6. **Push past the first plateau.** After several rejects in a row, change category, combine near-misses, reread the source, or try something more radical before concluding. Correctness and simplicity outrank the number: revert a win that breaks behaviour, and keep a simplification that holds the number.
7. **Stop** when the predicate is met, or when the remaining ideas are not worth their cost. Do not relax the predicate, and do not quit while cheap untried hypotheses remain. If you are stuck, say so.
8. Ship the accepted commits in the order they landed.

**Reply:** the metric and target, baseline to final with the percent change, iterations run (kept and reverted), each accepted change in one line, the log path, and the best idea you would try next.
