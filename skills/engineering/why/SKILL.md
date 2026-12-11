---
name: why
description: "Use this skill when the question is why code is the way it is. Use it before removing or reshaping code that looks deliberate, even when the user only asks whether something weird can go. Not for how the code works today (use `how`) or for facts from outside documentation (use `research`)."
metadata:
  method: "the rationale behind a design, why a value or threshold was picked, how a regression or an odd guard came about, or what a postmortem decided, answered with citations from git history, PRs, tickets, docs and chat."
  source: "https://github.com/michael-denyer/pstack-claude"
  source_path: "plugins/pstack/skills/why"
  source_version: "60ae9e25610744bccd45bd405c211413a471aaf8"
  license: "MIT"
  exposed: "true"
---

# Why

Answer from the record, not the code. Companion to `how`: `how` says what the code does, `why` says what forces led to its shape.

1. Anchor the question in concrete code: the files, line ranges and symbols, the commits that last touched them, and the pull request or issue each commit names. Git techniques are in [code archaeology](references/source-code-archaeology.md).
2. Read the commits and the discussion that introduced the target and each later change, through the tracker the repository's instructions name. When the trail is thin, read design docs, decision logs and incident notes. Do not stop at the most recent commit: the current shape is often many earlier decisions.
3. Report per [epistemics](references/epistemics.md). Cite what the authors wrote, mark your own inferences as inferences, give competing explanations when the record supports more than one, and say what the record does not answer. List each source you consulted, including those that returned nothing.

When the question precedes a change to this code, end with what to preserve, what may change, what to avoid and the risk.
