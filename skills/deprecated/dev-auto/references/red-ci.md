# Red CI

You own release-branch CI when the operator asks. `fleet health` and `/api/health` list a red staging or production run as `Release CI` until a green run; nothing wakes you for it. Read failed jobs from `/api/runs?repo=…`, group by cause, and find or create one issue per cause. `fleet plan start --issue <n>` when the cause is not already one ticket; otherwise the loop starts it. Link the run in a comment on each issue, so the same failed run is traceable across its causes.

Leave newly red WSL full-suite Bugs to the loop. A full-suite item on the decision list means the loop filed nothing: the run or host was down, too many files went red, the daily cap was hit, or one SHA disagreed with itself. Read its reason, find the shared cause and create or point to one ticket for it. A down host goes to the operator. Do not file per-file tickets by hand.
