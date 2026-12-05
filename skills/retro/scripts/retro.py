#!/usr/bin/env python3
"""Read retro inputs from GitHub's paginated REST listings; the search API is incomplete and lags."""
import argparse
import json
import re
import subprocess
from datetime import datetime

TRUSTED = "julianthant"
HOME = "julianthant/dot-agents"
PROJECT = 5
REQUIRED = ("Area", "Start", "Target")
REVIEW_COST = re.compile(r"^Review cost: (.+), ([0-9]+) FIX rounds$")
CHECKABLE = re.compile(r"Checkable: (yes \((lint|test|guard|evidence script)\)|no)$")


def gh(*args):
    return json.loads(subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout)


def listing(path):
    """Every item of a paginated REST list, pull requests dropped."""
    return [item for page in gh("api", "--paginate", "--slurp", path) for item in page
            if "pull_request" not in item]


def when(ts):
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", ts):
        ts += "T00:00:00Z"
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def findings(repo, start, end):
    """Issues closed in [start, end) with their Retro: and REVIEW VERDICT: FIX comments."""
    # since= filters on updated_at, which is never earlier than closed_at, so no closed issue is missed.
    out = []
    for issue in listing(f"repos/{repo}/issues?state=closed&since={start}&per_page=100"):
        if not when(start) <= when(issue["closed_at"]) < when(end) or not issue["comments"]:
            continue
        bodies = [c["body"] for c in listing(f"repos/{repo}/issues/{issue['number']}/comments?per_page=100")
                  if c["body"].startswith("REVIEW VERDICT: FIX") or "Retro:" in c["body"]]
        if bodies:
            out.append({"number": issue["number"], "title": issue["title"], "comments": bodies})
    return out


def rates(repositories, start, end):
    """Count trusted review outcomes and checkability for tickets closed in [start, end)."""
    results = {}
    unreviewed = no_cost = unparsed = 0
    unparsed_lines = []
    for repo in repositories:
        for issue in listing(f"repos/{repo}/issues?state=closed&since={start}&per_page=100"):
            if not when(start) <= when(issue["closed_at"]) < when(end):
                continue
            comments = listing(f"repos/{repo}/issues/{issue['number']}/comments?per_page=100")
            trusted_comments = [item for item in comments
                                if item.get("author_association") in ("OWNER", "MEMBER", "COLLABORATOR")]
            cost_lines = [line.strip() for item in trusted_comments for line in item["body"].splitlines()
                          if line.strip().startswith("Review cost:")]
            if not cost_lines:
                no_cost += 1
                continue
            if len(cost_lines) != 1 or not (match := REVIEW_COST.fullmatch(cost_lines[0])):
                unparsed += 1
                unparsed_lines.extend(f"{repo}#{issue['number']}: {line}" for line in cost_lines)
                continue
            route, rounds = match[1], int(match[2])
            if route == "none":
                unreviewed += 1
                continue
            row = results.setdefault(route, {"tickets": 0, "fixed": 0, "blockers": 0,
                                             "checkable": 0, "not_checkable": 0})
            row["tickets"] += 1
            row["fixed"] += rounds > 0
            for item in trusted_comments:
                lines = item["body"].splitlines()
                if not lines or not lines[0].startswith("REVIEW VERDICT: FIX"):
                    continue
                blockers = lines[1:]
                if "Non-blocking findings:" in blockers:
                    blockers = blockers[:blockers.index("Non-blocking findings:")]
                findings = [line for line in blockers if line.lstrip().startswith(("1.", "2.", "3.", "4.", "5.",
                                                                                   "6.", "7.", "8.", "9."))]
                for finding in findings:
                    row["blockers"] += 1
                    marker = CHECKABLE.search(finding)
                    if marker and marker[1].startswith("yes"):
                        row["checkable"] += 1
                    elif marker:
                        row["not_checkable"] += 1
                    else:
                        unparsed += 1
                        unparsed_lines.append(f"{repo}#{issue['number']}: {finding}")
    return results, unreviewed, no_cost, unparsed, unparsed_lines


def display_rates(repositories, start, end):
    rows, unreviewed, no_cost, unparsed, unparsed_lines = rates(repositories, start, end)
    print("| Reviewer route | Tickets reviewed | Tickets with FIX | FIX rate | Blocking findings | Checkable yes | Checkable no |")
    print("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")
    for route, row in sorted(rows.items()):
        percent = round(100 * row["fixed"] / row["tickets"])
        print(f"| {route} | {row['tickets']} | {row['fixed']} | {percent}% | {row['blockers']} | "
              f"{row['checkable']} | {row['not_checkable']} |")
    print(f"Unreviewed tickets: {unreviewed}")
    print(f"Tickets without review cost: {no_cost}")
    print(f"Unparsed lines: {unparsed}")
    for line in unparsed_lines:
        print(line)


def repos():
    """Every repository with an item in Project 5, read page by page."""
    pages = gh("api", "graphql", "--paginate", "--slurp", "-f", "query=query($endCursor:String){user(login:\"%s\")"
               "{projectV2(number:%d){items(first:100,after:$endCursor){pageInfo{hasNextPage endCursor}"
               "nodes{content{... on Issue{repository{nameWithOwner}} ... on PullRequest{repository{nameWithOwner}}}}}}}}"
               % (TRUSTED, PROJECT))
    return sorted({node["content"]["repository"]["nameWithOwner"]
                   for page in pages for node in page["data"]["user"]["projectV2"]["items"]["nodes"]
                   if (node.get("content") or {}).get("repository")})


def filed(repo, source, item):
    """Tickets the trusted account filed for one ticked item, each with the Project 5 setup it still lacks."""
    marker = f"Retro-source: {HOME}#{source} item {item}"
    since = gh("api", f"repos/{HOME}/issues/{source}")["created_at"]
    fields = gh("api", "graphql", "-f", "query={user(login:\"%s\"){projectV2(number:%d)"
                "{fields(first:100){nodes{... on ProjectV2FieldCommon{name}}}}}}" % (TRUSTED, PROJECT))
    present = {f.get("name") for f in fields["data"]["user"]["projectV2"]["fields"]["nodes"]}
    # The fields the tickets skill sets; one the Project does not define cannot be set.
    required = [f for f in REQUIRED if f in present]
    out = []
    for issue in listing(f"repos/{repo}/issues?state=all&creator={TRUSTED}&since={since}&per_page=100"):
        if issue["user"]["login"] != TRUSTED or marker not in (issue["body"] or "").splitlines():
            continue
        owner, name = repo.split("/")
        items = gh("api", "graphql", "-F", f"owner={owner}", "-F", f"name={name}", "-F", f"n={issue['number']}", "-f",
                   "query=query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){issue(number:$n)"
                   "{projectItems(first:50){nodes{project{number owner{... on User{login}}} fieldValues(first:50){nodes{"
                   "... on ProjectV2ItemFieldSingleSelectValue{name field{... on ProjectV2FieldCommon{name}}} "
                   "... on ProjectV2ItemFieldDateValue{date field{... on ProjectV2FieldCommon{name}}}}}}}}}}")
        nodes = [n for n in items["data"]["repository"]["issue"]["projectItems"]["nodes"]
                 if n["project"]["number"] == PROJECT and n["project"]["owner"].get("login") == TRUSTED]
        if nodes:
            values = {v["field"]["name"] for v in nodes[0]["fieldValues"]["nodes"]
                      if v.get("field") and (v.get("name") or v.get("date"))}
            missing = [f for f in required if f not in values]
        else:
            missing = [f"Project {PROJECT}", *required]
        out.append({"number": issue["number"], "url": issue["html_url"], "missing": missing})
    return out


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("repos", help="every repository with an item in Project 5")
    f = sub.add_parser("findings", help="closed issues in [start, end) with their retro comments")
    f.add_argument("repo")
    f.add_argument("start", help="UTC timestamp, e.g. 2026-11-24T00:00:00Z")
    f.add_argument("end", help="UTC timestamp, exclusive")
    t = sub.add_parser("filed", help="tickets already filed for one ticked item")
    t.add_argument("repo")
    t.add_argument("source", type=int, help="the previous retro issue number")
    t.add_argument("item", type=int)
    r = sub.add_parser("rates", help="review and checkability counts by reviewer route")
    r.add_argument("repositories", help="comma-separated repository names")
    r.add_argument("start")
    r.add_argument("end")
    a = p.parse_args(argv)
    result = (repos() if a.cmd == "repos" else findings(a.repo, a.start, a.end) if a.cmd == "findings"
              else filed(a.repo, a.source, a.item) if a.cmd == "filed" else None)
    if a.cmd == "rates":
        display_rates(a.repositories.split(","), a.start, a.end)
    else:
        print(json.dumps(result, indent=1))


if __name__ == "__main__":
    main()
