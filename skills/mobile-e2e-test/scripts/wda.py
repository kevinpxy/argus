#!/usr/bin/env python3
"""Start or stop a prebuilt (enterprise-signed) WebDriverAgent on an iOS device with go-ios; no Xcode needed.

Usage:
  python3 wda.py start <mobile-private.json> <runDir> --device <udid> [--ios <bin>] [--timeout <s>] [--settle <s>]
  python3 wda.py stop <runDir> [--device <udid>] [--timeout <s>]
start: REUSED when http://127.0.0.1:<wdaLocalPort>/status already answers (never stopped by this script);
STARTED after /status stays ready across --settle; BLOCKED (exit 2) otherwise, with diagnosis and hints.
stop: stops the runwda and forward processes this script started for the run (all devices if --device is omitted).
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "argus/scripts"))
from common import run_layout, write_json_atomic  # noqa: E402
from appium_server import pid_alive, ready, terminate_pids  # noqa: E402

DEVICE_WDA_PORT = "8100"
HINTS = [
    "iOS 17+: keep one `ios tunnel start` (or `ios tunnel start --userspace`) running on this host; do not run two tunnels at once",
    "mount the developer disk image: `ios image auto --basedir=$HOME/.cache/argus/ios-ddi --udid=<udid>` (shared cache, keep it out of the run directory)",
    "enable developer mode: `ios devmode enable --udid=<udid>` (device reboots; confirm with the user first)",
    "on the device, trust the enterprise developer under Settings > General > VPN & Device Management",
]


def state_path(run_dir, device):
    return run_layout.path(run_dir, "wda") / f"{device}.json"


def _last_log_error(log_text):
    lines = [line.strip() for line in log_text.splitlines() if line.strip()]
    for line in reversed(lines):
        try:
            payload = json.loads(line)
        except ValueError:
            continue
        if isinstance(payload, dict) and (payload.get("level") == "ERROR" or payload.get("error") or payload.get("err")):
            detail = payload.get("error") or payload.get("err") or payload.get("msg") or line
            return str(detail)[:240]
    for line in reversed(lines):
        if any(token in line.lower() for token in ("error", "failed", "eof", "disabled")):
            return line[:240]
    return lines[-1][:240] if lines else None


PROXY_ENV_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")


def _local_env():
    return {k: v for k, v in os.environ.items() if k not in PROXY_ENV_KEYS}


def _run_json(cmd, timeout=3.0):
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=_local_env())
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    for text in (done.stdout.strip(), *(line.strip() for line in reversed(done.stdout.splitlines()) if line.strip())):
        if not text:
            continue
        try:
            return json.loads(text)
        except ValueError:
            continue
    return None


def _sample_link(binary, device, *, samples=3, interval=1.5):
    usb_present, tunnel_endpoints = [], []
    for idx in range(samples):
        listed = _run_json([binary, "list"])
        if isinstance(listed, dict) and isinstance(listed.get("deviceList"), list):
            usb_present.append(device in listed["deviceList"])
        else:
            usb_present.append(None)
        tunnels = _run_json([binary, "tunnel", "ls"])
        if isinstance(tunnels, list):
            match = next((t for t in tunnels if isinstance(t, dict) and t.get("udid") == device), None)
            tunnel_endpoints.append(f"{match.get('address')}:{match.get('rsdPort')}" if match else None)
        if idx + 1 < samples and interval > 0:
            time.sleep(interval)
    return usb_present, tunnel_endpoints


def diagnose_failure(binary, device, log_text, *, diag_samples=3, diag_interval=1.5):
    lowered = log_text.lower()
    excerpt = _last_log_error(log_text)
    diagnosis = {}
    if excerpt:
        diagnosis["logError"] = excerpt
    if "address already in use" in lowered:
        diagnosis["kind"] = "port_in_use"
        return (
            "wdaLocalPort is already in use on this host",
            ["stop any leftover `ios forward` or other process holding wdaLocalPort, then retry `wda.py start`", *HINTS],
            diagnosis,
        )
    if "missing tunnel address and rsd port" in lowered or "go-ios agent is not running" in lowered:
        diagnosis["kind"] = "tunnel_missing"
        return ("iOS 17+ go-ios tunnel is not running", list(HINTS), diagnosis)
    if "not available in rsd" in lowered or "developer disk image" in lowered:
        diagnosis["kind"] = "ddi_missing"
        return (
            "developer disk image is missing or outdated on the device",
            [HINTS[1], HINTS[0], HINTS[2], HINTS[3]],
            diagnosis,
        )
    if "developer mode" in lowered:
        diagnosis["kind"] = "devmode_disabled"
        return (
            "developer mode is disabled on the iOS device",
            [HINTS[2], HINTS[0], HINTS[1], HINTS[3]],
            diagnosis,
        )
    usb_present, tunnel_endpoints = ([], [])
    if diag_samples > 0:
        usb_present, tunnel_endpoints = _sample_link(binary, device, samples=diag_samples, interval=diag_interval)
    known_usb = [v for v in usb_present if v is not None]
    if known_usb:
        diagnosis["usbPresent"] = usb_present
    if tunnel_endpoints:
        diagnosis["tunnelEndpoints"] = tunnel_endpoints
    if known_usb and any(v is False for v in known_usb):
        diagnosis["kind"] = "usb_unstable"
        return (
            "iOS USB connection is unstable or disconnected (device disappeared from usbmuxd / ios list); inspect or replace the USB cable or port",
            [
                "check or replace the USB cable/adapter or try another port (physical USB drops tear down both usbmuxd and go-ios tunnels)",
                "keep only one go-ios tunnel running; switching kernel/userspace tunnel modes will not fix physical USB disconnects",
                "on macOS, inspect `ioreg -r -c IOPort -l | grep -E 'PortDescription|Plug Event Count'` for rapidly rising plug counts",
            ],
            diagnosis,
        )
    if known_usb and all(known_usb) and tunnel_endpoints:
        if all(ep is None for ep in tunnel_endpoints):
            diagnosis["kind"] = "tunnel_missing"
            return ("iOS USB is connected, but no go-ios tunnel entry is active for this device", list(HINTS), diagnosis)
        if len(set(tunnel_endpoints)) > 1:
            diagnosis["kind"] = "tunnel_unstable"
            return (
                "iOS USB stayed connected, but the go-ios tunnel dropped or changed address",
                [HINTS[0], "ensure only one tunnel daemon is running for this device, then restart it"],
                diagnosis,
            )
    diagnosis["kind"] = "wda_unready"
    return ("prebuilt WDA did not answer /status", list(HINTS), diagnosis)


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
        old_pids = [p for p in old.get("pids", []) if pid_alive(p)]
        if old_pids:
            terminate_pids(old_pids, timeout=5.0)
        existing.unlink(missing_ok=True)
    binary = shutil.which(args.ios) or (args.ios if Path(args.ios).is_file() else None)
    if not binary:
        return 2, {"status": "BLOCKED", "reason": "go-ios not found; install it with user consent (references/appium.md)"}
    bundle, udid = target["prebuiltWDABundleId"], f"--udid={args.device}"
    log_ref = f"{run_layout.rel(args.run_dir, 'wda')}/{args.device}.log"
    log_path = args.run_dir / log_ref
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_offset = log_path.stat().st_size if log_path.is_file() else 0
    with log_path.open("a") as log:
        env = _local_env()
        processes = [subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, start_new_session=True, env=env)
                     for command in ([binary, "runwda", f"--bundleid={bundle}", f"--testrunnerbundleid={bundle}",
                                      "--xctestconfig=WebDriverAgentRunner.xctest", udid],
                                     [binary, "forward", udid, str(target["wdaLocalPort"]), DEVICE_WDA_PORT])]
    deadline = time.monotonic() + args.timeout
    while time.monotonic() < deadline and all(p.poll() is None for p in processes) and not ready(url):
        time.sleep(0.5)
    ok = all(p.poll() is None for p in processes) and ready(url)
    if ok and args.settle > 0:
        settle_until = time.monotonic() + args.settle
        while time.monotonic() < settle_until and all(p.poll() is None for p in processes):
            time.sleep(min(0.25, max(0.0, settle_until - time.monotonic())))
        ok = all(p.poll() is None for p in processes) and ready(url)
    if not ok:
        terminate_pids([p.pid for p in processes if p.poll() is None], timeout=5.0)
        log_text = log_path.read_bytes()[log_offset:].decode("utf-8", errors="replace") if log_path.is_file() else ""
        reason, hints, diagnosis = diagnose_failure(
            binary, args.device, log_text, diag_samples=args.diag_samples, diag_interval=args.diag_interval,
        )
        return 2, {"status": "BLOCKED", "reason": reason, "logRef": log_ref, "hints": hints, "diagnosis": diagnosis}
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
    wda_dir = run_layout.path(run_dir, "wda")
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
    begin.add_argument("--settle", type=float, default=2.0)
    begin.add_argument("--diag-samples", type=int, default=3)
    begin.add_argument("--diag-interval", type=float, default=1.5)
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
