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
from urllib.request import ProxyHandler, build_opener, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "argus/scripts"))
from common import run_layout, write_json_atomic  # noqa: E402

LOCAL_OPENER = build_opener(ProxyHandler({}))


def state_ref(run_dir):
    return f"{run_layout.rel(run_dir, 'appium')}/server.json"


def log_ref(run_dir):
    return f"{run_layout.rel(run_dir, 'appium')}/server.log"


def ready(url):
    try:
        opener = LOCAL_OPENER.open if urlparse(url).hostname in ("127.0.0.1", "localhost", "::1") else urlopen
        with opener(url.rstrip("/") + "/status", timeout=2) as response:
            return response.status == 200
    except OSError:
        return False


def _reap(pid):
    try:
        waited, _ = os.waitpid(pid, os.WNOHANG)
        return waited == pid
    except ChildProcessError:
        return False


def pid_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    if _reap(pid):
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _signal_group(pid, sig):
    for fn in (os.killpg, os.kill):
        try:
            fn(pid, sig)
            return
        except ProcessLookupError:
            return
        except PermissionError:
            continue


def terminate_pids(pids, *, timeout=10.0, check_ready=None):
    valid = [pid for pid in pids if isinstance(pid, int) and pid > 0]
    for pid in valid:
        _signal_group(pid, signal.SIGTERM)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and (any(pid_alive(p) for p in valid) or (check_ready and check_ready())):
        time.sleep(0.2)
    alive = [pid for pid in valid if pid_alive(pid)]
    if alive:
        for pid in alive:
            _signal_group(pid, signal.SIGKILL)
        kill_deadline = time.monotonic() + 2.0
        while time.monotonic() < kill_deadline and any(pid_alive(p) for p in alive):
            time.sleep(0.1)
        alive = [pid for pid in alive if pid_alive(pid)]
    still_ready = bool(check_ready and check_ready())
    return alive, still_ready


def android_sdk_error(config, env=None):
    targets = config.get("targets") if isinstance(config, dict) else None
    has_android = isinstance(targets, list) and any(
        isinstance(t, dict) and t.get("platform") == "android" for t in targets
    )
    if not has_android:
        return None
    environ = os.environ if env is None else env
    if (environ.get("ANDROID_HOME") or "").strip() or (environ.get("ANDROID_SDK_ROOT") or "").strip():
        return None
    return "ANDROID_HOME and ANDROID_SDK_ROOT are both unset for Android target; export Android SDK path before starting Appium"


def start(args):
    config = json.loads(args.config.read_text())
    url = config["appium"]["serverUrl"]
    state_path = args.run_dir / state_ref(args.run_dir)
    if ready(url):
        return 0, {"status": "REUSED", "serverUrl": url}
    sdk_error = android_sdk_error(config)
    if sdk_error:
        return 2, {"status": "BLOCKED", "reason": sdk_error}
    if state_path.is_file():
        old = json.loads(state_path.read_text())
        if not pid_alive(old.get("pid")):
            state_path.unlink(missing_ok=True)
    binary = shutil.which(args.appium) or (args.appium if Path(args.appium).is_file() else None)
    if not binary:
        return 2, {"status": "BLOCKED", "reason": "appium not found; install it with user consent (references/appium.md)"}
    parsed = urlparse(url)
    log = args.run_dir / log_ref(args.run_dir)
    log.parent.mkdir(parents=True, exist_ok=True)
    process = subprocess.Popen([binary, "--address", parsed.hostname, "--port", str(parsed.port or 4723),
                                "--log", str(log), "--log-timestamp"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    deadline = time.monotonic() + args.timeout
    while time.monotonic() < deadline and process.poll() is None and not ready(url):
        time.sleep(0.3)
    if process.poll() is not None or not ready(url):
        if process.poll() is None:
            terminate_pids([process.pid], timeout=5.0)
        return 2, {"status": "BLOCKED", "reason": "appium server did not become ready", "logRef": log_ref(args.run_dir)}
    write_json_atomic(state_path, {"pid": process.pid, "serverUrl": url, "logRef": log_ref(args.run_dir),
                                   "startedAt": datetime.now(timezone.utc).isoformat()})
    return 0, {"status": "STARTED", "serverUrl": url, "logRef": log_ref(args.run_dir)}


def stop_server(run_dir, *, timeout=10.0, check_ready=ready):
    state_path = Path(run_dir) / state_ref(run_dir)
    if not state_path.is_file():
        return 0, {"status": "NOT_RUNNING"}
    state = json.loads(state_path.read_text())
    alive, still_ready = terminate_pids(
        [state.get("pid")], timeout=timeout, check_ready=lambda: check_ready(state["serverUrl"]),
    )
    if alive:
        return 2, {"status": "BLOCKED", "reason": f"appium server pid(s) still running: {alive}",
                   "logRef": state.get("logRef", log_ref(run_dir))}
    if still_ready:
        return 2, {"status": "BLOCKED", "reason": f"appium server still responding at {state['serverUrl']}",
                   "logRef": state.get("logRef", log_ref(run_dir))}
    state_path.unlink(missing_ok=True)
    return 0, {"status": "STOPPED", "logRef": state.get("logRef", log_ref(run_dir))}


def stop(args):
    return stop_server(args.run_dir, timeout=args.timeout)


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
    end.add_argument("--timeout", type=float, default=10.0)
    args = parser.parse_args()
    code, report = (start if args.command == "start" else stop)(args)
    print(json.dumps(report, ensure_ascii=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
