# Ticket check

A read-only pass over every open ticket in one project that reports tickets that overlap and
tickets out of date with the code. Run it before a batch of planning, after a large merge, or
when two workers collide on the same files.

## Start

From the project's checkout:

```sh
fleet ticket-check start
```

It starts one session on the orchestrator's route from the machine config. A repeat on the same
UTC day finds the running session. The session holds no lease, edits no code and no issue, and
sends its findings in its final report, each with issue numbers and `file:line` evidence.

## Acting on the report

Preview findings first. Apply only approved actions and explain each change on its issue. Preserve active assignments and migration history.

| Finding | Action |
| --- | --- |
| Two tickets share owned paths and the same outcome | Keep the one further along; close the other as a duplicate, moving any scope it adds into the survivor. |
| Two tickets share owned paths with different outcomes | Set a native GitHub blocked-by relationship and align the brief, or narrow one ticket’s owned paths. |
| A ticket's code already landed | Close it, naming the pull request that did the work. |
| A ticket names files, functions or behaviour that changed | Edit its body to match the code. If its outcome no longer makes sense, close it or take it to the operator. |
| A ticket with a live lease is affected | Do not edit it under the coder. Answer through the issue, or `fleet restart <n>` after the edit so the coder rereads it. |

A finding you disagree with needs no action; note it in the handoff only if it may come back.
