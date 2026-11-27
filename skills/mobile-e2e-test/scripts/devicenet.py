#!/usr/bin/env python3
"""Point an Android device at the run's proxy, switch its network, and restore it; every change is read back.

Usage:
  python3 devicenet.py set-proxy   <mobile-private.json> <runDir> --device <id> --user-consented
  python3 devicenet.py clear-proxy <mobile-private.json> <runDir> --device <id> --user-consented
  python3 devicenet.py network     <mobile-private.json> <runDir> --device <id> --mode online|offline|airplane --user-consented
set-proxy adds network-observe / network-fault to <runDir>/capabilities.json only when the readback matches and
proxy.caInstalled is true; clear-proxy restores the recorded previous value and removes them.
iOS proxy and network switches are manual (status MANUAL).
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "argus/scripts"))
from common import write_json_atomic  # noqa: E402

NETWORK_CAPS = ("network-fault", "network-observe")
RECORD = "evidence/network/device-proxy.json"
MODES = {"offline": ["svc wifi disable", "svc data disable", "cmd connectivity airplane-mode disable"],
         "airplane": ["cmd connectivity airplane-mode enable"],
         "online": ["cmd connectivity airplane-mode disable", "svc wifi enable", "svc data enable"]}
MANUAL = {"status": "MANUAL", "reason": "iOS proxy and network switches are set by the user in Settings; record their confirmation"}


def shell_run(cmd):
    done = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    return done.returncode, done.stdout


def adb(shell, device, command):
    return shell(["adb", "-s", device, "shell", *command.split()])


def read_proxy(shell, device):
    return adb(shell, device, "settings get global http_proxy")[1].strip()


def update_capabilities(run_dir, add):
    path = Path(run_dir) / "capabilities.json"
    available = set(json.loads(path.read_text()).get("available", [])) if path.is_file() else set()
    available = available | set(NETWORK_CAPS) if add else available - set(NETWORK_CAPS)
    write_json_atomic(path, {"available": sorted(available)})


def set_proxy(run_dir, target, proxy, shell):
    if target["platform"] != "android":
        return MANUAL
    device, wanted = target["deviceId"], f"{proxy['host']}:{proxy['port']}"
    record_path = Path(run_dir) / RECORD
    previous = json.loads(record_path.read_text())["previous"] if record_path.is_file() else read_proxy(shell, device)
    adb(shell, device, "settings put global http_proxy " + wanted)
    readback = read_proxy(shell, device)
    write_json_atomic(record_path, {"deviceId": device, "previous": previous, "wanted": wanted, "readback": readback,
                                    "caInstalled": proxy["caInstalled"]})
    if readback != wanted:
        update_capabilities(run_dir, False)
        return {"status": "BLOCKED", "reason": "proxy readback differs from the requested value"}
    update_capabilities(run_dir, proxy["caInstalled"] is True)
    warnings = [] if proxy["caInstalled"] else ["CA certificate not installed: HTTPS traffic is not observable"]
    return {"status": "SET", "readback": readback, "warnings": warnings}


def clear_proxy(run_dir, target, shell):
    if target["platform"] != "android":
        return MANUAL
    record_path = Path(run_dir) / RECORD
    previous = json.loads(record_path.read_text())["previous"] if record_path.is_file() else ":0"
    adb(shell, target["deviceId"], "settings put global http_proxy " + (previous if previous not in ("", "null") else ":0"))
    readback = read_proxy(shell, target["deviceId"])
    update_capabilities(run_dir, False)
    if readback not in (previous, ":0", "null", ""):
        return {"status": "BLOCKED", "reason": "proxy readback after restore differs; restore it on the device by hand"}
    record_path.unlink(missing_ok=True)
    return {"status": "RESTORED", "readback": readback}


def network(target, mode, shell):
    if target["platform"] != "android":
        return MANUAL
    for command in MODES[mode]:
        adb(shell, target["deviceId"], command)
    return {"status": "SET", "mode": mode}


def main(argv=None, shell=shell_run):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("set-proxy", "clear-proxy", "network"))
    parser.add_argument("config", type=Path)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--device", required=True)
    parser.add_argument("--mode", choices=sorted(MODES))
    parser.add_argument("--user-consented", action="store_true", help="the user approved this device change")
    args = parser.parse_args(argv)
    if not args.user_consented:
        report = {"status": "BLOCKED", "reason": "device network changes need user consent (--user-consented)"}
    else:
        private = json.loads(args.config.read_text())
        target = next(t for t in private["targets"] if t["deviceId"] == args.device)
        if args.command == "set-proxy":
            report = set_proxy(args.run_dir, target, private["proxy"], shell)
        elif args.command == "clear-proxy":
            report = clear_proxy(args.run_dir, target, shell)
        else:
            report = network(target, args.mode, shell)
    print(json.dumps(report, ensure_ascii=False))
    return 2 if report["status"] == "BLOCKED" else 0


if __name__ == "__main__":
    raise SystemExit(main())
