#!/usr/bin/env python3
"""Validate Argus mobile-private.json; report field names and reasons, never values."""
import json
import stat
import sys
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'argus/scripts'))
from execution import account_entries

TOP = {"schemaVersion", "appium", "targets", "service", "proxy", "accounts", "accountPools"}
COMMON = {"platform", "deviceId", "appId", "appPath", "virtualDevice", "credentialsRef"}
PLATFORM_FIELDS = {
    "android": {"required": ("systemPort",), "optional": ("chromedriverPort", "mjpegServerPort")},
    "ios": {"required": ("wdaLocalPort", "derivedDataPath"), "optional": ("mjpegServerPort", "prebuiltWDABundleId"),
            "signing": ("xcodeOrgId", "xcodeSigningId", "updatedWDABundleId")},
}
PORTS = ("systemPort", "chromedriverPort", "mjpegServerPort", "wdaLocalPort")
XCODE_BUILD = ("derivedDataPath", "xcodeOrgId", "xcodeSigningId", "updatedWDABundleId")


def blank(value):
    return not isinstance(value, str) or not value.strip()


def http_url(value):
    url = urlsplit(value) if isinstance(value, str) else None
    return bool(url and url.scheme in ("http", "https") and url.hostname)


def is_port(value):
    return type(value) is int and 1024 <= value <= 65535


def target_issues(index, target, used_ports):
    name = f"targets[{index}]"
    if not isinstance(target, dict):
        return [f"{name}: must be an object"]
    platform = target.get("platform")
    found = []
    if platform not in PLATFORM_FIELDS:
        found.append(f"{name}.platform: must be android or ios")
    spec = PLATFORM_FIELDS.get(platform, {})
    allowed = COMMON | set(spec.get("required", ())) | set(spec.get("optional", ())) | set(spec.get("signing", ()))
    found += [f"{name}.{key}: unsupported field" for key in sorted(set(target) - allowed) if platform in PLATFORM_FIELDS]
    for key in ("deviceId", "appId"):
        if blank(target.get(key)):
            found.append(f"{name}.{key}: required")
    app_path = target.get("appPath")
    if app_path not in (None, ""):
        if blank(app_path):
            found.append(f"{name}.appPath: must be text")
        else:
            path = Path(app_path)
            if not path.is_absolute():
                found.append(f"{name}.appPath: must be absolute")
            elif not path.exists():
                found.append(f"{name}.appPath: file not found")
    virtual = target.get("virtualDevice", False)
    if type(virtual) is not bool:
        found.append(f"{name}.virtualDevice: must be boolean")
    prebuilt = target.get("prebuiltWDABundleId") is not None
    if prebuilt:
        if blank(target["prebuiltWDABundleId"]):
            found.append(f"{name}.prebuiltWDABundleId: must be text")
        if virtual:
            found.append(f"{name}.prebuiltWDABundleId: physical devices only")
        found += [f"{name}.{key}: not used with prebuiltWDABundleId" for key in XCODE_BUILD if key in target]
        needed = ("wdaLocalPort",)
    else:
        needed = (*spec.get("required", ()), *(spec.get("signing", ()) if not virtual else ()))
    for key in needed:
        if target.get(key) in (None, ""):
            found.append(f"{name}.{key}: required")
    for key in PORTS:
        if key in target and target[key] is not None:
            if not is_port(target[key]):
                found.append(f"{name}.{key}: must be a port number")
            elif target[key] in used_ports:
                found.append(f"{name}.{key}: port already used")
            else:
                used_ports.add(target[key])
    for key in ("derivedDataPath", *spec.get("signing", ())):
        value = target.get(key)
        if value not in (None, "") and blank(value):
            found.append(f"{name}.{key}: must be text")
    if not blank(target.get("derivedDataPath")) and not Path(target["derivedDataPath"]).is_absolute():
        found.append(f"{name}.derivedDataPath: must be absolute")
    reference = target.get("credentialsRef")
    if reference is not None and (blank(reference) or not reference.startswith("env:") or not reference[4:].isidentifier()):
        found.append(f"{name}.credentialsRef: must name an environment variable")
    return found


def account_issues(data):
    found = []
    for role, entry in (data.get("accounts") or {}).items() if isinstance(data.get("accounts"), dict) else ():
        for key in ("username", "password"):
            if isinstance(entry, dict) and blank(entry.get(key)):
                found.append(f"accounts.{role}.{key}: required")
    if not found:
        try:
            account_entries(data)
        except ValueError as error:
            found.append(f"accounts: {error}")
    return found


def issues(path):
    if path.is_symlink() or not path.is_file():
        return ["config must be a regular file"]
    if stat.S_IMODE(path.stat().st_mode) != 0o600:
        return ["config permissions must be 0600"]
    data = json.loads(path.read_text())
    if not isinstance(data, dict):
        return ["config must be a JSON object"]
    found = [f"{key}: unsupported field" for key in sorted(set(data) - TOP)]
    if data.get("schemaVersion") != 1:
        found.append("schemaVersion: must be 1")
    appium = data.get("appium")
    if not isinstance(appium, dict) or blank(appium.get("serverUrl")):
        found.append("appium.serverUrl: required")
    elif not http_url(appium["serverUrl"]):
        found.append("appium.serverUrl: must be an HTTP URL")
    used_ports = set()
    if isinstance(appium, dict) and http_url(appium.get("serverUrl")):
        used_ports.add(urlsplit(appium["serverUrl"]).port or 4723)
    proxy = data.get("proxy")
    if proxy is not None:
        if not isinstance(proxy, dict) or blank(proxy.get("host")) or not is_port(proxy.get("port")) \
                or type(proxy.get("caInstalled")) is not bool or set(proxy) - {"host", "port", "caInstalled"}:
            found.append("proxy: needs host, port, and caInstalled boolean")
        else:
            used_ports.add(proxy["port"])
    targets = data.get("targets")
    if not isinstance(targets, list) or not targets:
        found.append("targets: at least one target is required")
    else:
        seen = set()
        for index, target in enumerate(targets):
            found += target_issues(index, target, used_ports)
            key = isinstance(target, dict) and (target.get("platform"), target.get("deviceId"))
            if key in seen:
                found.append(f"targets[{index}]: duplicate platform and deviceId")
            seen.add(key)
    service = data.get("service")
    if not isinstance(service, dict) or blank(service.get("baseUrl")):
        found.append("service.baseUrl: required")
    elif set(service) != {"baseUrl"} or not http_url(service["baseUrl"]):
        found.append("service.baseUrl: must be an HTTP URL")
    return found + account_issues(data)


def validate(path):
    """Raise ValueError naming the broken fields; values never appear in the message."""
    found = issues(path)
    if found:
        raise ValueError("; ".join(found))


if __name__ == "__main__":
    try:
        if len(sys.argv) != 2:
            raise ValueError("usage: validate_config.py <mobile-private.json>")
        found = issues(Path(sys.argv[1]))
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        print("BLOCKED: unreadable mobile private config; inspect locally", file=sys.stderr)
        raise SystemExit(2)
    if found:
        print("BLOCKED: ask the user to provide or fill these fields locally (app repos are read-only; APK/IPA must be user-provided)", file=sys.stderr)
        print("\n".join("- " + item for item in found), file=sys.stderr)
        raise SystemExit(2)
    print("mobile config valid")
