---
name: retro
description: >-
  Use this skill when the tick started you for the weekly retro: read the last 7 days of worker
  `Retro:` lines and `REVIEW VERDICT: FIX` comments across Project 5, group the findings that
  repeat on two or more tickets, post one `Retro <date>: proposed rules` issue with a checkbox per
  proposal, and file the proposals the operator ticked on the previous retro issue as tickets. Not
  for making the fix yourself (`correct` does that once a ticket asks) or for red full runs
  (signal).
---

# retro

You only read issues, write issues and send one mail. You never edit AGENTS.md, CLAUDE.md, a
skill or any code, and you make no branches, commits or PRs: the operator approves each rule by
ticking it, and a ticket's coder makes the change.

## 1. File last week's ticked proposals

Find the previous retro issue in julianthant/dot-agents:

```sh
gh issue list -R julianthant/dot-agents --state open --search 'in:title "proposed rules"' --json number,title --jq '.[] | select(.title | startswith("Retro ")) | .number'
gh issue view <n> -R julianthant/dot-agents --json body,comments
```

Each `- [x]` line is a ticked proposal. File each one as one ticket with the `tickets` skill, in the
repository the proposal names, and keep its past case in the ticket's `Now`. File nothing for an
unticked line. Then close the issue, naming the tickets:

```sh
gh issue close <n> -R julianthant/dot-agents --comment "Filed: #<a>, #<b>. Unticked proposals dropped."
```

With no previous issue, go on to step 2.

## 2. Read the week's findings

List the repositories in Project 5, then read the closed issues of each:

```sh
gh project item-list 5 --owner julianthant --format json --limit 1000 --jq '[.items[].content.repository] | unique'
gh issue list -R <repo> --state closed --search "closed:>=<date 7 days ago>" --limit 200 --json number,title,comments --jq '[.[] | {number, title, comments: [.comments[].body | select(startswith("REVIEW VERDICT: FIX") or contains("Retro:"))]} | select(.comments | length > 0)]'
```

Keep from each comment the `Retro:` line (skip `none`) and each blocking finding of a
`REVIEW VERDICT: FIX` comment. Record the issue number with each.

## 3. Group repeats and propose one fix per group

Group findings that name the same mistake class, as the `correct` skill groups them: the same
wrong pattern, not the same file. A group needs findings from two or more tickets; drop the rest.

For each group propose one fix, at the highest level that works, in this order:

1. a guard, lint or test, in the `correct` skill's form: what it checks, the error it prints, and
   the past case (`<repo>#<n>`) it would have failed on;
2. one AGENTS.md line, only when no check can catch the class.

## 4. Post the proposals issue

Write the body to a file, one checkbox per proposal, and post it to julianthant/dot-agents:

```
Repeat findings from issues closed <start date> to <end date>. Tick a proposal to have the next
retro file it as a ticket; unticked proposals are dropped.

- [ ] <repo>: <the guard, lint, test or AGENTS.md line>. Would have caught: <repo>#<n> (<finding>), <repo>#<m> (<finding>).
```

```sh
gh issue create -R julianthant/dot-agents --title "Retro <YYYY-MM-DD>: proposed rules" --body-file <file>
```

With no repeat group, post the issue anyway with the line `No finding repeated on two tickets.`
and no checkboxes, so the operator sees the retro ran.

## 5. Finish

Mail the orchestrator (no `--to`), using the `--from` value your brief gives:

```sh
orca orchestration send --from <your terminal> --subject "retro proposals ready #<n>" --body "<proposal count> proposals; filed <tickets or none> from the previous retro."
```

Then send one `worker_done` naming the proposals issue and the tickets you filed.
