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

For each ticked item `k`, first look for its ticket, which carries the line
`Retro-source: julianthant/dot-agents#<n> item <k>` in its body:

```sh
gh issue list -R <repo> --state all --search '"Retro-source: julianthant/dot-agents#<n> item <k>" in:body' --json number,body
```

Count a result only when its body really holds that exact line. With none, file the ticket with the
`tickets` skill in the repository the proposal names, keeping its past case in the ticket's `Now`
and the `Retro-source:` line last in the body; then run the search again until it finds the new
ticket (search can lag a minute). Never file a second ticket for an item that already has one.

Close the issue only when every ticked item has a ticket found this way:

```sh
gh issue close <n> -R julianthant/dot-agents --comment "Filed: #<a>, #<b>. Unticked proposals dropped."
```

If one item has no verified ticket, leave the issue open and name the issue and item in the mail
and `worker_done`, so the orchestrator finishes it: the next retro reads only the issue you post.

## 2. Read the week's findings

List the repositories in Project 5, then read the issues each closed in the 7 days ending today
(UTC):

```sh
gh project item-list 5 --owner julianthant --format json --limit 1000 --jq '[.items[].content.repository] | unique'
gh issue list -R <repo> --state closed --search "closed:<start>..<end>" --limit 1000 --json number,title,comments --jq '[.[] | {number, title, comments: [.comments[].body | select(startswith("REVIEW VERDICT: FIX") or contains("Retro:"))]} | select(.comments | length > 0)]'
```

GitHub search returns at most 1000 issues per query. When a query returns 1000, run it again one
day at a time (`closed:<day>..<day>`) so every issue in the window is read. An issue with 100 or
more comments may be cut short: read it whole with `gh issue view <n> -R <repo> --comments`.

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
