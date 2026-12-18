## One source, many agents

Every user-owned skill lives once in `~/.agents/skills/<bucket>/<name>/`, with its references,
scripts and assets inside that folder. Buckets and what belongs in each are in the repository's
`SCOPE.md`. Change it on a worktree branch of this repository and land it through a pull request,
never in the live checkout, because an uncommitted edit there blocks every later update. Each agent reaches that copy as follows (UI paths
rechecked 2026-11-02):

| Agent | How it finds the shared skills | Upkeep |
|---|---|---|
| Codex | reads `~/.agents/skills/` natively, bucket folders included | none |
| Grok | reads `~/.agents/skills/` natively, bucket folders included | none |
| Claude Code | one link per skill in `~/.claude/skills/` | run `scripts/link_skills.py --apply` after adding, renaming or removing a skill |
| Cursor | reads `~/.agents/skills/` natively, bucket folders included; reads `~/.claude/skills/` only with its Claude-compatibility option | keep that option off to avoid duplicates |
| OpenCode | reads `~/.agents/skills/` natively; `~/.config/opencode/skills/ui` also links to the shared UI entry `~/.agents/skills/ui/ui` | `OPENCODE_DISABLE_CLAUDE_CODE_SKILLS=1` in `~/.zshenv` stops it also reading `~/.claude/skills/` and claude.ai's `synced/` copies |
| Gemini / Antigravity | `~/.gemini/skills/ui` links to `~/.agents/skills/ui/ui`; `~/.gemini/config/skills` and `~/.gemini/antigravity-cli/skills` link to `~/.agents/skills` | link, never copy |
| Orca account homes | each `~/Library/Application Support/orca/codex-accounts/*/home/skills/ui` links to `~/.agents/skills/ui/ui` | link new account homes when created |

After link or text changes, reload skills or start a fresh session to refresh an already-loaded
catalog.

Repository skills follow the same rule: `<repo>/.agents/skills/` is the source, and one committed
folder link `<repo>/.claude/skills -> ../.agents/skills` gives Claude every repository skill,
including new ones. Do not add per-skill links beside it.

Agent-only entries stay outside the shared root: claude.ai's `~/.claude/skills/synced/`, Cursor's
`~/.cursor/skills/`, Codex's `~/.codex/skills/`. Report them; do not copy them in unasked.

## Audit

Run `python3 scripts/audit.py --repo "$PWD"` for the shared inventory with hashes, invocation policy,
and what each agent actually sees. Classify:

- `ok` — reachable by every agent above;
- `missing-link` / `stale-link` — `link_skills.py` would add or repoint it;
- `shadowed` — a real folder in an agent's own skill folder hides the shared skill;
- `agent-only` — an entry outside the shared root;
- `invalid` — missing `SKILL.md`, malformed frontmatter, `name` differs from the folder, or a broken
  `~/.agents/...` reference.

Plugin and system caches are platform-owned; audit them only when a skill references them.

## Change the inventory

1. Create a worktree of the dot-agents repository on a new branch from `origin/main`, and make
   every change below there, never in the live checkout at `~/.agents`, because an uncommitted
   edit there blocks every later update for every agent.
2. Create, edit, rename or retire skills in their bucket under `skills/` of that worktree; retire a
   skill by moving it to `deprecated/`, then delete it in a later change. A skill installed with the `skills`
   CLI lands flat in `~/.agents/skills/<name>/`: move it into its bucket and set its `localPath` in
   `.skill-lock.json`. Update every router and
   reference that names a changed skill.
3. Run `python3 scripts/skills_index.py` in the worktree to regenerate `README.md`.
4. Validate, commit by logical category, push the branch and open a pull request into `main`.
5. After it lands and the live checkout has updated, run `python3 scripts/link_skills.py` (dry run),
   then `--apply`, when a skill was added, renamed or removed. A real folder that shadows a shared
   skill needs `--replace --backup <dir>`. When `AGENTS.md` or `platforms/codex.md` changed, run
   `python3 scripts/build_instructions.py`; Claude imports the shared file directly.
