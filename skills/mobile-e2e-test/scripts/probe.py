#!/usr/bin/env python3
"""Probe every configured mobile target and write probe evidence plus an execution inventory.

Usage: python3 probe.py <mobile-private.json> <runDir> [--authorize <deviceId> ...]
                        [--require-proxy] [--allow-missing-proxy] [--system-ca]
Writes the run's probe.json (manifest.target.probeEvidence) and
mobile-inventory.json (execution.py --inventory); locations come from run_layout. Exit 0 = all READY, 2 = some BLOCKED.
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
import socket
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "argus/scripts"))
from common import run_layout, write_json_atomic  # noqa: E402

FIND = object()
PORT_FIELDS = ("systemPort", "chromedriverPort", "wdaLocalPort", "mjpegServerPort")
LOCAL = "127.0.0.1"
FAULT_CASE_RE = re.compile(
    r"慢响应|弱网|断网|离线|网络异常|网络错误|网络断开|无网络|飞行模式|"
    r"(?:请求|查询|接口|网络)超时|服务异常|接口异常|接口失败|接口报错|网络请求失败|"
    r"(?:搜索|查询|请求)失败后|失败后重试|HTTP\s*5\d\d|delayMs|timeoutMs|network-fault|"
    r"\b(?:slow network|offline|request timeout|service error|503|502|504)\b",
    re.IGNORECASE,
)
OBSERVE_CASE_RE = re.compile(
    r"不(?:自动)?发送请求|请求数|只发送一个.{0,6}请求|只发起一次.{0,6}(?:查询|请求)|"
    r"请求次数|单次请求|抓包|network-observe|\b(?:single request|no request)\b",
    re.IGNORECASE,
)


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
    candidates = [
        os.environ.get("ANDROID_HOME"),
        os.environ.get("ANDROID_SDK_ROOT"),
        str(Path.home() / "Library/Android/sdk"),
        str(Path.home() / "Android/Sdk"),
    ]
    for home in candidates:
        if not home:
            continue
        tools = sorted(glob.glob(os.path.join(home, "build-tools", "*", "aapt2")))
        if tools:
            return tools[-1]
    return None


def _parse_int(raw):
    raw = raw.strip()
    try:
        return int(raw, 0)
    except ValueError:
        return None


def _manifest_attr(tree, name):
    match = re.search(rf"A:\s+[^\s=]*:{re.escape(name)}(?:\([^)]*\))?=([^\n]+)", tree)
    if not match:
        return None
    raw = match.group(1).strip()
    quoted = re.match(r'^"([^"]*)"', raw)
    if quoted:
        return quoted.group(1)
    typed = re.match(r"^\(type\s+0x[0-9a-fA-F]+\)(0x[0-9a-fA-F]+|\d+)", raw)
    if typed:
        return typed.group(1)
    return raw.split()[0]


def _manifest_int(tree, name):
    value = _manifest_attr(tree, name)
    return _parse_int(value) if value is not None else None


def _manifest_bool(tree, name):
    value = _manifest_attr(tree, name)
    if value is None:
        return False
    lowered = value.lower()
    if lowered in ("true", "1", "-1", "0xffffffff"):
        return True
    if lowered in ("false", "0", "0x0"):
        return False
    parsed = _parse_int(value)
    return bool(parsed)


def _resolve_nsc_path(apk_path, ref, shell, aapt):
    if not ref:
        return None
    if ref.startswith("res/"):
        return ref
    res_id = ref[1:] if ref.startswith("@") else ref
    if not re.fullmatch(r"0x[0-9a-fA-F]+", res_id):
        return None
    code, dump = shell([aapt, "dump", "resources", str(apk_path)])
    if code != 0 or not dump:
        return None
    lines = dump.splitlines()
    for i, line in enumerate(lines):
        if f"resource {res_id.lower()}" in line.lower():
            for follow in lines[i + 1:i + 8]:
                if "resource 0x" in follow.lower():
                    break
                found = re.search(r"\(file\)\s+(\S+)", follow)
                if found:
                    return found.group(1)
    return None


def _nsc_trusts_user_ca(xml_tree, debuggable):
    stack = []
    debug_only = False
    for line in xml_tree.splitlines():
        indent = len(line) - len(line.lstrip(" "))
        stripped = line.strip()
        elem = re.match(r"E:\s+([^\s(]+)", stripped)
        if elem:
            while stack and stack[-1][0] >= indent:
                stack.pop()
            stack.append((indent, elem.group(1)))
            continue
        if stack and stack[-1][1] == "certificates" and stripped.startswith("A:"):
            if re.search(r'\bsrc(?:\([^)]*\))?="user"', stripped) or '(Raw: "user")' in stripped:
                ancestors = {name for _, name in stack}
                if "base-config" in ancestors or "domain-config" in ancestors:
                    return True, None
                if "debug-overrides" in ancestors:
                    if debuggable:
                        return True, None
                    debug_only = True
    if debug_only:
        return False, (
            "networkSecurityConfig only trusts user CAs inside debug-overrides, "
            "but android:debuggable is false; ask the user to provide a debuggable/user-CA-trusting test APK "
            "(do not edit, prebuild, build, or repackage the app), pass --system-ca on a rooted device, "
            "or pass --allow-missing-proxy if the user declines"
        )
    return False, (
        "networkSecurityConfig does not grant user CA trust (<certificates src=\"user\"/>); "
        "HTTPS interception via user CA will fail. Ask the user to provide a test APK that trusts user CAs "
        "(do not edit, prebuild, build, or repackage the app), pass --system-ca on a rooted device, "
        "or pass --allow-missing-proxy if the user declines"
    )


def inspect_android_apk_tls(apk_path, service_url, shell, aapt):
    """Inspect whether an Android APK trusts user-installed CAs for an HTTPS service target."""
    https = isinstance(service_url, str) and service_url.strip().lower().startswith("https://")
    result = {"httpsTarget": https, "targetSdkVersion": None, "debuggable": None,
              "networkSecurityConfig": None, "trustsUserCa": None, "reason": None}
    if not https:
        result["trustsUserCa"] = "not_needed"
        return result
    if not apk_path:
        result["trustsUserCa"] = "unknown"
        result["reason"] = "appPath not provided for APK TLS inspection"
        return result
    if not Path(apk_path).is_file():
        result["trustsUserCa"] = "unknown"
        result["reason"] = "appPath not found for APK TLS inspection"
        return result
    if not aapt:
        result["trustsUserCa"] = "unknown"
        result["reason"] = "aapt2 not found; cannot verify Android APK user CA trust"
        return result
    code, manifest = shell([aapt, "dump", "xmltree", str(apk_path), "--file", "AndroidManifest.xml"])
    if code != 0 or not manifest:
        result["trustsUserCa"] = "unknown"
        result["reason"] = "failed to inspect AndroidManifest.xml with aapt2"
        return result
    sdk = _manifest_int(manifest, "targetSdkVersion")
    if sdk is None:
        sdk = _manifest_int(manifest, "minSdkVersion")
    debuggable = _manifest_bool(manifest, "debuggable")
    nsc_ref = _manifest_attr(manifest, "networkSecurityConfig")
    result.update(targetSdkVersion=sdk, debuggable=debuggable, networkSecurityConfig=nsc_ref)
    if sdk is not None and sdk < 24:
        result["trustsUserCa"] = True
        return result
    if not nsc_ref:
        result["trustsUserCa"] = False
        result["reason"] = (
            f"Android targetSdkVersion={sdk or '>=24'} APK has no networkSecurityConfig; "
            "Android 7+ ignores user-installed CA certificates by default for HTTPS. "
            "Ask the user to provide a test APK with network_security_config trusting user CAs "
            "(do not edit, prebuild, build, or repackage the app), pass --system-ca on a rooted device, "
            "or pass --allow-missing-proxy if the user declines"
        )
        return result
    xml_path = _resolve_nsc_path(apk_path, nsc_ref, shell, aapt)
    if not xml_path:
        result["trustsUserCa"] = "unknown"
        result["reason"] = f"networkSecurityConfig ({nsc_ref}) XML file could not be resolved"
        return result
    code, nsc_tree = shell([aapt, "dump", "xmltree", str(apk_path), "--file", xml_path])
    if code != 0 or not nsc_tree:
        result["trustsUserCa"] = "unknown"
        result["reason"] = f"failed to inspect {xml_path} with aapt2"
        return result
    trusts, detail = _nsc_trusts_user_ca(nsc_tree, debuggable)
    result["trustsUserCa"] = trusts
    result["reason"] = detail
    return result


def _case_text(case):
    parts = [case.get("title", "")]
    parts.extend(case.get("preconditions") or case.get("fixtures") or [])
    for step in case.get("steps") or []:
        parts.append(step.get("action", "") if isinstance(step, dict) else str(step))
    for item in case.get("expected") or case.get("assertions") or []:
        parts.append(item.get("expected", "") if isinstance(item, dict) else str(item))
    return " ".join(str(p) for p in parts if p)


def detect_network_cases(run_dir):
    if not run_dir:
        return {"required": False, "observeCases": [], "faultCases": [], "allCases": [], "hasRules": False}
    run_dir = Path(run_dir)
    has_rules = (run_dir / "network-rules.json").is_file()
    observe_cases, fault_cases = [], []
    cases = []
    exec_path = run_dir / "cases/execution-cases.json"
    raw_path = run_dir / "cases/cases.json"
    try:
        if exec_path.is_file():
            loaded = json.loads(exec_path.read_text(encoding="utf-8"))
            cases = loaded if isinstance(loaded, list) else []
        elif raw_path.is_file():
            loaded = json.loads(raw_path.read_text(encoding="utf-8"))
            cases = loaded.get("cases", []) if isinstance(loaded, dict) else []
    except (OSError, ValueError):
        cases = []
    for case in cases:
        if not isinstance(case, dict):
            continue
        cid = case.get("caseId") or case.get("id")
        if not cid:
            continue
        text = _case_text(case)
        if FAULT_CASE_RE.search(text):
            fault_cases.append(cid)
        if OBSERVE_CASE_RE.search(text):
            observe_cases.append(cid)
    all_cases = sorted(set(observe_cases) | set(fault_cases))
    return {
        "required": bool(has_rules or all_cases),
        "observeCases": sorted(set(observe_cases)),
        "faultCases": sorted(set(fault_cases)),
        "allCases": all_cases,
        "hasRules": has_rules,
    }


def suggest_lan_ip():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 80))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    return None


def suggest_free_port(used_ports, start=8080):
    used = set(used_ports)
    for port in range(start, start + 100):
        if port in used:
            continue
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.bind(("", port))
                return port
        except OSError:
            continue
    for port in range(start, start + 200):
        if port not in used:
            return port
    return start


def _used_ports(private):
    ports = set()
    url = (private.get("appium") or {}).get("serverUrl", "")
    if url:
        parsed = urlsplit(url)
        if parsed.port or parsed.scheme in ("http", "https"):
            ports.add(parsed.port or 4723)
    for target in private.get("targets") or []:
        for key in PORT_FIELDS:
            if isinstance(target.get(key), int):
                ports.add(target[key])
    proxy = private.get("proxy")
    if isinstance(proxy, dict) and isinstance(proxy.get("port"), int):
        ports.add(proxy["port"])
    return ports


def local_app_path(target):
    raw = target.get("appPath")
    return raw.strip() if isinstance(raw, str) and raw.strip() else None


def probe_network(private, run_dir, shell, aapt, *, require_proxy=False, allow_missing_proxy=False,
                  system_ca=False, which=shutil.which, lan_ip=suggest_lan_ip, free_port=suggest_free_port):
    detected = detect_network_cases(run_dir)
    proxy = private.get("proxy")
    required = bool(require_proxy or proxy or detected["required"])
    service_url = (private.get("service") or {}).get("baseUrl", "")
    https_target = isinstance(service_url, str) and service_url.strip().lower().startswith("https://")
    if not required:
        return {"required": False, "status": "NOT_NEEDED", "cases": [], "observeCases": [],
                "faultCases": [], "reasons": []}
    mitmdump = which("mitmdump")
    reasons = []
    apk_tls = {}
    for target in private.get("targets") or []:
        if target.get("platform") == "android":
            apk_tls[target["deviceId"]] = inspect_android_apk_tls(local_app_path(target), service_url, shell, aapt)
    if not mitmdump:
        reasons.append("mitmdump not found; install mitmproxy with user consent (references/appium.md)")
    suggested = None
    if not proxy:
        host = lan_ip() if callable(lan_ip) else lan_ip
        port = free_port(_used_ports(private)) if callable(free_port) else free_port
        suggested = {"host": host or "<lan-ip>", "port": port, "caInstalled": False}
        reasons.append(
            "proxy not configured in mobile-private.json for network cases; "
            "fill proxy.{host, port, caInstalled} or pass --allow-missing-proxy if user declines"
        )
    elif https_target and proxy.get("caInstalled") is not True:
        reasons.append(
            "proxy.caInstalled is false; install and trust mitmproxy CA on the device with user consent before HTTPS interception"
        )
    if https_target and not system_ca:
        for device_id, info in apk_tls.items():
            if info["trustsUserCa"] is False:
                reasons.append(f"{device_id}: {info['reason']}")
    if allow_missing_proxy and reasons:
        status = "SKIPPED_BY_USER"
    elif reasons:
        status = "NEEDS_PROXY" if not proxy else "BLOCKED"
    else:
        status = "READY"
    report = {
        "required": True,
        "status": status,
        "cases": detected["allCases"],
        "observeCases": detected["observeCases"],
        "faultCases": detected["faultCases"],
        "hasRules": detected["hasRules"],
        "mitmdump": mitmdump,
        "httpsTarget": https_target,
        "apkTls": apk_tls,
        "reasons": reasons,
    }
    if suggested is not None:
        report["suggestedProxy"] = suggested
    return report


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
    app_path = local_app_path(target)
    if app_path and Path(app_path).exists():
        if not aapt:
            reasons.append("appPath version unreadable: aapt2 not found")
        else:
            code, badging = shell([aapt, "dump", "badging", app_path])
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


def go_ios_apps(target, shell, which, reasons):
    """Prebuilt-WDA targets: go-ios talks to usbmuxd directly, so no Xcode or macOS is needed."""
    device = target["deviceId"]
    if not which("ios"):
        reasons.append("device not reachable: go-ios not found; install it with user consent")
        return None
    code, out = shell(["ios", "list"])
    if code != 0 or device not in json.loads(out).get("deviceList", []):
        reasons.append("device not found by go-ios")
        return None
    code, out = shell(["ios", "apps", f"--udid={device}"])
    apps = {a.get("CFBundleIdentifier"): a for a in (json.loads(out) if code == 0 else [])}
    if target["prebuiltWDABundleId"] not in apps:
        reasons.append(f"prebuilt WDA {target['prebuiltWDABundleId']} not installed; installing needs user consent")
    return apps.get(target["appId"])


def ios(target, shell, reasons, which=shutil.which):
    device = target["deviceId"]
    installed = None
    if target.get("prebuiltWDABundleId"):
        app = go_ios_apps(target, shell, which, reasons)
        if app:
            installed = bundle_version(app)
    elif target.get("virtualDevice"):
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
    expected = None
    app_path = local_app_path(target)
    if app_path and Path(app_path).exists():
        try:
            expected = bundle_version(artifact_plist(app_path))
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


def probe(private, shell, authorized, aapt, *, run_dir=None, require_proxy=False,
          allow_missing_proxy=False, system_ca=False, require_app_path=False,
          which=shutil.which, lan_ip=suggest_lan_ip, free_port=suggest_free_port, env=None):
    targets, routes = [], []
    environ = os.environ if env is None else env
    for target in private["targets"]:
        reasons, notes = [], []
        app_path = local_app_path(target)
        missing_app_path = bool(app_path and not Path(app_path).exists())
        if target["platform"] == "android":
            installed, expected = android(target, shell, aapt, reasons)
            if not (environ.get("ANDROID_HOME") or "").strip() and not (environ.get("ANDROID_SDK_ROOT") or "").strip():
                notes.append("ANDROID_HOME 和 ANDROID_SDK_ROOT 均未设置，启动 Appium 前需先导出")
        else:
            installed, expected = ios(target, shell, reasons, which)
        online = not any(r.startswith(("device not", "simulator not")) for r in reasons)
        if missing_app_path:
            if installed is not None and not require_app_path:
                notes.append("未使用失效安装包")
            else:
                reasons.append("appPath not found; ask the user to provide a local APK/IPA (app repos are read-only, never build or package)")
        if online and installed is None and not any(r.startswith("appPath not found") for r in reasons):
            if app_path:
                reasons.append("app not installed; installing needs user consent")
            else:
                reasons.append("app not installed and no local appPath provided; install it on the device (e.g. via TestFlight/store) or provide a local APK/IPA")
        if installed and expected and installed != expected:
            reasons.append(f"installed version {installed[0]} ({installed[1]}) differs from appPath "
                           f"{expected[0]} ({expected[1]})")
        allowed = target["deviceId"] in authorized
        if not allowed:
            reasons.append("device use not authorized by user")
        status = "BLOCKED" if reasons else "READY"
        entry = {"deviceId": target["deviceId"], "platform": target["platform"],
                 "virtualDevice": bool(target.get("virtualDevice")), "status": status, "reasons": reasons,
                 "installedVersion": list(installed) if installed else None,
                 "appPathVersion": list(expected) if expected else None}
        if notes:
            entry["notes"] = notes
        targets.append(entry)
        routes.append({"id": target["deviceId"], "ready": status == "READY", "authorized": allowed,
                       "resources": route_resources(target, private.get("proxy"))})
    network = probe_network(private, run_dir, shell, aapt, require_proxy=require_proxy,
                            allow_missing_proxy=allow_missing_proxy, system_ca=system_ca,
                            which=which, lan_ip=lan_ip, free_port=free_port)
    evidence = {"schemaVersion": 1, "probedAt": datetime.now(timezone.utc).isoformat(),
                "targets": targets, "network": network}
    return evidence, {"hostSlots": ["local"], "mobile": routes}


READ_ONLY_BOUNDARY = {
    "targetRepo": "read-only",
    "allowAppBuild": False,
    "packageSource": "user-provided-only",
}


def collect_user_actions(targets, network):
    actions = []
    target_reasons = [r for t in targets for r in t.get("reasons", [])]
    if any(r.startswith("appPath not found") or "package differs from appId" in r or "appPath version unreadable" in r
           for r in target_reasons):
        actions.append("ask the user to provide a valid local APK/IPA path (app repos are read-only; never edit, prebuild, build, or repackage)")
    if any("app not installed and no local appPath provided" in r for r in target_reasons):
        actions.append("ask the user to install the app on the device (e.g. via TestFlight/store) or provide a local APK/IPA (app repos are read-only; never edit, prebuild, build, or repackage)")
    if any("app not installed; installing needs user consent" in r or "differs from appPath" in r for r in target_reasons):
        actions.append("ask the user to confirm installing the user-provided appPath or provide a matching APK/IPA")
    if any("go-ios not found" in r for r in target_reasons):
        actions.append("ask the user to consent to installing go-ios (npm install -g go-ios), see references/appium.md")
    if any(r.startswith("prebuilt WDA") for r in target_reasons):
        actions.append("ask the user to confirm installing the enterprise-signed WDA IPA (ios install --path=<ipa> --udid=<udid>)")
    if any("device use not authorized" in r for r in target_reasons):
        actions.append("ask the user to authorize the target device")
    if network.get("status") in ("NEEDS_PROXY", "BLOCKED"):
        actions.append("ask the user to resolve proxy/CA prerequisites (provide a user-CA-trusting test APK, confirm --system-ca on a rooted device, or confirm --allow-missing-proxy; never edit or rebuild the app)")
    return actions


def main(argv=None, shell=shell_run, aapt=FIND, which=shutil.which, lan_ip=suggest_lan_ip, free_port=suggest_free_port,
         env=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("config", type=Path)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--authorize", action="append", default=[], help="deviceId the user agreed to use")
    parser.add_argument("--require-proxy", action="store_true", help="require mitmproxy config even if cases do not auto-match")
    parser.add_argument("--allow-missing-proxy", action="store_true",
                        help="record explicit user decision to skip proxy and keep network cases blocked")
    parser.add_argument("--system-ca", action="store_true",
                        help="confirm mitmproxy CA is installed in Android system store (rooted device)")
    parser.add_argument("--require-app-path", action="store_true",
                        help="require appPath to exist even when target appId is already installed on the device")
    args = parser.parse_args(argv)
    private = json.loads(args.config.read_text())
    evidence, inventory = probe(
        private, shell, set(args.authorize), find_aapt() if aapt is FIND else aapt,
        run_dir=args.run_dir, require_proxy=args.require_proxy,
        allow_missing_proxy=args.allow_missing_proxy, system_ca=args.system_ca,
        require_app_path=args.require_app_path, which=which, lan_ip=lan_ip, free_port=free_port, env=env,
    )
    write_json_atomic(run_layout.path(args.run_dir, "probe"), evidence)
    write_json_atomic(run_layout.path(args.run_dir, "inventory"), inventory)
    network = evidence["network"]
    net_ok = network["status"] in ("NOT_NEEDED", "READY", "SKIPPED_BY_USER")
    ready = all(t["status"] == "READY" for t in evidence["targets"]) and net_ok
    output = {
        "status": "READY" if ready else "BLOCKED",
        "probeEvidence": run_layout.rel(args.run_dir, "probe"),
        "inventory": run_layout.rel(args.run_dir, "inventory"),
        "targets": [{k: t[k] for k in ("deviceId", "status", "reasons", "notes") if k != "notes" or t.get("notes")}
                    for t in evidence["targets"]],
        "network": {k: network[k] for k in ("status", "cases", "reasons", "mitmdump", "suggestedProxy") if k in network},
        "readOnlyBoundary": READ_ONLY_BOUNDARY,
    }
    if not ready:
        output["userActionRequired"] = collect_user_actions(evidence["targets"], network)
    print(json.dumps(output, ensure_ascii=False))
    return 0 if ready else 2


if __name__ == "__main__":
    raise SystemExit(main())
