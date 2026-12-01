import argparse
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import tick

URL = "https://github.com/julianthant/hr-relay/actions/runs/{}"

with TemporaryDirectory() as tmp:
    stamp = Path(tmp) / "full-run.json"
    opts = argparse.Namespace(anchor="term_anchor", run="run_fleet")
    runs, starts = {}, []

    def read(source, **query):
        if "id" in query:
            return runs[query["id"]]
        return []

    def start(cfg, role, issue, host, route, **kw):
        starts.append(dict(role=role, issue=issue, host=host, route=route, **kw))
        return dict(label="Seat", route=route, dispatch="ctx_signal", terminal="term_signal")

    def tick_once(now, dispatched=None):
        with (patch.object(tick, "FULL_RUN_STAMP", stamp), patch.object(tick.github_poller, "read", side_effect=read),
              patch.object(tick, "command", return_value=dispatched or ""),
              patch.object(tick, "supervisor", return_value=(["--from", opts.anchor, "--run", opts.run], opts.run)),
              patch.object(tick.fleet_seat, "start", side_effect=start),
              patch.object(tick.fleet_seat.account_usage, "load_config", return_value={}),
              redirect_stdout(io.StringIO())):
            tick.signal_tick(opts, Path(tmp) / "hr-relay")
            tick.full_run_tick(now)

    # The dispatch records its run id; a red run starts exactly one signal worker.
    tick_once(10_000, dispatched=URL.format(111) + "\n")
    assert json.loads(stamp.read_text())["run"] == 111
    runs["111"] = {"id": 111, "status": "in_progress", "conclusion": None, "html_url": URL.format(111)}
    tick_once(10_100)
    assert starts == []
    runs["111"] = dict(runs["111"], status="completed", conclusion="failure")
    tick_once(10_200)
    assert len(starts) == 1, starts
    started = starts[0]
    assert started["role"] == "research" and started["issue"] is None and started["host"] == "local"
    assert started["candidates"] == tick.fleet_seat.routes_for("loop_worker", started["route"])
    assert started["route"] == tuple(tick.fleet_seat.LIM["chains"]["loop_worker"][0].split("/"))
    args = started["worker_args"]
    spec = args[args.index("--spec") + 1]
    assert "signal" in spec and "111" in spec and "julianthant/hr-relay" in spec
    assert args[:4] == ["--from", "term_anchor", "--run", "run_fleet"]
    assert args[-2:] == ["--worktree", "path:" + str(Path(tmp) / "hr-relay")]
    tick_once(10_300)
    assert len(starts) == 1, "a second tick must not start another signal worker"

    # A green run starts none, and a run without a recorded id starts none.
    tick_once(20_000, dispatched=URL.format(222))
    runs["222"] = {"id": 222, "status": "completed", "conclusion": "success", "html_url": URL.format(222)}
    tick_once(20_100)
    tick_once(20_200)
    assert len(starts) == 1, starts
    tick_once(30_000, dispatched="")
    tick_once(30_100)
    assert len(starts) == 1 and "run" not in json.loads(stamp.read_text())

    # A failed start is retried on the next tick rather than forgotten.
    tick_once(40_000, dispatched=URL.format(333))
    runs["333"] = {"id": 333, "status": "completed", "conclusion": "failure", "html_url": URL.format(333)}
    real = start
    start = lambda *a, **kw: (_ for _ in ()).throw(tick.fleet_seat.NoSeat(["busy"]))
    try:
        tick_once(40_100)
    except tick.fleet_seat.NoSeat:
        pass
    start = real
    assert len(starts) == 1
    tick_once(40_200)
    assert len(starts) == 2 and "333" in starts[1]["worker_args"][starts[1]["worker_args"].index("--spec") + 1]

print("test_signal ok")
