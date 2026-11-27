#!/usr/bin/env python3
"""Start or stop the run's Appium server; the server log is execution evidence.

Usage:
  python3 appium_server.py start <mobile-private.json> <runDir> [--appium <bin>] [--timeout <s>]
  python3 appium_server.py stop <runDir>
start: REUSED when appium.serverUrl already answers /status (that server is never stopped by this script);
STARTED after /status answers; BLOCKED (exit 2) when the binary is missing or the server never got ready.
stop: only stops a server this script started for the run.
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time
from urllib.parse import urlparse
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "argus/scripts"))
from common import write_json_atomic  # noqa: E402

STATE = "evidence/appium/server.json"
LOG = "evidence/appium/server.log"


def ready(url):
    try:
        with urlopen(url.rstrip("/") + "/status", timeout=2) as response:
            return response.status == 200
    except OSError:
        return False


def start(args):
    url = json.loads(args.config.read_text())["appium"]["serverUrl"]
    if ready(url):
        return 0, {"status": "REUSED", "serverUrl": url}
    binary = shutil.which(args.appium) or (args.appium if Path(args.appium).is_file() else None)
    if not binary:
        return 2, {"status": "BLOCKED", "reason": "appium not found; install it with user consent (references/appium.md)"}
    parsed = urlparse(url)
    log = args.run_dir / LOG
    log.parent.mkdir(parents=True, exist_ok=True)
    process = subprocess.Popen([binary, "--address", parsed.hostname, "--port", str(parsed.port or 4723),
                                "--log", str(log), "--log-timestamp"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    deadline = time.monotonic() + args.timeout
    while time.monotonic() < deadline and process.poll() is None and not ready(url):
        time.sleep(0.3)
    if process.poll() is not None or not ready(url):
        if process.poll() is None:
            process.terminate()
            process.wait(10)
        return 2, {"status": "BLOCKED", "reason": "appium server did not become ready", "logRef": LOG}
    write_json_atomic(args.run_dir / STATE, {"pid": process.pid, "serverUrl": url, "logRef": LOG,
                                             "startedAt": datetime.now(timezone.utc).isoformat()})
    return 0, {"status": "STARTED", "serverUrl": url, "logRef": LOG}


def stop(args):
    state_path = args.run_dir / STATE
    if not state_path.is_file():
        return 0, {"status": "NOT_RUNNING"}
    state = json.loads(state_path.read_text())
    try:
        os.killpg(state["pid"], signal.SIGTERM)
    except ProcessLookupError:
        pass
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and ready(state["serverUrl"]):
        time.sleep(0.2)
    state_path.unlink()
    return 0, {"status": "STOPPED", "logRef": state["logRef"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    begin = sub.add_parser("start")
    begin.add_argument("config", type=Path)
    begin.add_argument("run_dir", type=Path)
    begin.add_argument("--appium", default="appium")
    begin.add_argument("--timeout", type=float, default=60)
    end = sub.add_parser("stop")
    end.add_argument("run_dir", type=Path)
    args = parser.parse_args()
    code, report = (start if args.command == "start" else stop)(args)
    print(json.dumps(report, ensure_ascii=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
