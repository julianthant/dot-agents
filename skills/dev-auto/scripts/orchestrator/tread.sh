#!/bin/bash
# tread.sh <terminal> [lines]: print a terminal's last lines (default 25).
for v in $(env | grep -oE "^ORCA_[A-Z_]*="); do unset "${v%=}"; done
orca terminal read --terminal "$1" --json 2>&1 | python3 -c "
import json,sys
r=json.load(sys.stdin)['result']['terminal']; l=r.get('tail') or r.get('lines') or []
print('\n'.join(x.rstrip() for x in l[-${2:-25}:]) if l else list(r))"
