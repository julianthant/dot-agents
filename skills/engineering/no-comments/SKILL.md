---
name: no-comments
description: "Use this skill when a diff or set of files must be cleared of comments before review. Use it for 'strip the comments', 'no comments', or the pre-review step of a ticket in a repository with a no-comments rule. Not for the wider slop pass on code (use `deslop`)."
metadata:
  method: "an independent reviewer hunts every comment and suppression, you fix what the comments were excusing, and constraints a comment claimed are encoded as a type, test or lint before the comment goes."
  source: "https://github.com/cursor/plugins"
  source_path: "pstack/skills/no-comments, pstack/agents/comment-sicko.md"
  source_version: "aa9d1dfec8a1e0a24e6cd71fb4f85d8ce66e75cb"
  license: "MIT"
  exposed: "true"
---

# No comments

A comment that explains surprising code is evidence the code is wrong-shaped. Deleting it is half the job. The other half is fixing what it excused.

## Scope

The files or diff the caller names. Otherwise the diff against the base branch, working tree included.

## Steps

1. Hand the scope and [the reviewer brief](references/reviewer-brief.md) to an independent reviewer that did not write the code. Where the host cannot run one, apply the brief yourself and say so. Do not restate its rules.
2. Inspect its report and diff. Reject application-code edits, deletions outside scope, deletions the keep-list protects, and `MUST KILL` flags whose stated reason is wrong. A keep survives only with proof it describes something this repository cannot change. Before accepting a thin `IMPORTANT` or `do not remove` kill or keep, trace the symbol or run `why` on it. If a kill is ambiguous, do not restore the comment. If a keep is refuted or still ambiguous, delete it. Rerun one rejected report with the failure named. Reject a second and report it open.
3. Check the suppressions the reviewer missed. A lint or type suppression whose rule protects correctness or safety stays a `MUST KILL`.
4. Fix accepted flags. Trivial ones directly: delete the dead path, drop the parameter, use the real API. If a fix needs a new shape, run `architect` once for the accepted set, then implement the smallest root-cause fix in scope. Remove every named workaround. Never add a guard for the symptom. If the root cause is out of scope, land the smallest in-scope fix and report the rest open.
5. A constraint comment says `do not remove`, `do not change wording` or `talk to X before changing`. Encode it as the cheapest in-scope type, runtime check, test or lint, then delete the comment. When the repository's instructions require approval for a new guard, offer the encoding and wait; unattended, delete nothing that is unencoded and report it open.

**Reply:** the deletion count, comments restored and why, reruns, fixes, encodings made or offered, constraints still unenforced, and other open work.
