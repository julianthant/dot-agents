# Perf

**You own the measurement story.** Tie every fix to a measurement. Do not read source in place of measuring.

1. Capture a baseline on the real surface. Vet it, and every later number, with `benchmark-check`.
2. Trace the code to ground hypotheses. Do not claim a ceiling you have not run. Try these in order, cheapest first, and stop when one meets the target:
   1. Don't do it. Stop work whose result nothing uses.
   2. Do it, but don't do it again.
   3. Do it less.
   4. Do it later.
   5. Do it when nobody is waiting.
   6. Do it concurrently.
   7. Do it cheaper.
3. Plan the fix from the trace. If it crosses a function boundary, `architect` first. Verify each attempt before the next.
4. Capture the post-fix measurement the same way and compare the artifacts.
5. Cite the measurement in the PR. Ship with `ship-pr`.

For an existing capture (a CPU profile, heap snapshot or trace file), use the forensics steps in `diagnose`. For sustained improvement against a metric, use `hillclimb`.

**Reply:** the baseline number, the post-fix number, the delta, the artifact path.
