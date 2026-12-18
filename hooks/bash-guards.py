#!/usr/bin/env python3

import contextlib
import importlib.util
import io
import json
import sys
from pathlib import Path

GUARDS = ("repeat-failure-guard.py", "ci-wait.py", "no_local_tests.py")


def run_guard(name, event):
    module_name = name.removesuffix(".py").replace("-", "_")
    spec = importlib.util.spec_from_file_location(module_name, Path(__file__).with_name(name))
    module = importlib.util.module_from_spec(spec)
    output = io.StringIO()
    sys.stdin = io.StringIO(event)
    with contextlib.redirect_stdout(output):
        spec.loader.exec_module(module)
        module.main()
    return output.getvalue().strip()


def combined(outputs):
    if len(outputs) == 1:
        return outputs[0]
    reasons = [json.loads(output)["hookSpecificOutput"]["permissionDecisionReason"] for output in outputs]
    return json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": " ".join(reasons),
    }})


def main():
    event = sys.stdin.read()
    outputs = []
    failed = False
    for name in GUARDS:
        try:
            output = run_guard(name, event)
        except Exception:
            import traceback

            traceback.print_exc()
            failed = True
            continue
        if output:
            outputs.append(output)
    if outputs:
        print(combined(outputs))
    elif failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
