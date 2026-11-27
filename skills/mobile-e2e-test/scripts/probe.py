#!/usr/bin/env python3
"""Probe every configured mobile target and write probe evidence plus an execution inventory.

Usage: python3 probe.py <mobile-private.json> <runDir> [--authorize <deviceId> ...]
Writes <runDir>/evidence/probe.json (manifest.target.probeEvidence) and
<runDir>/evidence/mobile-inventory.json (execution.py --inventory). Exit 0 = all READY, 2 = some BLOCKED.
Read-only: nothing is installed, reset or reconfigured on a device.
"""
import argparse
from datetime import datetime, timezone
import glob
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "argus/scripts"))
from common import write_json_atomic  # noqa: E402

FIND = object()
PORT_FIELDS = ("systemPort", "chromedriverPort", "wdaLocalPort", "mjpegServerPort")
LOCAL = "127.0.0.1"


def shell_run(cmd):
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return 127, ""
    return done.returncode, done.stdout


def json_command(shell, cmd):
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "out.json"
        code, _ = shell(cmd + ["--json-output", str(out)])
        if code != 0 or not out.is_file():
            return None
        return json.loads(out.read_text())


def find_aapt():
    found = shutil.which("aapt2") or shutil.which("aapt")
    if found:
        return found
    home = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT") or ""
    tools = sorted(glob.glob(os.path.join(home, "build-tools", "*", "aapt2"))) if home else []
    return tools[-1] if tools else None


def android(target, shell, aapt, reasons):
    code, out = shell(["adb", "devices"])
    states = dict(line.split("\t", 1) for line in out.splitlines()[1:] if "\t" in line) if code == 0 else {}
    state = states.get(target["deviceId"])
    if state != "device":
        reasons.append(f"device not online ({state})" if state else "device not found by adb")
        return None, None
    _, dump = shell(["adb", "-s", target["deviceId"], "shell", "dumpsys", "package", target["appId"]])
    installed = None
    if f"Package [{target['appId']}]" in dump:
        installed = (field(dump, r"versionName=(\S+)"), field(dump, r"versionCode=(\d+)"))
    expected = None
    if not aapt:
        reasons.append("appPath version unreadable: aapt2 not found")
    else:
        code, badging = shell([aapt, "dump", "badging", target["appPath"]])
        if code == 0 and f"name='{target['appId']}'" in badging:
            expected = (field(badging, r"versionName='([^']*)'"), field(badging, r"versionCode='([^']*)'"))
        else:
            reasons.append("appPath version unreadable or package differs from appId")
    return installed, expected


def field(text, pattern):
    match = re.search(pattern, text)
    return match.group(1) if match else None


def bundle_version(info):
    return (info.get("CFBundleShortVersionString"), info.get("CFBundleVersion"))


def artifact_plist(path):
    path = Path(path)
    if path.is_dir():
        return plistlib.loads((path / "Info.plist").read_bytes())
    with zipfile.ZipFile(path) as archive:
        name = next(n for n in archive.namelist() if re.fullmatch(r"Payload/[^/]+\.app/Info\.plist", n))
        return plistlib.loads(archive.read(name))


def ios(target, shell, reasons):
    device = target["deviceId"]
    installed = None
    if target.get("virtualDevice"):
        code, out = shell(["xcrun", "simctl", "list", "devices", "--json"])
        sims = [d for group in (json.loads(out)["devices"].values() if code == 0 else []) for d in group]
        state = next((d["state"] for d in sims if d["udid"] == device), None)
        if state != "Booted":
            reasons.append(f"simulator not booted ({state})" if state else "simulator not found")
            return None, None
        code, container = shell(["xcrun", "simctl", "get_app_container", device, target["appId"]])
        if code == 0:
            installed = bundle_version(plistlib.loads((Path(container.strip()) / "Info.plist").read_bytes()))
    else:
        listing = json_command(shell, ["xcrun", "devicectl", "list", "devices"]) or {}
        found = next((d for d in listing.get("result", {}).get("devices", [])
                      if d.get("hardwareProperties", {}).get("udid") == device), None)
        connection = (found or {}).get("connectionProperties", {})
        if not found or not (connection.get("tunnelState") == "connected" or connection.get("transportType")):
            reasons.append(f"device not online ({connection.get('tunnelState')})" if found else "device not found by devicectl")
            return None, None
        apps = json_command(shell, ["xcrun", "devicectl", "device", "info", "apps", "--device", device,
                                    "--bundle-id", target["appId"]]) or {}
        app = next((a for a in apps.get("result", {}).get("apps", []) if a.get("bundleIdentifier") == target["appId"]), None)
        if app:
            installed = (app.get("version"), app.get("bundleVersion"))
    try:
        expected = bundle_version(artifact_plist(target["appPath"]))
    except (OSError, StopIteration, zipfile.BadZipFile, plistlib.InvalidFileException):
        expected = None
        reasons.append("appPath version unreadable")
    return installed, expected


def route_resources(target, proxy):
    resources = ["device:" + target["deviceId"]]
    resources += [f"port:{LOCAL}:{target[k]}" for k in PORT_FIELDS if k in target]
    if proxy:
        resources.append(f"port:{proxy['host']}:{proxy['port']}")
    return resources


def probe(private, shell, authorized, aapt):
    targets, routes = [], []
    for target in private["targets"]:
        reasons = []
        if not Path(target["appPath"]).exists():
            reasons.append("appPath not found")
            installed = expected = None
        elif target["platform"] == "android":
            installed, expected = android(target, shell, aapt, reasons)
        else:
            installed, expected = ios(target, shell, reasons)
        online = not any(r.startswith(("device not", "simulator not")) for r in reasons)
        if online and installed is None and "appPath not found" not in reasons:
            reasons.append("app not installed; installing needs user consent")
        if installed and expected and installed != expected:
            reasons.append(f"installed version {installed[0]} ({installed[1]}) differs from appPath "
                           f"{expected[0]} ({expected[1]})")
        allowed = target["deviceId"] in authorized
        if not allowed:
            reasons.append("device use not authorized by user")
        status = "BLOCKED" if reasons else "READY"
        targets.append({"deviceId": target["deviceId"], "platform": target["platform"],
                        "virtualDevice": bool(target.get("virtualDevice")), "status": status, "reasons": reasons,
                        "installedVersion": list(installed) if installed else None,
                        "appPathVersion": list(expected) if expected else None})
        routes.append({"id": target["deviceId"], "ready": status == "READY", "authorized": allowed,
                       "resources": route_resources(target, private.get("proxy"))})
    evidence = {"schemaVersion": 1, "probedAt": datetime.now(timezone.utc).isoformat(), "targets": targets}
    return evidence, {"hostSlots": ["local"], "mobile": routes}


def main(argv=None, shell=shell_run, aapt=FIND):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("config", type=Path)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--authorize", action="append", default=[], help="deviceId the user agreed to use")
    args = parser.parse_args(argv)
    private = json.loads(args.config.read_text())
    evidence, inventory = probe(private, shell, set(args.authorize), find_aapt() if aapt is FIND else aapt)
    write_json_atomic(args.run_dir / "evidence/probe.json", evidence)
    write_json_atomic(args.run_dir / "evidence/mobile-inventory.json", inventory)
    ready = all(t["status"] == "READY" for t in evidence["targets"])
    print(json.dumps({"status": "READY" if ready else "BLOCKED", "probeEvidence": "evidence/probe.json",
                      "inventory": "evidence/mobile-inventory.json",
                      "targets": [{k: t[k] for k in ("deviceId", "status", "reasons")} for t in evidence["targets"]]},
                     ensure_ascii=False))
    return 0 if ready else 2


if __name__ == "__main__":
    raise SystemExit(main())
