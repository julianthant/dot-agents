---
name: principles
description: "Use this skill when multi-step engineering work starts, or when the operator steers with a principle name: laziness protocol, foundational thinking, redesign from first principles, attack the premise, subtract before you add, minimize reader load, outcome-oriented execution, experience first, exhaust the design space, build the lever, model the domain, boundary discipline, type system discipline, make operations idempotent, migrate callers then delete legacy APIs, separate before serializing shared state, prove it works, fix root causes, sequence verifiable units, test behavior not implementation, explain the number, guard the context window, never block on the human, encode lessons in structure. It is the index of the 24 rules and when each applies; not a workflow (use `cook`)."
metadata:
  source: "https://github.com/cursor/plugins"
  source_path: "pstack/skills/principle-*, pstack/skills/poteto-mode"
  source_version: "aa9d1dfec8a1e0a24e6cd71fb4f85d8ce66e75cb"
  license: "MIT"
  exposed: "true"
---

# Principles

Each entry names when the principle applies. Before you apply one, read its linked file in full.

In your reply, name each principle that changed a decision and the choice it changed. Cite only principles whose file you read this session. A citation with no decision behind it means you named the rule without applying it.

The repository's own instructions win where they differ from a principle.

## Core

- **[Laziness protocol](references/laziness-protocol.md).** Refactoring, sizing a diff, or tempted to add abstractions, layers or signal threading. Prefer deletion and the smallest change that solves the problem.
- **[Foundational thinking](references/foundational-thinking.md).** Before writing logic. Choose core types and data structures, order scaffold before feature, and ask what concurrent actors share.
- **[Redesign from first principles](references/redesign-from-first-principles.md).** Integrating a new requirement into an existing design. Redesign as if the requirement had been there from day one.
- **[Attack the premise](references/attack-the-premise.md).** Two or more fixes that share one premise have failed the same gate. Write the premise down and test it directly before the next fix.
- **[Subtract before you add](references/subtract-before-you-add.md).** Sequencing an addition, refactor or rewrite. Remove dead weight first, then build on the simpler base.
- **[Minimize reader load](references/minimize-reader-load.md).** Reviewing or shaping code that is hard to trace. Count layers and hidden state, collapse one-caller wrappers, shrink mutable scope.
- **[Outcome-oriented execution](references/outcome-oriented-execution.md).** Planned rewrites and migrations with explicit phase boundaries. Converge on the target design instead of keeping throwaway compatibility states.
- **[Experience first](references/experience-first.md).** Product, interface or feature-scope trade-offs. Choose the user's result over implementation convenience.
- **[Exhaust the design space](references/exhaust-the-design-space.md).** A novel interaction or architecture decision with no precedent. Build two or three competing prototypes and compare before committing.
- **[Build the lever](references/build-the-lever.md).** Any non-trivial work. Build the script, codemod or generator that does or proves it, so a reviewer can rerun it.

## Architecture

- **[Model the domain](references/model-the-domain.md).** Stateful logic, or code that branches a lot or repeats a shape assumption across files. Encode the domain in one structure instead of scattered conditionals.
- **[Boundary discipline](references/boundary-discipline.md).** Wiring validation, error handling or framework adapters. Guard at system boundaries, trust internal types, keep business logic pure.
- **[Type system discipline](references/type-system-discipline.md).** Designing types or a signature in a typed language. Make illegal states unrepresentable, brand primitives, parse external data at boundaries.
- **[Make operations idempotent](references/make-operations-idempotent.md).** Commands, lifecycle steps or loops that run amid crashes and retries. Converge on the same end state however often they run.
- **[Migrate callers then delete legacy APIs](references/migrate-callers-then-delete-legacy-apis.md).** A new internal API while old callers exist. Migrate and delete in one wave.
- **[Separate before serializing shared state](references/separate-before-serializing-shared-state.md).** Concurrent actors might write the same file, branch, key or object. Remove the sharing before adding coordination.

## Verification

- **[Prove it works](references/prove-it-works.md).** After a task, before declaring done. Verify the real artifact, not a proxy, a self-report or "it compiles".
- **[Fix root causes](references/fix-root-causes.md).** Debugging. Trace each symptom to the first place the system went wrong and fix it there. A guard is a fix only when the state it handles is legitimate.
- **[Sequence verifiable units](references/sequence-verifiable-units.md).** Sweeps, migrations, runs of similar edits, and how commits and pull requests stack. Each small unit ends in a check before the next starts.
- **[Test behavior not implementation](references/test-behavior-not-implementation.md).** Writing, changing or keeping a test. Assert what the code's users can observe.
- **[Explain the number](references/explain-the-number.md).** Before you measure, and before you trust, report or act on a measured number. Name what limits it and rule out that it measured something else.

## Delegation

- **[Guard the context window](references/guard-the-context-window.md).** Large outputs, long files, repeated reads, fan-out planning. Route bulk reading to a helper and keep findings in the main thread.
- **[Never block on the human](references/never-block-on-the-human.md).** Tempted to ask "should I do X?" on reversible work. Proceed, present the result, and let the operator correct it.

## Meta

- **[Encode lessons in structure](references/encode-lessons-in-structure.md).** You catch yourself writing the same instruction a second time. Encode it as a lint, metadata flag, runtime check or script. The `correct` skill applies this to a whole repository.
