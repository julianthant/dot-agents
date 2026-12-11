# Forensics

The deliverable is a cited diagnosis, not a fix. Hand back to the fix once the cause is known.

## From an existing capture

The artifact is a fixed dataset. Read it, do not rerun it.

1. Identify the format and load it with the right tool: a trace parser for a CPU profile or trace file, a text editor for a spindump, heap tooling for a heap snapshot. Reduce a large artifact in a helper and keep only the finding.
2. Turn the raw artifact into a form you can query before you read it. Load the trace or heap snapshot into SQLite, one row per sample, frame or node.
3. Narrow to the cause. Query for the frames that hold the most time and walk the call tree to the hot path. For a leak, follow the retainer chain from the leaked object to a garbage-collection root. For a spindump, find the thread that is on-CPU or blocked, and its wait reason.
4. Attribute to source. Map the hot frame to file, symbol and line through the artifact's own symbols. A frame with no source mapping is not yet a diagnosis: resolve the symbols, or say the artifact does not carry them.
5. With a paired before and after capture, diff the two to confirm. Without one, call the finding the strongest hypothesis the artifact supports, not a confirmed cause.

**Report:** the artifact and its format, the reduced finding, the source location, the artifact paths, and whether a paired capture confirmed it.

## From a live process

Instrument the running process. Do not theorize from source.

1. Capture the signal on the surface where the symptom shows: a CPU profile for a spinning process, a heap snapshot for a leak, a trace for a visual glitch. A real artifact, not a guess.
2. Reduce it to the cause: the function on the hot path, the retainer chain, the loop firing without input.
3. Prove the mechanism before believing it. Inject instrumentation into the running process, or patch the live code without a reload where the runtime allows it, to confirm the hypothesis cheaply.
4. Map the finding to source: the file, the symbol, the line that allocates or schedules.

**Report:** the signal captured, the reduced finding, how you proved the mechanism, the source location, the artifact paths.

Adapted from pstack's trace-forensics and runtime-forensics playbooks (MIT, see `THIRD_PARTY_NOTICES.md`).
