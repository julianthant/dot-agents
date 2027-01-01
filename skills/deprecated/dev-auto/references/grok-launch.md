# Launching Grok by hand

Start hand-launched explorers, investigators, auditors and researchers with `/goal` first. Never use `orca orchestration worker-start` for Grok, because it does not set the goal. Leave Fleet-started sessions to Fleet.

`orca agent launch --agent grok --model grok-4.7 --effort xhigh --surface terminal --worktree <selector> --prompt "/goal <one goal line>"`

Confirm the goal is set before sending the full brief with `orca terminal send --terminal <handle> --text "<brief>" --enter`. Expect no dispatch, `worker_done` or mail. Read the terminal, or the issue comment the brief names. When Grok has no room, use `cursor / grok-4.7-xhigh` and start with the goal line, then "Create this as your goal with your goal tool, update it as you work, and stop only when it is met."
