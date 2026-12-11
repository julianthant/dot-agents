# Red CI

You own release-branch CI. Tracking wakes you once per red run and lists the branch until a green run. Read failed jobs from `/api/runs?repo=…`, group by cause, and find or create one issue per cause. `fleet plan start --issue <n>` when the cause is not already one ticket; otherwise the loop starts it. Link the run in a comment on each issue, so the same failed run is traceable across its causes. Rerunning the same run does not wake you again.

Leave newly red WSL full-suite Bugs to the loop. One wake means the loop filed nothing: the run or host was down, too many files went red, the daily cap was hit, or one SHA disagreed with itself. Read the wake reason, find the shared cause and create or point to one ticket for it. A down host goes to the operator. Do not file per-file tickets by hand.
