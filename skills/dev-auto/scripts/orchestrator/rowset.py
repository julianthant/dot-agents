"""rowset.py <issue> <json-patch>: patch the tick's review row for an issue in the anchor's Run; a null value drops the key."""
import json
import sqlite3
import sys
from pathlib import Path

state = Path.home() / ".local/state/dev-auto"
run = json.loads((state / "anchor.json").read_text())["run"]
issue, patch = int(sys.argv[1]), json.loads(sys.argv[2])
db = sqlite3.connect(state / "starts.sqlite")
row = db.execute("SELECT state FROM reviews WHERE run=? AND issue=?", (run, issue)).fetchone()
if not row:
    sys.exit(f"no review row for #{issue} in {run}")
d = json.loads(row[0])
for k, v in patch.items():
    if v is None:
        d.pop(k, None)
    else:
        d[k] = v
with db:
    db.execute("UPDATE reviews SET state=? WHERE run=? AND issue=?", (json.dumps(d), run, issue))
print(issue, d.get("stage"), d.get("coder"), d.get("sha", "")[:10], sorted(k for k in ("pending", "followup") if k in d))
