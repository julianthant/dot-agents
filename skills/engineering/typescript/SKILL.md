---
name: typescript
description: "Use this skill when reading, writing or reviewing TypeScript (.ts or .tsx). Use it for any ticket that changes TypeScript types or signatures. Not for choosing module boundaries (use `architect`)."
metadata:
  method: "discriminated unions over optional-field bags, branded primitives, types built so the illegal value cannot be constructed, schema-derived types, no unchecked casts, guards that verify their claim, and compiler-checked exhaustiveness, with a code example for each rule."
  source: "https://github.com/cursor/plugins"
  source_path: "pstack/skills/typescript-best-practices"
  source_version: "aa9d1dfec8a1e0a24e6cd71fb4f85d8ce66e75cb"
  license: "MIT"
  exposed: "true"
---

# TypeScript

Apply `principles` (type system discipline, boundary discipline) first. The repository's lint config and instructions win where they are stricter.

| Rule | Summary |
| --- | --- |
| Discriminated unions | Model variants with a `kind` literal discriminant so impossible states cannot be represented. No optional-field bags. |
| Branded types | Brand primitives with `& { readonly __brand: "X" }` so they cannot be mixed up. Validate once at the boundary. A brand comes from a verifying type guard (`input is AgentId`), never from `as`. |
| Constructive modelling | Build the shape so the illegal value cannot be constructed: `[T, ...T[]]` for non-empty, `[T, T][]` for pairs, `start` plus `duration` for a range. |
| Simplest total type | Keep `T[]` while every operation on it stays total. Strengthen to `NonEmpty<T>` only where the loose type forces `!`, a cast or a "should never happen" throw. |
| `unknown` over `any` | External data is `unknown`. |
| Schemas before guards | Before hand-writing a property-by-property guard, use the repository's runtime schema library and infer the type from the schema. |
| No `as` casts | Cast only after validation. |
| Narrowing hierarchy | Discriminant switch, then the `in` operator, then `typeof` or `instanceof`, then a user-defined guard, then `as`. |
| Type guards | Must verify the claim. A lying guard is worse than `as`, because the bug hides behind a name that says it is safe. Name them `isX` or `hasX`. |
| Exhaustiveness | `const _exhaustive: never = x;` in default arms, so adding a variant fails the build. |
| `satisfies` over `as` | Validates the value without widening literal types. |
| Boundary validation | Parse where data crosses in, into a named domain type. `Record<string, unknown>` stops at that parse. Trust types inside. |
| Schema-derived types | Reach for `Pick`, `Omit`, `Parameters`, `ReturnType`, `Awaited` and `typeof` before declaring a new interface. |
| Object arguments | Pass an options object, not positional arguments, except on hot paths. |
| Real tests | Do not mock what you can run. Mock only what cannot run where the tests run. |
| Structured telemetry | Structured logger diagnostics with enough context to debug from an id. No `console.log` in shipped code. |

Examples: [patterns](references/patterns.md).
