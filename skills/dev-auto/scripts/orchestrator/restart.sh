#!/bin/bash
# restart.sh <issue> <old-dispatch> <task> <worktree-id> <effort> <note>
# Restart a dead Codex coder the tick cannot restart (liveness unverifiable, e.g. after a reboot):
# abandon the old Dispatch, retry its Task on a picked account, record hold, review row and watch_replaced, send the note.
set -uo pipefail
for v in $(env | grep -oE "^ORCA_[A-Z_]*="); do unset "${v%=}"; done
issue=$1 old=$2 task=$3 wt=$4 effort=$5 note=$6
here=$(cd "$(dirname "$0")" && pwd) S=$(cd "$(dirname "$0")/.." && pwd) state=~/.local/state/dev-auto
read -r run anchor < <(python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));print(d["run"],d["anchor"])' "$state/anchor.json")
cd "${DEV_AUTO_REPO:-$HOME/Projects/hr-relay}" || exit 1
claim=$(git ls-remote origin "refs/claims/$issue" | cut -f1)
[ -n "$claim" ] || { echo "#$issue has no claim on origin" >&2; exit 1; }
out=$(python3 "$S/seat.py" start --role coder --issue "$issue" --claim "$claim" --checkout . --host local \
  --route "codex/gpt-6.2-sol/$effort" --task "$task" --retry-of "$old" --abandon-previous \
  --worktree "id:$wt" --run "$run" --from "$anchor") || exit 1
read -r new term < <(python3 -c 'import json,sys;d=json.load(sys.stdin);print(d["dispatch"],d["terminal"])' <<<"$out")
[ -n "$new" ] && [ -n "$term" ] && [ "$new" != "$old" ] || exit 1
echo "new $new $term"
sqlite3 "$state/starts.sqlite" "insert or ignore into watch_replaced values('$run','$old')"
python3 "$here/rowset.py" "$issue" "{\"coder\": \"$new\", \"expected\": \"$new\", \"coder_terminal\": \"$term\", \"stage\": \"Fixing\"}"
sleep 20
"$here/anchor.sh" send --to "dispatch:$new" --subject "You are the coder for #$issue" \
  --body "You replace Dispatch $old (#$issue), whose agent died; you are the coder. $note"
