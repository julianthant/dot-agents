# Refactor

**You own the contract. The structure changes. The behaviour does not.**

If the cleanup reveals a missing feature or a real bug, split it out and ship the structural change first against the pinned contract. A redesign is allowed, but name it and switch to the feature playbook. Large or cross-cutting structural work is the large-change playbook.

1. Pin the behaviour first. Trace the subsystem, then write a characterization test, snapshot or equivalence harness that captures current behaviour before any structure moves. Typecheck and lint are not a pin.
2. Name the structure the code is missing, with `codebase-design` and `principles` (model the domain). Boring code stays when its shape is clear and local. The reshape must delete branches or invalid states, not add indirection.
3. Name the target shape: the module layout, types and call graph you would build today. If it crosses a function boundary, `architect`.
4. Subtract first. Delete dead code, collapse one-caller wrappers, drop redundant validators and remove orphan references before introducing the new shape. A speculative cleanup that "might help" gets reverted.
5. Move in small behaviour-preserving steps, each keeping the pin green. For an API reshape, migrate every caller and delete the old API in the same wave: no shims, no parallel old and new paths. Check every rename against the actual files, because renames miss usages in strings, prose and back-references.
6. Prove behaviour is unchanged on the real artifact. For a larger reshape, run an equivalence check: a script that diffs old and new outputs, or a recorded baseline replayed against the new code.
7. Confirm it is worth keeping. The measure is lower reader load. If the diff does not lower it somewhere, revert it.
8. Commit the subtraction, then the reshape, then follow-on cleanup. Ship with `ship-pr`.

**Reply:** the structure that changed, the pin you held it against, the equivalence proof, where reader load dropped, what shipped and what was reverted. No new behaviour.
