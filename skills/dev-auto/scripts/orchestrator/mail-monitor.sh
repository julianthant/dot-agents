#!/bin/bash
# mail-monitor.sh: poll the Run inbox every 60 s and print each new question, escalation, worker_done or third-FIX status once.
# Run it as a background watch that wakes you per line. Seen ids persist in the dev-auto state folder.
here=$(cd "$(dirname "$0")" && pwd)
seen="$HOME/.local/state/dev-auto/seen-ids.txt"; touch "$seen"
while true; do
  "$here/anchor.sh" inbox --json --limit 60 2>/dev/null | python3 -c '
import json,sys
seen=set(open(sys.argv[1]).read().split())
try: msgs=json.load(sys.stdin)["result"]["messages"]
except Exception as e: print("INBOX ERROR", e, flush=True); sys.exit()
with open(sys.argv[1],"a") as f:
  for m in msgs:
    third = m["type"] == "status" and "third FIX" in (m.get("subject") or "")
    if m["id"] in seen or (m["type"] not in ("question","escalation","worker_done") and not third): continue
    print(m["type"], m["id"], "|", (m.get("subject") or "")[:120], flush=True); f.write(m["id"]+"\n")
' "$seen"
  sleep 60
done
