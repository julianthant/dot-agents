"""Serve the roadmap and the shared GitHub snapshot."""
from argparse import ArgumentParser, Namespace
import datetime
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address, ip_network
import fcntl
import json
from pathlib import Path
import re
import subprocess
import sys
from threading import Condition, Event, Thread
from time import monotonic
from urllib.parse import parse_qsl, urlencode, urlsplit

import github_poller
import sweep

REPO = "julianthant/hr-relay"
PR_FIELDS = """
  nodes {
    number title headRefName headRefOid autoMergeRequest { enabledAt } isDraft updatedAt
    closingIssuesReferences(first: 20) { nodes { number repository { nameWithOwner } } }
    baseRef {
      refUpdateRule { requiredStatusCheckContexts }
      rules(first: 50) { nodes { parameters { ... on RequiredStatusChecksParameters {
        requiredStatusChecks { context }
      } } } }
    }
    commits(last: 1) { nodes { commit { statusCheckRollup {
      contexts(first: 100) { nodes {
        ... on CheckRun { name conclusion }
        ... on StatusContext { name: context state }
      } }
    } } } }
  }
"""
PR_QUERY = """
query {
  relay: repository(owner: "julianthant", name: "hr-relay") {
    dev: pullRequests(first: 50, baseRefName: "development", states: OPEN, orderBy: {field: UPDATED_AT, direction: DESC}) {%s}
    staging: pullRequests(first: 5, baseRefName: "staging", states: OPEN, orderBy: {field: UPDATED_AT, direction: DESC}) {%s}
  }
  agents: repository(owner: "julianthant", name: "dot-agents") {
    task: pullRequests(first: 50, baseRefName: "main", states: OPEN, orderBy: {field: UPDATED_AT, direction: DESC}) {%s}
  }
}
""" % (PR_FIELDS, PR_FIELDS, PR_FIELDS)
PROJECT_QUERY = """
query { user(login: "julianthant") { projectV2(number: 5) {
  id fields(first: 100) { nodes {
    ... on ProjectV2FieldCommon { id name }
    ... on ProjectV2SingleSelectField { options { id name } }
  } }
} } }
"""
# The sweep reads issues and Project fields, so they are required: they keep this pace and skip the local hourly
# cap. PR reads and the closed-issue rebuild are optional: they alone are capped, and PR reads back off near the cap.
PRS_INTERVAL = 60
PROJECT_INTERVAL = 45
ISSUES_INTERVAL = 45
# Rows per issue page: four nested connections per issue keep 37 rows at one point.
ISSUE_PAGE = 37
PIPELINE_INTERVAL = 120
NON_REQUIRED_CHECKS = {"GitGuardian", "GitGuardian Security Checks"}
AGENT_LABELS = {"Queued": "Waiting to start", "Coding": "Writing code", "CI running": "Waiting for CI",
                "Reviewing": "In review", "Fixing": "Fixing review findings", "Needs you": "Waiting for the operator",
                "Handed off": "Handed off", "Merging": "Merging"}


def github_query(query):
    return github_poller.GraphQL().query(query)


def row(n):
    it = next((i for i in n["projectItems"]["nodes"] if i["project"]["number"] == sweep.PROJECT
               and i["project"]["owner"]["login"] == sweep.OWNER), {})
    v = lambda k: (it.get(k) or {}).get("name")
    s = n["subIssuesSummary"] or {}
    return dict(n=n["number"], t=n["title"], type=(n["issueType"] or {}).get("name"), open=n["state"] == "OPEN",
        done=n["state"] == "CLOSED" and n["stateReason"] == "COMPLETED", ms=(n["milestone"] or {}).get("title"),
        later="later" in [l["name"] for l in n["labels"]["nodes"]], parent=(n["parent"] or {}).get("number"),
        kids=n["subIssues"]["totalCount"], kidsDone=s.get("completed", 0),
        blockers=[b["number"] for b in n["blockedBy"]["nodes"] if b["state"] == "OPEN"],
        deps=[b["number"] for b in n["blockedBy"]["nodes"]],
        who=(it.get("agent") or {}).get("text"), updated=n["updatedAt"],
        status=v("status"), agent=v("stage"), agentLabel=AGENT_LABELS.get(v("stage")), area=v("area"))


def pull_requests(query=None):
    def pr(p):
        commit = p["commits"]["nodes"]
        rollup = (commit[0]["commit"]["statusCheckRollup"] or {}) if commit else {}
        base = p["baseRef"] or {}
        required = set((base.get("refUpdateRule") or {}).get("requiredStatusCheckContexts") or ())
        required.update(check["context"] for rule in base.get("rules", {}).get("nodes", [])
                        for check in (rule["parameters"] or {}).get("requiredStatusChecks", []))
        outcomes = {check["name"]: check.get("conclusion", check.get("state"))
                    for check in rollup.get("contexts", {}).get("nodes", [])
                    if check and (check["name"] in required if required else check["name"] not in NON_REQUIRED_CHECKS)}
        expected = required or outcomes.keys()
        passing = {"SUCCESS", "NEUTRAL", "SKIPPED"}
        checks = ("failing" if any(outcome not in {*passing, None, "PENDING", "EXPECTED"} for outcome in outcomes.values())
                  else "green" if expected and all(outcomes.get(name) in passing for name in expected) else "running")
        return dict(n=p["number"], t=p["title"], head=p["headRefName"], auto=p["autoMergeRequest"] is not None,
                    draft=p["isDraft"], checks=checks, updated=p["updatedAt"], sha=p["headRefOid"],
                    issues=[i["number"] for i in p["closingIssuesReferences"]["nodes"]
                            if i and i["repository"]["nameWithOwner"] == REPO])

    data = (query or github_query)(PR_QUERY)
    return {"devPrs": [pr(p) for p in data["relay"]["dev"]["nodes"]],
            "stagingPr": [pr(p) for p in data["relay"]["staging"]["nodes"]],
            "agentPrs": [pr(p) for p in data["agents"]["task"]["nodes"] if p["headRefName"].startswith("task/")]}


REFUSED = (sweep.OrcaError, OSError, ValueError, KeyError, subprocess.TimeoutExpired)


STATE = sweep.SNAPSHOT.with_name("roadmap.json")


def read_json(path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def write_json(path, data):
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, separators=(",", ":")))
    tmp.replace(path)


def render(directory=None, *, state=None):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    with STATE.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        refreshed = state is not None
        state = state if refreshed else read_json(STATE, {})
        state = {"pipeline": {}, **state}
        snap = read_json(sweep.SNAPSHOT, {"open": [], "closed": []})
        data = build(snap, state, now_rows(snap, state))
        if refreshed:
            write_json(STATE, state)
        if directory is not None:
            write_json(directory / "data.json", data)
        return data


def readiness(snap, heads):
    tickets = sweep.tickets(rows=snap["open"])
    decisions = {}
    home = Path.home()
    for name, checkout in (("hr-relay", home / "Projects/hr-relay"), ("dot-agents", home / ".agents")):
        if not any(t["repo"] == name and t["kind"] in ("Task", "Bug") for t in tickets):
            continue
        args = Namespace(repo_path=checkout, dry_run=True, holds=None, issue=None)
        try:
            decisions.update(sweep.fill(args, issues=tickets, heads=heads, emit=lambda *_: None))
        except REFUSED as e:
            print(f"roadmap {name} readiness: {e}", file=sys.stderr)
    return decisions


def card_workers(agent):
    workers = []
    for person in (agent or "").split(" · "):
        body, separator, seat = person.rpartition(" @")
        role, _, route = (body or person).partition(" ")
        if not role:
            continue
        parts = route.split()[0].split("/") if route.split() else []
        model = parts[1] if len(parts) > 1 else next(iter(parts), None)
        workers.append(dict(role=role, model=model, host=f"seat {seat}" if separator and seat else "host unknown"))
    return workers


def branch_heads():
    heads = {}
    for name in github_poller.REPOS:
        try:
            refs = subprocess.run(["git", "ls-remote", "--heads", f"https://github.com/julianthant/{name}.git"],
                                  check=True, capture_output=True, text=True, timeout=4).stdout
            heads[name] = {ref.removeprefix("refs/heads/"): sha
                           for sha, ref in (line.split() for line in refs.splitlines())}
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            raise sweep.OrcaError(f"roadmap {name} task heads: {e}") from e
    return heads


def now_rows(snap, state, *, issue_repo=None):
    tickets = sweep.tickets(rows=snap["open"])
    heads = state.get("heads", {})
    pipeline = state["pipeline"]
    pr_groups = {"hr-relay": pipeline.get("devPrs", []), "dot-agents": pipeline.get("agentPrs", [])}
    rows = {}
    for t in tickets:
        if not (t["item"] if issue_repo == "dot-agents" else t["kind"] in ("Task", "Bug")):
            continue
        n, repo, branch, phase = t["number"], t["repo"], t["branch"], t["stage"]
        repo = issue_repo or repo
        step = t["step"]
        pr = next((p for p in pr_groups[repo] if n in p["issues"] or p["head"] == branch), None)
        head = heads.get(repo, {}).get(branch)
        who = card_workers(t["agent"])
        if phase != "Reviewing":
            who = [worker for worker in who if worker["role"] != "reviewer"]
        if not (pr or who or head or phase not in (None, "Queued")):
            continue

        warning = False
        operator_action = phase == "Needs you"
        if operator_action:
            status = AGENT_LABELS[phase]
        elif phase == "Handed off":
            status = "handed off"
        elif who:
            status = "working"
        else:
            status = "no worker"
        quiet = status in ("working", "no worker")

        run = state.get("task_runs", {}).get(repo, {}).get(branch)
        run = run if head and run and run["head_sha"] == head else None
        ci_complete = run is not None and run["status"] == "completed"
        ci_failed = ci_complete and run["conclusion"] != "success"
        pr_failed = pr is not None and pr["checks"] == "failing"
        # The worker publishes this Step from its Waiting on: issue:<n> progress note.
        waiting_on_ticket = phase == "CI running" and sweep.BLOCKER.match(step or "")
        if operator_action:
            stage, warning = 2, False
        elif waiting_on_ticket:
            stage, status, warning = 1, "waiting for CI", False
        elif phase == "Fixing":
            stage = 0
        elif (pr and not pr.get("draft") and phase != "CI running") or phase == "Merging":
            stage = 3
            if pr_failed:
                warning = True
                status = "PR checks failing" if quiet else status + " · PR checks failing"
            elif quiet:
                status = ("PR checks " + pr["checks"]) if pr else "waiting for PR"
        elif ci_complete and not ci_failed:
            stage = 2
            if quiet and not any(w["role"] == "reviewer" for w in who):
                status = "waiting for review"
        elif head or phase == "CI running":
            stage = 1
            if ci_failed:
                warning = True
                status = "CI failed" if quiet else status + " · CI failed"
            elif quiet:
                status = "waiting for CI"
        else:
            stage = 2 if phase == "Reviewing" else 0
        if (t["blockers"] and not (operator_action or waiting_on_ticket or phase == "Fixing")
                and (phase in ("Merging", "Handed off") or not who)):
            status = "parked on " + ", ".join(f"#{blocker}" for blocker in t["blockers"])
            warning = ci_failed or pr_failed
            if ci_failed:
                status += " · CI failed"
            if pr_failed:
                status += " · PR checks failing"
        rows[n] = dict(stage=stage, status=status, step=step, operatorAction=operator_action,
                       who=who, warning=warning, pr={**pr, "repo": repo} if pr else None)
    return rows


def area_names(meta):
    return [o["name"] for o in meta.get("fields", {}).get("Area", {}).get("options", [])]


def stamp():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def build(snap, state, live):
    issues = sorted(snap["open"], key=lambda n: n["updatedAt"], reverse=True) + snap["closed"][:sweep.CLOSED_KEPT]
    rows = [row(n) for n in issues]
    decisions = state.get("readiness", {})
    for r in rows:
        r["now"] = live.get(r["n"])
        if r["open"] and r["type"] in ("Task", "Bug"):
            reason = decisions.get(str(r["n"]), "readiness unavailable")
            r.update(ready=reason is None, holdReason=reason)
    areas = state.get("areas")
    if areas is None:
        areas = area_names(read_json(sweep.PROJECT_CACHE, {}))
    last_sweep = read_json(sweep.SNAPSHOT.with_name(sweep.SCHEDULE_STATUS), None)
    agent_issues = state.get("agent_issues", [])
    agent_live = now_rows({"open": agent_issues}, state, issue_repo="dot-agents")
    agent_rows = [{**row(n), "repo": "dot-agents", "now": agent_live[n["number"]]}
                  for n in agent_issues if n["number"] in agent_live]
    return {"generated": stamp(), "githubFetchedAt": state.get("githubFetchedAt"), "areas": areas,
            "milestones": state.get("milestones", []), "issues": rows, "agentIssues": agent_rows,
            "pipeline": state["pipeline"], "tick": last_sweep}


def pipeline(poller):
    """Release data changes slowly and shares the REST budget with runs."""
    def api(path, select):
        return github_poller.conditional(poller.cache, f"repos/{REPO}/{path}", select, poller.rest.poll)

    release = api("releases?per_page=1", lambda rows: {"tagName": rows[0]["tag_name"],
                                                     "publishedAt": rows[0]["published_at"]} if rows else None)
    if release is None:
        main_date = api("commits/main", lambda result: result.get("commit", {}).get("committer", {}).get("date"))
        release = {"tagName": None, "publishedAt": main_date}
    since = (release["publishedAt"] or "2026-01-01")[:10]
    search = "search/issues?" + urlencode({"per_page": 1, "q": f"repo:{REPO} is:pr is:merged base:development merged:>{since}"})
    merged = github_poller.conditional(poller.cache, search, lambda value: value["total_count"], poller.rest.poll)
    stages = dict(mergedSinceRelease=merged,
                  devAheadOfStaging=api("compare/staging...development?per_page=1", lambda result: result["ahead_by"]),
                  devAheadOfMain=api("compare/main...development?per_page=1", lambda result: result["ahead_by"]),
                  release=release)
    return {"pipeline": stages, "milestones": api("milestones?state=open&per_page=50", lambda rows: [m["title"] for m in rows])}


def project(query):
    data = query(PROJECT_QUERY)["user"]["projectV2"]
    return {"id": data["id"], "fields": {field["name"]: field for field in data["fields"]["nodes"]}}


def poll_project(poller):
    meta = project(partial(poller.graphql.query, required=True))
    sweep.PROJECT_CACHE.parent.mkdir(parents=True, exist_ok=True)
    write_json(sweep.PROJECT_CACHE, meta)
    poller.set("project", meta)


def poll_issues(poller):
    def query_page(query, *args, repo="hr-relay"):
        query = query.replace("issues(first:50,", f"issues(first:{ISSUE_PAGE},", 1)
        rebuild = "states=CLOSED" in args and not any(arg.startswith("since=") for arg in args)
        return poller.graphql.query(query.replace('name:"hr-relay"', f'name:"{repo}"', 1), *args, required=not rebuild)

    snap = sweep.refresh_snapshot(query_page)
    poller.samples["issues"] = github_poller.Sample(snap, snap["fetched"])
    poller.set("agent-issues", sweep.issue_nodes("OPEN", query=partial(query_page, repo="dot-agents")))
    # The optional closed-issue rebuild runs only after the required reads have published.
    if rebuilt := sweep.rebuild_closed(query_page):
        poller.samples["issues"] = github_poller.Sample(rebuilt, rebuilt["fetched"])


def worker_detail(poller, source, query):
    repo, number = query.get("repo"), query.get("number", "")
    if repo not in github_poller.REPOS or not re.fullmatch(r"[1-9][0-9]{0,8}", number):
        raise ValueError("expected a fleet repo and a positive issue or PR number")
    if source == "comments":
        page = query.get("page", "1")
        if not re.fullmatch(r"[1-9][0-9]{0,5}", page):
            raise ValueError("expected a positive comment page")
        sample = poller.demand_sample(f"repos/{github_poller.OWNER}/{repo}/issues/{number}/comments?per_page=100&page={page}")
        if sample.data is None:
            sample = github_poller.Sample(None)
        else:
            fields = ("id", "body", "html_url", "author_association")
            sample = github_poller.Sample([{k: row[k] for k in fields} for row in sample.data], sample.at)
    else:
        sample = poller.numbered_sample((source, repo, int(number)))
    return sample.answer(poller.clock())


def numbered_details(query, keys):
    issue = """state timelineItems(last:1,itemTypes:[CLOSED_EVENT]) { nodes {
      ... on ClosedEvent { closer { ... on PullRequest { number repository { nameWithOwner } } } }
    }}"""
    prs = """state headRefOid mergeStateStatus mergeCommit { oid } autoMergeRequest { enabledAt }
      commits(last:1) { nodes { commit { statusCheckRollup { contexts(first:100) {
        pageInfo { hasNextPage }
        nodes {
          ... on CheckRun { name conclusion url:detailsUrl required:isRequired(pullRequestNumber:%d) }
          ... on StatusContext { name:context state url:targetUrl required:isRequired(pullRequestNumber:%d) }
        }
      } } } } }"""
    fields = []
    for i, (source, repo, number) in enumerate(keys):
        field = f"issue(number:{number}) {{ {issue} }}" if source == "issue" else (
            f"pullRequest(number:{number}) {{ {prs % (number, number)} }}")
        fields.append(f'item{i}:repository(owner:"{github_poller.OWNER}",name:"{repo}") {{ row:{field} }}')
    data = query("query { " + " ".join(fields) + " }", allow_missing=True)
    rows = {}
    for i, key in enumerate(keys):
        row = (data[f"item{i}"] or {}).get("row")
        if row is None:
            rows[key] = None
        elif key[0] == "issue":
            events = row["timelineItems"]["nodes"]
            closer = events[-1]["closer"] if events and row["state"] == "CLOSED" else None
            rows[key] = {"state": row["state"], "closedByPullRequest": closer or None}
        else:
            commits = row.pop("commits")["nodes"]
            rollup = commits[-1]["commit"]["statusCheckRollup"] if commits else None
            contexts = rollup["contexts"] if rollup else {"nodes": [], "pageInfo": {"hasNextPage": False}}
            rows[key] = {**row, "requiredChecksComplete": not contexts["pageInfo"]["hasNextPage"],
                         "requiredChecks": [{"name": c["name"], "outcome": c.get("conclusion", c.get("state")),
                                             "url": c["url"]} for c in contexts["nodes"] if c and c.get("required")]}
    return rows


def executed_full_run(poller):
    """The newest development full run whose `full` job ran, with that job's conclusion.

    A run whose `decide` job skipped (CI busy, or a full run within 6 hours) succeeds without testing anything.
    """
    root = f"repos/{github_poller.OWNER}/hr-relay/actions"
    pending = 0
    try:
        listing = poller.demand_sample(f"{root}/workflows/{sweep.FULL_RUN_WORKFLOW}/runs?"
                                       f"branch={sweep.FULL_RUN_BRANCH}&per_page=100").data
        for run in sorted(github_poller.runs(listing) if listing else (), key=github_poller.run_order, reverse=True):
            if run["event"] not in ("schedule", "workflow_dispatch") or run["status"] != "completed":
                continue
            key = run["id"], run["run_attempt"]
            if key not in poller.full_jobs:
                if pending >= 10:  # a few lookups at a time leave the demand queue room for others
                    continue
                # A completed attempt's jobs never change, so each is read once and remembered.
                jobs = poller.demand_sample(f"{root}/runs/{key[0]}/attempts/{key[1]}/jobs?per_page=100").data
                if jobs is None:
                    pending += 1
                    continue
                poller.full_jobs[key] = next((j["conclusion"] for j in jobs["jobs"] if j["name"] == "full"), None)
            if poller.full_jobs[key] in ("success", "failure"):
                return dict(status=run["status"], conclusion=poller.full_jobs[key], createdAt=run["created_at"],
                            headSha=run["head_sha"], url=run["html_url"])
    except github_poller.Unavailable:
        return None
    return None


def board_state(poller, snap):
    samples = poller.samples.copy()
    pages = poller.pages.copy()
    times = [samples["prs"].at, samples["heads"].at, snap.get("fetched"), *(page.at for page in pages.values())]
    oldest = min(times) if all(at is not None for at in times) else None
    heads = samples["heads"].data or {}
    latest = {}
    for repo, page in pages.items():
        workflow, event = github_poller.task_workflow(repo)
        latest[repo] = {}
        for run in page.data or ():
            if run["event"] == event and github_poller.workflow_matches(run, workflow):
                latest[repo].setdefault(run["head_branch"], run)
    full_run = executed_full_run(poller)
    fields = samples["pipeline"].data or {}
    meta = samples["project"].data
    data = {**fields, "heads": heads, "areas": area_names(meta) if meta is not None else None, "task_runs": latest,
            "agent_issues": samples["agent-issues"].data or [],
            "pipeline": {**fields.get("pipeline", {}), **(samples["prs"].data or {}),
                         "cuts": sorted((name for name in heads.get("hr-relay", {}) if name.startswith("cut/")), reverse=True),
                         "fullRun": full_run},
            "githubFetchedAt": (datetime.datetime.fromtimestamp(oldest, datetime.timezone.utc).isoformat()
                                if oldest else None)}
    return data, oldest


def publish_board(poller, directory):
    snap = read_json(sweep.SNAPSHOT, {"open": [], "closed": []})
    data, oldest = board_state(poller, snap)
    if oldest and poller.clock() - oldest <= github_poller.STALE_SECONDS:
        data["readiness"] = {str(number): reason for number, reason in readiness(snap, data["heads"]).items()}
    return render(directory, state=data)


class BoardStream:
    def __init__(self):
        self.changed = Condition()
        self.data = self.frame = None

    def publish(self, data):
        frame = b"data: " + json.dumps(data, separators=(",", ":")).encode() + b"\n\n"
        with self.changed:
            self.data, self.frame = data, frame
            self.changed.notify_all()

    def next_frame(self, previous):
        with self.changed:
            self.changed.wait_for(lambda: self.frame is not previous, timeout=5)
            return self.frame


def file_version(path):
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat.st_ino, stat.st_mtime_ns


def board_observer(poller, stream):
    paths = (sweep.SNAPSHOT, sweep.PROJECT_CACHE, sweep.SNAPSHOT.with_name(sweep.SCHEDULE_STATUS), STATE)
    versions = samples = None
    previous = None
    next_render = 0

    def observe():
        nonlocal versions, samples, previous, next_render
        current_files = tuple(file_version(path) for path in paths)
        current_samples = (*poller.samples.values(), *poller.pages.values())
        sampled = samples is None or any(old is not new for old, new in zip(samples, current_samples))
        now = monotonic()
        if not sampled and versions == current_files and now < next_render:
            return

        # Fast local projection. The periodic publisher does the slower readiness scan.
        snap = read_json(sweep.SNAPSHOT, {"open": [], "closed": []})
        state, _ = board_state(poller, snap)
        state["readiness"] = read_json(STATE, {}).get("readiness", {})
        data = build(snap, state, now_rows(snap, state))
        generated = data.pop("generated")
        status = poller.status()
        health = (status["limitedUntil"], status["graphql"]["limitedUntil"],
                  tuple((name, source["stale"]) for name, source in status["sources"].items()))
        if sampled or previous != (data, health):
            stream.publish({**data, "generated": generated, "githubStatus": status})
        versions, samples, previous, next_render = current_files, current_samples, (data, health), now + 5

    return observe


def make_server(directory, bind, port, poller=None, stream=None):
    poller = poller or github_poller.Poller()
    address = ip_address(bind)
    if address.version != 4 or not (address.is_loopback or address in ip_network("100.64.0.0/10")):
        raise ValueError("bind to loopback or the Mac's Tailscale IPv4 address")

    class Handler(SimpleHTTPRequestHandler):
        def parse_request(self):
            if not super().parse_request():
                return False
            hosts = self.headers.get_all("Host", [])
            names = {bind, "localhost"} if address.is_loopback else {bind}
            port = self.server.server_port
            allowed = {f"{name}:{port}" for name in names}
            if port == 80:
                allowed.update(names)
            if len(hosts) == 1 and hosts[0].lower() in allowed:
                return True
            self.send_error(400, "Invalid Host")
            return False

        def log_request(self, code="-", size="-"):
            if str(code).startswith(("4", "5")):
                super().log_request(code, size)

        def send_json(self, body, code=200):
            payload = json.dumps(body, separators=(",", ":")).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def send_events(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.connection.settimeout(10)
            previous = None
            try:
                while True:
                    frame = stream.next_frame(previous)
                    self.wfile.write(b": keepalive\n\n" if frame is previous else frame)
                    previous = frame
            except (ConnectionError, TimeoutError):
                pass

        def do_GET(self):
            path = urlsplit(self.path)
            source = path.path.strip("/")
            query = dict(parse_qsl(path.query))
            if source == "events" and stream is not None:
                return self.send_events()
            if source == "status":
                return self.send_json(poller.status())
            if source == "run":
                try:
                    return self.send_json(github_poller.read_run(sweep.SNAPSHOT.with_name("run.json")))
                except github_poller.Unavailable as e:
                    return self.send_json({"error": str(e)}, 503)
            if source == "data.json":
                data = stream.data if stream is not None else None
                if data is None:
                    data = read_json(directory / "data.json", None)
                if data is None:
                    data = {"areas": [], "issues": [], "githubFetchedAt": None, "pipeline": {}}
                return self.send_json({**data, "githubStatus": poller.status()})
            if source == "issues":
                snap = read_json(sweep.SNAPSHOT, None)
                if snap is not None:
                    data = snap
                    if number := query.get("number"):
                        if not re.fullmatch(r"[0-9]{1,10}", number):
                            return self.send_json({"error": "invalid issue number"}, 400)
                        data = next((row for row in snap["open"] + snap["closed"] if row["number"] == int(number)), None)
                    return self.send_json(github_poller.Sample(data, snap.get("fetched") or None).answer(poller.clock()))
            if source == "agent-issues" and "number" in query:
                number = query["number"]
                if not re.fullmatch(r"[1-9][0-9]{0,8}", number):
                    return self.send_json({"error": "invalid issue number"}, 400)
                sample = poller.samples[source]
                data = next((row for row in sample.data or () if row["number"] == int(number)), None)
                return self.send_json(github_poller.Sample(data, sample.at).answer(poller.clock()))
            if source in ("issue", "comments") or (source == "prs" and "number" in query):
                try:
                    return self.send_json(worker_detail(poller, source, query))
                except ValueError as e:
                    return self.send_json({"error": str(e)}, 400)
                except github_poller.Unavailable as e:
                    return self.send_json({"error": str(e)}, 503)
            if source in ("runs", "jobs", "prs", "heads", "issues", "project", "agent-issues"):
                try:
                    self.send_json(poller.read(source, query))
                except ValueError as e:
                    self.send_json({"error": str(e)}, 400)
                except github_poller.Unavailable as e:
                    self.send_json({"error": str(e)}, 503)
                return
            super().do_GET()

    return ThreadingHTTPServer((bind, port), partial(Handler, directory=directory))


def schedule_graphql(poller, stop):
    poller.schedule(stop, PRS_INTERVAL, lambda: poller.set("prs", pull_requests(poller.graphql.query)), budget=poller.graphql)
    poller.schedule(stop, PROJECT_INTERVAL, lambda: poll_project(poller))
    poller.schedule(stop, ISSUES_INTERVAL, lambda: poll_issues(poller))
    poller.schedule(stop, 30, lambda: poller.poll_numbered(partial(numbered_details, poller.graphql.query)),
                    budget=poller.graphql)


def serve(directory, bind, port):
    if bind != "127.0.0.1":
        addresses = subprocess.check_output(["tailscale", "ip", "-4"], text=True, timeout=5).split()
        if bind not in addresses:
            raise ValueError("the configured address is absent from this Mac's Tailscale interface")
    poller = github_poller.Poller()
    stop = Event()
    stream = BoardStream()
    with make_server(directory, "127.0.0.1", port, poller, stream) as loopback:
        tailnet = make_server(directory, bind, port, poller, stream) if bind != "127.0.0.1" else None
        if tailnet:
            Thread(target=tailnet.serve_forever, daemon=True).start()
        poller.schedule(stop, github_poller.RUN_INTERVAL, poller.poll_runs, budget=poller.rest)
        poller.schedule(stop, 5, poller.poll_details, budget=poller.rest)
        schedule_graphql(poller, stop)
        poller.schedule(stop, 10, lambda: poller.set("heads", branch_heads()))
        poller.schedule(stop, PIPELINE_INTERVAL, lambda: poller.set("pipeline", pipeline(poller)), budget=poller.rest)
        poller.schedule(stop, 5, lambda: publish_board(poller, directory))
        poller.schedule(stop, 0.25, board_observer(poller, stream))
        try:
            loopback.serve_forever()
        finally:
            stop.set()
            if tailnet:
                tailnet.shutdown()
                tailnet.server_close()


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("mode", nargs="?", choices=("local", "serve"), default="local")
    parser.add_argument("--directory", type=Path, help="serve this directory or write data.json here")
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8790)
    args = parser.parse_args()
    if args.mode == "serve":
        if args.directory is None:
            parser.error("serve requires --directory")
        serve(args.directory, args.bind, args.port)
    else:
        data = render(args.directory)
        if args.directory is None:
            json.dump(data, sys.stdout, separators=(",", ":"))


if __name__ == "__main__":
    main()
