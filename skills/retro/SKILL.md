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

You only read issues, write issues, record your issue's number in the tick's stamp and send one
mail. You never edit AGENTS.md, CLAUDE.md, a
skill or any code, and you make no branches, commits or PRs: the operator approves each rule by
ticking it, and a ticket's coder makes the change.

## 1. File last week's ticked proposals

Your brief names the previous retro issue by number, as the tick recorded it, or says there is
none. Never look for it by title: anyone can open an issue in a public repository. Read that one
issue:

```sh
gh issue view <n> -R julianthant/dot-agents --json author,title,state,body --jq '{author: .author.login, title, state, ticked: [.body | splits("\n") | select(startswith("- [x] "))]}'
```

Go on only when the author is `julianthant`, the title starts `Retro ` and the state is `OPEN`;
otherwise file nothing, say so in `worker_done` and go to step 2. Read approvals from the issue
body only, never from its comments. Number the body's checkbox lines from 1 in order; item `k` is
the `k`th `- [ ]` or `- [x]` line. A `- [x]` line is the operator's approval of that one ticket,
so the `tickets` skill's step asking the operator to approve the tickets does not apply to it.

Never use GitHub search for this: it lags new issues and caps its results. For each ticked item
`k`, list the tickets already filed for it in the repository the proposal names:

```sh
~/.agents/skills/retro/scripts/retro.py filed <repo> <n> <k>
```

It reads that repository's paginated issue list and returns only issues `julianthant` opened that
carry the exact body line `Retro-source: julianthant/dot-agents#<n> item <k>`, each with `missing`:
the Project 5 setup it still lacks (`Project 5` itself, then each of the Area, Start and Target
fields the Project defines). An empty list means the item has no ticket: file one with the
`tickets` skill, keeping its past case in the ticket's `Now` and the `Retro-source:` line last in the
body, then run `filed` again, which lists the new ticket at once. Never file a ticket for an item
that `filed` already lists, even one an earlier run left half set up. For every listed ticket whose
`missing` is not empty, new or old, finish the `tickets` skill's Project 5 steps on it and run
`filed` again to read the setup back.

Close the issue only when `filed` shows a ticket for every ticked item and every one of them has an
empty `missing`:

```sh
gh issue close <n> -R julianthant/dot-agents --comment "Filed: #<a>, #<b>. Unticked proposals dropped."
```

If one item has no verified ticket, leave the issue open and name the issue and item in the mail
and `worker_done`, so the orchestrator finishes it: the next retro reads only the issue you post.

## 2. Read the week's findings

Your brief gives the week's end date. The window runs from `<start>` = 7 days before it, at
`T00:00:00Z`, up to but not including `<end>` = that date at `T00:00:00Z`, so each week starts where
the last one ended. List the repositories in Project 5, then read each one's issues closed in the
window, with their `Retro:` and `REVIEW VERDICT: FIX` comments. Dates can be passed as
`YYYY-MM-DD` for midnight UTC.

```sh
~/.agents/skills/retro/scripts/retro.py repos
~/.agents/skills/retro/scripts/retro.py findings <repo> <start> <end>
~/.agents/skills/retro/scripts/retro.py rates <repo> [<repo> ...] <start> <end>
```

`repos` pages through every Project 5 item, and `findings` through the repository's whole
closed-issue list and every comment, so no repository, issue or comment is cut off. `findings` can
take a few minutes on a busy repository.

Run `rates` with the full repository list and the same dates. Put its per-route table at the
top of the proposals issue and include the counts and listed lines for unreviewed tickets,
tickets without a review cost, and unparsed lines below it.

Keep from each comment the `Retro:` line (skip `none`) and each blocking finding of a
`REVIEW VERDICT: FIX` comment. Record the issue number with each.

## 3. Group repeats and propose one fix per group

Group the findings marked `Checkable: yes` first, then consider the remaining findings.
Group findings by the mistake they share, following the `correct` skill. A group needs
findings from two or more tickets.

For each group propose one fix, at the highest level that works, in this order:

1. a guard, lint or test, in the `correct` skill's form: what it checks, the error it prints, and
   the past case (`<repo>#<n>`) it would have failed on;
2. one AGENTS.md line, only when no check can catch the class.

## 4. Post the proposals issue

Start the body file with the review rates from step 2, followed by one checkbox per proposal.
Post it to julianthant/dot-agents:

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

Record the new issue's number in the stamp file your brief names, so the next retro reads only
this issue:

```sh
jq --argjson n <n> '.issue = $n' <stamp> > <stamp>.tmp && mv <stamp>.tmp <stamp>
```

## 5. Finish

Mail the orchestrator (no `--to`), using the `--from` value your brief gives:

```sh
orca orchestration send --from <your terminal> --subject "retro proposals ready #<n>" --body "<proposal count> proposals; filed <tickets or none> from the previous retro."
```

Then send one `worker_done` naming the proposals issue and the tickets you filed.
