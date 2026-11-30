#!/bin/bash
# anchor.sh <orchestration-subcommand> [args...]: run it as the tick's supervisor anchor, on the Run in anchor.json.
# Never run-use the Run from your own terminal: the tick stops when another terminal owns it.
set -euo pipefail
for v in $(env | grep -oE "^ORCA_(AGENT_|TERMINAL_|PANE_|WORKTREE_|WORKSPACE_|TAB_|RUNTIME_SOURCE_)[A-Z_]*="); do unset "${v%=}"; done
read -r run anchor < <(python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));print(d["run"],d["anchor"])' \
  "$HOME/.local/state/dev-auto/anchor.json")
sub=$1; shift
case $sub in
  send|reply) set -- --from "$anchor" "$@" ;;
  worker-start) set -- --run "$run" --from "$anchor" "$@" ;;
  inbox|worker-list) set -- --run "$run" "$@" ;;
esac
cd "${DEV_AUTO_REPO:-$HOME/Projects/hr-relay}"
exec orca orchestration "$sub" "$@"
