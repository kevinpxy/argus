#!/usr/bin/env python3
"""Run one host-owned queue task and immediately refill its queue.

The scheduler remains the source of truth for claims and leases. This helper
only executes a task's frozen checkCommand, records the result, and exits so a
host can launch the next worker immediately. It never retries a failed task
implicitly.
"""
from __future__ import annotations
import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from scheduler import Queue


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("plan", type=Path)
    parser.add_argument("state", type=Path)
    parser.add_argument("--leases", type=Path, required=True)
    parser.add_argument("--worker", required=True)
    parser.add_argument("--cwd", type=Path)
    args = parser.parse_args()
    queue = Queue(args.plan, args.state, args.leases)
    claim = queue.operate("claim", worker=args.worker)
    if claim is None:
        print(json.dumps({"status": "IDLE"}, ensure_ascii=False))
        return 0
    command = claim.get("checkCommand")
    if not isinstance(command, str) or not command.strip():
        queue.operate("finish", task_id=claim["taskId"], token=claim["token"],
                      outcome="failed", stopped=True,
                      evidence="missing checkCommand")
        print(json.dumps({"status": "FAILED", "taskId": claim["taskId"],
                          "reason": "missing checkCommand"}, ensure_ascii=False))
        return 2
    result = subprocess.run(command, shell=True, cwd=args.cwd, check=False,
                            capture_output=True, text=True)
    evidence = {"command": command, "returncode": result.returncode,
                "stdout": result.stdout[-4000:], "stderr": result.stderr[-4000:]}
    outcome = "completed" if result.returncode == 0 else "failed"
    queue.operate("finish", task_id=claim["taskId"], token=claim["token"],
                  outcome=outcome, stopped=True, evidence=json.dumps(evidence, ensure_ascii=False))
    print(json.dumps({"status": "PASSED" if outcome == "completed" else "FAILED",
                      "taskId": claim["taskId"], "attempt": claim["attempt"],
                      "returncode": result.returncode}, ensure_ascii=False))
    return 0 if outcome == "completed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
