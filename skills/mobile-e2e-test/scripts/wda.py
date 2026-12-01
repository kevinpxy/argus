#!/usr/bin/env python3
"""Start or stop a prebuilt (enterprise-signed) WebDriverAgent on an iOS device with go-ios; no Xcode needed.

Usage:
  python3 wda.py start <mobile-private.json> <runDir> --device <udid> [--ios <bin>] [--timeout <s>]
  python3 wda.py stop <runDir> [--device <udid>] [--timeout <s>]
start: REUSED when http://127.0.0.1:<wdaLocalPort>/status already answers (never stopped by this script);
STARTED after /status answers through the port forward; BLOCKED (exit 2) otherwise, with hints.
stop: stops the runwda and forward processes this script started for the run (all devices if --device is omitted).
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "argus/scripts"))
from common import write_json_atomic  # noqa: E402
from appium_server import pid_alive, ready, terminate_pids  # noqa: E402

DEVICE_WDA_PORT = "8100"
HINTS = [
    "iOS 17+: keep `ios tunnel start --userspace` running on this host",
    "mount the developer disk image: `ios image auto --udid=<udid>`",
    "enable developer mode: `ios devmode enable --udid=<udid>` (device reboots; confirm with the user first)",
    "on the device, trust the enterprise developer under Settings > General > VPN & Device Management",
]


def state_path(run_dir, device):
    return Path(run_dir) / f"evidence/wda/{device}.json"


def start(args):
    target = next((t for t in json.loads(args.config.read_text())["targets"]
                   if t.get("platform") == "ios" and t.get("deviceId") == args.device), None)
    if not target or not target.get("prebuiltWDABundleId"):
        return 2, {"status": "BLOCKED", "reason": "device has no prebuiltWDABundleId target in mobile-private.json"}
    url = f"http://127.0.0.1:{target['wdaLocalPort']}"
    if ready(url):
        return 0, {"status": "REUSED", "webDriverAgentUrl": url}
    existing = state_path(args.run_dir, args.device)
    if existing.is_file():
        old = json.loads(existing.read_text())
        if not any(pid_alive(p) for p in old.get("pids", [])):
            existing.unlink(missing_ok=True)
    binary = shutil.which(args.ios) or (args.ios if Path(args.ios).is_file() else None)
    if not binary:
        return 2, {"status": "BLOCKED", "reason": "go-ios not found; install it with user consent (references/appium.md)"}
    bundle, udid = target["prebuiltWDABundleId"], f"--udid={args.device}"
    log_ref = f"evidence/wda/{args.device}.log"
    log_path = args.run_dir / log_ref
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a") as log:
        processes = [subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
                     for command in ([binary, "runwda", f"--bundleid={bundle}", f"--testrunnerbundleid={bundle}",
                                      "--xctestconfig=WebDriverAgentRunner.xctest", udid],
                                     [binary, "forward", udid, str(target["wdaLocalPort"]), DEVICE_WDA_PORT])]
    deadline = time.monotonic() + args.timeout
    while time.monotonic() < deadline and all(p.poll() is None for p in processes) and not ready(url):
        time.sleep(0.5)
    if not ready(url):
        terminate_pids([p.pid for p in processes if p.poll() is None], timeout=5.0)
        return 2, {"status": "BLOCKED", "reason": "prebuilt WDA did not answer /status", "logRef": log_ref,
                   "hints": HINTS}
    write_json_atomic(existing,
                      {"pids": [p.pid for p in processes], "webDriverAgentUrl": url, "logRef": log_ref,
                       "startedAt": datetime.now(timezone.utc).isoformat()})
    return 0, {"status": "STARTED", "webDriverAgentUrl": url, "logRef": log_ref}


def stop_device(run_dir, device, *, timeout=10.0, check_ready=ready):
    path = state_path(run_dir, device)
    if not path.is_file():
        return 0, {"status": "NOT_RUNNING"}
    state = json.loads(path.read_text())
    alive, still_ready = terminate_pids(
        state.get("pids", []), timeout=timeout, check_ready=lambda: check_ready(state["webDriverAgentUrl"]),
    )
    if alive:
        return 2, {"status": "BLOCKED", "deviceId": device,
                   "reason": f"WDA process pid(s) still running: {alive}", "logRef": state.get("logRef")}
    if still_ready:
        return 2, {"status": "BLOCKED", "deviceId": device,
                   "reason": f"WDA endpoint still responding at {state['webDriverAgentUrl']}",
                   "logRef": state.get("logRef")}
    path.unlink(missing_ok=True)
    return 0, {"status": "STOPPED", "deviceId": device, "logRef": state["logRef"]}


def stop_all(run_dir, *, device=None, timeout=10.0, check_ready=ready):
    if device:
        return stop_device(run_dir, device, timeout=timeout, check_ready=check_ready)
    wda_dir = Path(run_dir) / "evidence/wda"
    paths = sorted(wda_dir.glob("*.json")) if wda_dir.is_dir() else []
    if not paths:
        return 0, {"status": "NOT_RUNNING", "devices": []}
    results, blocked = [], False
    for path in paths:
        code, report = stop_device(run_dir, path.stem, timeout=timeout, check_ready=check_ready)
        results.append(report)
        if code != 0:
            blocked = True
    return (2, {"status": "BLOCKED", "devices": results}) if blocked else (0, {"status": "STOPPED", "devices": results})


def stop(args):
    return stop_all(args.run_dir, device=args.device, timeout=args.timeout)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    begin = sub.add_parser("start")
    begin.add_argument("config", type=Path)
    begin.add_argument("run_dir", type=Path)
    begin.add_argument("--device", required=True)
    begin.add_argument("--ios", default="ios")
    begin.add_argument("--timeout", type=float, default=90)
    end = sub.add_parser("stop")
    end.add_argument("run_dir", type=Path)
    end.add_argument("--device")
    end.add_argument("--timeout", type=float, default=10.0)
    args = parser.parse_args()
    code, report = (start if args.command == "start" else stop)(args)
    print(json.dumps(report, ensure_ascii=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
