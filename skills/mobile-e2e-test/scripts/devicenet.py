#!/usr/bin/env python3
"""Point an Android device at the run's proxy, switch its network, and restore it; every change is read back.

Usage:
  python3 devicenet.py set-proxy   <mobile-private.json> <runDir> --device <id> --user-consented [--system-ca]
  python3 devicenet.py clear-proxy <mobile-private.json> <runDir> --device <id> --user-consented
  python3 devicenet.py network     <mobile-private.json> <runDir> --device <id> --mode online|offline|airplane --user-consented
set-proxy verifies proxy liveness and Android 7+ APK user CA trust (for HTTPS targets), then adds
network-observe / network-fault to <runDir>/capabilities.json only when the readback matches and
proxy.caInstalled is true; clear-proxy restores the recorded previous value and removes them.
iOS proxy and network switches are manual (status MANUAL).
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS.parents[1] / "argus/scripts"))
from common import write_json_atomic  # noqa: E402
from netproxy import tcp_reachable  # noqa: E402
from probe import FIND, find_aapt, inspect_android_apk_tls  # noqa: E402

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


def set_proxy(run_dir, target, proxy, shell, *, tcp_check=None, service_url=None, system_ca=False, aapt=FIND):
    if target["platform"] != "android":
        return MANUAL
    if not isinstance(proxy, dict) or not proxy.get("host") or not proxy.get("port"):
        update_capabilities(run_dir, False)
        return {"status": "BLOCKED", "reason": "proxy not configured in mobile-private.json"}
    device, wanted = target["deviceId"], f"{proxy['host']}:{proxy['port']}"
    if tcp_check is not None and not tcp_check(proxy["host"], proxy["port"]):
        update_capabilities(run_dir, False)
        return {"status": "BLOCKED", "reason": f"proxy {wanted} is not listening; start it with netproxy.py start"}
    apk_tls = None
    if service_url and target.get("appPath") and not system_ca:
        resolved_aapt = find_aapt() if aapt is FIND else aapt
        apk_tls = inspect_android_apk_tls(target["appPath"], service_url, shell, resolved_aapt)
        if apk_tls["trustsUserCa"] is False:
            update_capabilities(run_dir, False)
            return {"status": "BLOCKED", "reason": apk_tls["reason"], "apkTls": apk_tls}
    record_path = Path(run_dir) / RECORD
    previous = json.loads(record_path.read_text())["previous"] if record_path.is_file() else read_proxy(shell, device)
    adb(shell, device, "settings put global http_proxy " + wanted)
    readback = read_proxy(shell, device)
    write_json_atomic(record_path, {"deviceId": device, "previous": previous, "wanted": wanted, "readback": readback,
                                    "caInstalled": proxy["caInstalled"]})
    if readback != wanted:
        update_capabilities(run_dir, False)
        return {"status": "BLOCKED", "reason": "proxy readback differs from the requested value"}
    enabled = proxy["caInstalled"] is True
    update_capabilities(run_dir, enabled)
    warnings = [] if enabled else ["CA certificate not installed: HTTPS traffic is not observable"]
    report = {"status": "SET", "readback": readback, "warnings": warnings,
              "capabilities": list(NETWORK_CAPS) if enabled else []}
    if apk_tls is not None:
        report["apkTls"] = apk_tls
    return report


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


def main(argv=None, shell=shell_run, tcp_check=tcp_reachable, aapt=FIND):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("set-proxy", "clear-proxy", "network"))
    parser.add_argument("config", type=Path)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--device", required=True)
    parser.add_argument("--mode", choices=sorted(MODES))
    parser.add_argument("--user-consented", action="store_true", help="the user approved this device change")
    parser.add_argument("--system-ca", action="store_true",
                        help="confirm mitmproxy CA is installed in Android system store (rooted device)")
    args = parser.parse_args(argv)
    if not args.user_consented:
        report = {"status": "BLOCKED", "reason": "device network changes need user consent (--user-consented)"}
    else:
        private = json.loads(args.config.read_text())
        target = next(t for t in private["targets"] if t["deviceId"] == args.device)
        if args.command == "set-proxy":
            service_url = (private.get("service") or {}).get("baseUrl")
            report = set_proxy(args.run_dir, target, private.get("proxy"), shell,
                               tcp_check=tcp_check, service_url=service_url,
                               system_ca=args.system_ca, aapt=aapt)
        elif args.command == "clear-proxy":
            report = clear_proxy(args.run_dir, target, shell)
        else:
            report = network(target, args.mode, shell)
    print(json.dumps(report, ensure_ascii=False))
    return 2 if report["status"] == "BLOCKED" else 0


if __name__ == "__main__":
    raise SystemExit(main())
