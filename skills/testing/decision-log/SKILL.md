---
name: decision-log
description: "Use this skill when work runs long, unattended or across phases and a person will review it after stepping away. Use it for overnight runs, migrations, hillclimbs and 'show me your work'. Not for the end-of-session note to a successor (use `handoff`) or a project status report (use `status-report`)."
metadata:
  method: "keep one append-only TSV with a row per decision (what, why, an evidence pointer, the result), audit it against what actually happened, and have an independent reviewer flag what deserves attention."
  source: "https://github.com/cursor/plugins"
  source_path: "pstack/skills/show-me-your-work"
  source_version: "aa9d1dfec8a1e0a24e6cd71fb4f85d8ce66e75cb"
  license: "MIT"
  exposed: "true"
---

# Decision log

Keep one canonical log.

## The format

A single TSV file, one row per decision. Cells stay on one line. Evidence is a pointer, not prose. The header row is in `references/decision-log-template.tsv`.

- **ts.** ISO 8601 timestamp.
- **phase.** The phase or workstream.
- **decision.** What was chosen or done, in one line.
- **why.** The reason in plain words.
- **evidence.** A pointer that proves it: a commit SHA, a PR number, `file:line`, or the path of an artifact, trace or screenshot. Never a paragraph.
- **result.** The outcome or predicate state: `tests green`, `reverted`, `pixel-diff 0`, `INCONCLUSIVE`, `open`.

```
ts	phase	decision	why	evidence	result
2026-05-24T09:02:00Z	frame	counted the work first, about 100 components	wanted the size before a long run	commit 3a9f1c2	found 5 things to sort out first
2026-05-24T09:40:00Z	harness	took screenshots of the old version before changing anything	to compare old against new	scripts/snapshot.sh, baseline/	saved 120 reference screenshots
2026-05-24T12:30:00Z	widget	threw out a helper's work because its screenshots were blank	checked the real files instead of its summary	worktree reset	reverted, tightened the brief
```

## Logging a row

Write each entry the way you would tell a teammate what you did: plain words, concrete actions.

Run `scripts/log.sh <logfile> <phase> <decision> <why> <evidence> <result>`. It stamps `ts`, writes the header on first use, strips tabs and newlines, and prefixes a cell that starts with `=`, `+`, `-` or `@` with a single quote so a spreadsheet does not run it as a formula.

Log decision points and checkpoints, not every action: a fork chosen, a unit finished with its verification result, a pivot or revert with its trigger, a blocker surfaced, a gate fixed. In a loop, one row per iteration.

A run is one agent conversation. A pickup, a replacement agent or a new conversation is a new run. When a run adds to a log that already has rows, its first row has phase `start`, names the `ts` range of the rows it did not write, and names this run in its evidence. Use `start` for nothing else.

## Where it lives

A working artifact, not committed by default. Keep it where the repository's instructions put task material; otherwise `decisions.tsv` in the work directory, or `.audit/<task-slug>.tsv` when several efforts run at once, ignored by git. Commit it only when a reviewer needs the trail to trust the result. A decision the repository records elsewhere, such as a ruling on an issue, still goes there; the row points at it.

## Rules

- Append only. A wrong call gets a new row that supersedes it. Never edit or delete a row.
- Prefer evidence produced by committed scripts over one-off commands.

## Audit the log against what happened

Before handing back, read this run's own transcript where the host keeps one, in this workspace only, and walk this run's rows against it:

- Every row maps to a real decision or action.
- Each row's evidence resolves and shows what the row claims.
- A fork, pivot or abandoned approach that shaped the work and is not logged is a gap. Add it.

Correct the log, not the story. When a row is wrong, add a row that supersedes it with what happened and a pointer that resolves.

## Independent review of the trail

Before handing back, give the log and the transcript to an independent reviewer on a different model family where the host offers one. Self-review is not a substitute; when no other reviewer is reachable, say the review did not run. The reviewer does not redo the work. It flags:

- Decisions logged with weak or missing evidence.
- Verification skipped, or claimed without proof.
- Choices that look risky in hindsight: premature, scope-creeping, or hiding a symptom.
- Gaps a quick read would miss.

Every reply for a run that produced a trail ends with an **Attention** section: who reviewed it, then each flag pointing at specific rows. "No flags" is a valid value.

## Reading it

Top to bottom, following the evidence pointers. `column -s$'\t' -t decisions.tsv` renders it in a terminal.
