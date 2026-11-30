#!/bin/bash
# restart.sh <issue> <old-dispatch> <task> <worktree-id> <effort> <note>
# Restart a dead Codex coder the tick cannot restart (liveness unverifiable, e.g. after a reboot):
# abandon the old Dispatch, retry its Task on a picked account, record hold, review row and watch_replaced, send the note.
set -uo pipefail
for v in $(env | grep -oE "^ORCA_[A-Z_]*="); do unset "${v%=}"; done
issue=$1 old=$2 task=$3 wt=$4 effort=$5 note=$6
here=$(cd "$(dirname "$0")" && pwd) S=$(cd "$(dirname "$0")/.." && pwd) state=~/.local/state/dev-auto
run=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["run"])' "$state/anchor.json")
acct=$(python3 "$S/pick.py" pick --agent codex --model gpt-6.2-sol --effort "$effort" --host local | tail -1) || { echo "no seat"; exit 1; }
id=$(python3 -c 'import json,sys;print(json.load(sys.stdin)["id"])' <<<"$acct")
echo "account $(python3 -c 'import json,sys;print(json.load(sys.stdin)["label"])' <<<"$acct")"
orca account select --agent codex --account "$id" >/dev/null
orca orchestration worker-abandon --dispatch "$old" --json >/dev/null 2>&1 || echo "abandon: already settled"
sqlite3 "$state/starts.sqlite" "insert or ignore into watch_replaced values('$run','$old')"
out=$("$here/anchor.sh" worker-start --task "$task" --retry-of "$old" --worktree "id:$wt" \
  --agent codex --model gpt-6.2-sol --effort "$effort" --json 2>&1 | tail -1)
new=$(grep -oE 'ctx_[0-9a-f]{12}' <<<"$out" | grep -v "$old" | head -1)
term=$(grep -oE 'term_[0-9a-f-]{20,}' <<<"$out" | head -1)
[ -n "$new" ] || { echo "start failed: $out"; exit 1; }
echo "new $new $term"
python3 "$S/pick.py" hold --agent codex --model gpt-6.2-sol --effort "$effort" --terminal "$term" --account "$id" >/dev/null
python3 "$here/rowset.py" "$issue" "{\"coder\": \"$new\", \"expected\": \"$new\", \"coder_terminal\": \"$term\", \"stage\": \"Fixing\"}"
sleep 20
"$here/anchor.sh" send --to "dispatch:$new" --subject "You are the coder for #$issue" \
  --body "You replace Dispatch $old (#$issue), whose agent died; you are the coder. $note"
