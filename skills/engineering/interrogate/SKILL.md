---
name: interrogate
description: "Use this skill when a hard, risky or contested change needs an adversarial review. Use it for 'interrogate', 'stress test this', 'tear this apart', 'find blind spots', or a hard lane before push. Not for the routine spec-and-standards review (use `review`) or for tracing what a change breaks outside the diff (use `blast-radius`)."
metadata:
  method: "several independent reviewers, ideally on different models, attack the diff from separate angles and you sort their findings into act on, consider, noted and dismissed."
  source: "https://github.com/michael-denyer/pstack-claude"
  source_path: "plugins/pstack/skills/interrogate"
  source_version: "60ae9e25610744bccd45bd405c211413a471aaf8"
  license: "MIT"
  exposed: "true"
---

# Interrogate

Spawn one reviewer per configured model to adversarially review code changes. Each model gets the same prompt and rubric. The adversarial signal comes from model diversity, not assigned personas.

The deliverable is a synthesized verdict. Do NOT auto-apply changes.

## Step 1, Determine Scope

Identify what to review from context:

- If the user points at specific files or a diff, use that
- If on a feature branch, run `git diff main...HEAD` (or the appropriate base branch) for the full changeset
- If the user's message references recent work, gather the relevant files

Package the diff (or file contents) plus any surrounding context files the reviewers need to understand the code.

## Step 2, State the Intent

Before spawning reviewers, state the intent explicitly. Derive this from:

- The user's message
- Commit messages
- PR description if one exists
- The code itself

Write one clear paragraph. If you're unsure about the intent, ask the user before proceeding.

## Step 3, Spawn Reviewers

Launch all reviewers in a single message, one read-only reviewer per distinct model the host offers (aim for four, labelled Reviewer A to D), so the adversarial signal comes from model diversity. If only one model is reachable, vary reasoning effort and say in the verdict that diversity was reduced.

Read `references/reviewer-prompt.md` and fill in the template with:
1. The stated intent
2. The diff or file contents
3. The review rubric from `references/rubric.md`
4. The code-quality lens from `references/code-quality-review.md`

The same filled template goes to all reviewers, so every model applies the code-quality lens.

## Step 4, Synthesize

As results come back, build a unified picture:

1. **Parse all findings** from the reviewers
2. **Identify consensus**. Findings raised by 2+ models independently are highest signal.
3. **Identify lone-model findings**. Still worth reading, but weight accordingly.
4. **Deduplicate**. Different models may describe the same issue differently. Merge these and note which models raised it.
5. **Note disagreements**. If one model flags something and another explicitly says the opposite, that's useful context for the verdict.
6. **Prove before you act**. For each finding headed to Act on, run what would show it against the real code: a failing test, a repro script, or command output with the wrong behaviour. Keep the command and its output with the finding. A finding a run could show but did not is marked `unproven` and cannot sit in Act on. A finding no run can show (naming, structure, a risk that needs a future change to matter) stays out of Act on unless it breaks the stated intent.

## Step 5, Lead Judgment

You are the lead reviewer, a pragmatic senior engineer, not a neutral aggregator.

Read `references/lead-judgment.md` for the full framework.

Categorize every finding using these buckets:

- **Act on**. Real issues affecting correctness, security, or maintainability given the actual goals. These would block a real PR.
- **Consider**. Legitimate points, but you're not sure they outweigh the cost of addressing them right now. Worth the user's attention.
- **Noted**. Technically valid but not actionable. Context-dependent, premature optimization, or low-impact given the current stage.
- **Dismissed**. Wrong, nitpicky, or missing context. Brief explanation why.

For each finding, include:
- Which model(s) raised it
- The category (act on / consider / noted / dismissed)
- A one-line rationale for the categorization

## Output Format

Present the verdict in this structure:

### Intent
> [The stated intent paragraph from Step 2]

### Reviewers
- Reviewer [label]: [model name], [N findings] (one bullet per reviewer)

### Act On
[Findings that should be addressed. For each: description, which models raised it, why it matters, and the command and output that prove it.]

### Consider
[Findings worth thinking about. For each: description, which models raised it, tradeoff involved.]

### Noted
[Valid but low-priority. Brief list.]

### Dismissed
[Rejected findings with brief rationale.]

### Agreement Map
[Where did models agree, where did they diverge, and what does the pattern of agreement/disagreement tell us?]
