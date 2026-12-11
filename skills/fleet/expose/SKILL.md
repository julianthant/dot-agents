---
name: expose
description: >-
  Use this skill when planning work for other agents, writing tickets or briefs, or deciding which
  skills a worker should load: it prints every exposed technical skill with its full description and
  path, so none is missed. Run it before naming skills on a ticket; not for loading or running those
  skills yourself.
---

# expose

Goal: name only skills this script prints, so a worker is not given a skill it cannot load.

From the project root, run `python3 <this skill's folder>/scripts/expose.py`. It prints the name, full description and `SKILL.md` path of every skill whose `metadata.exposed` is `"true"`, from `~/.agents/skills` and the project's `.agents/skills` by default; repeat `--root <dir>` for other locations. Read all of the output. Pick from that list only, by exact name. If it exits non-zero, report the files named on stderr and use the rest of the list.
