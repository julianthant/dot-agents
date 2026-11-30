/goal Implement julianthant/hr-relay#{number} ({title}).
Role: follow ~/.agents/roles/coder.md.

Read the current issue with
`curl -fsS "${{ROADMAP_URL:-http://127.0.0.1:8790}}/issues?number={number}" | jq -e 'select(.stale == false) | .data'`
and follow the repository instructions.
Work only on {branch} in this worktree, within the issue's owned paths and assigned coder route.
Exclude the launcher's worktree-local Codex notice setting from commits.
Ask the coordinator about unresolved choices, permissions and scope changes.
