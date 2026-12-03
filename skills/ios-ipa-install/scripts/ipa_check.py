#!/usr/bin/env python3
"""Report an IPA's bundle, version and signing type, and whether it can be sideloaded onto a device.

Usage: python3 -I ipa_check.py <ipa> [--udid <udid>]
Prints JSON; exit 0 = installable, 2 = blocked (reasons listed).
"""
import argparse
from datetime import datetime, timezone
import json
import plistlib
import re
import sys
import zipfile


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("ipa")
    parser.add_argument("--udid")
    args = parser.parse_args()
    with zipfile.ZipFile(args.ipa) as ipa:
        names = ipa.namelist()
        app = next(m.group(1) for n in names if (m := re.match(r"Payload/([^/]+\.app)/Info\.plist$", n)))
        info = plistlib.loads(ipa.read(f"Payload/{app}/Info.plist"))
        raw = ipa.read(f"Payload/{app}/embedded.mobileprovision") \
            if f"Payload/{app}/embedded.mobileprovision" in names else b""
    profile = plistlib.loads(raw[raw.find(b"<?xml"):raw.find(b"</plist>") + 8]) if raw else {}
    devices = profile.get("ProvisionedDevices")
    if not profile:
        signing = "unsigned"
    elif profile.get("ProvisionsAllDevices"):
        signing = "enterprise"
    elif devices:
        signing = "development" if profile.get("Entitlements", {}).get("get-task-allow") else "ad-hoc"
    else:
        signing = "app-store"
    reasons = []
    if signing in ("unsigned", "app-store"):
        reasons.append(f"{signing} IPA cannot be sideloaded; ask for an ad-hoc, enterprise or development build, or use TestFlight")
    expires = profile.get("ExpirationDate")
    if expires and expires.replace(tzinfo=timezone.utc) < datetime.now(timezone.utc):
        reasons.append("provisioning profile expired")
    if args.udid and devices is not None and args.udid not in devices:
        reasons.append("device UDID not in provisioning profile; ask the developer to register it and re-sign")
    report = {
        "app": app,
        "bundleId": info.get("CFBundleIdentifier"),
        "version": [info.get("CFBundleShortVersionString"), info.get("CFBundleVersion")],
        "minimumOS": info.get("MinimumOSVersion"),
        "isWDA": any(n.startswith(f"Payload/{app}/PlugIns/") and ".xctest/" in n for n in names),
        "signing": signing,
        "team": profile.get("TeamName"),
        "expires": expires.isoformat() if expires else None,
        "provisionedDevices": len(devices) if devices is not None else None,
        "status": "BLOCKED" if reasons else "INSTALLABLE",
        "reasons": reasons,
    }
    print(json.dumps(report, ensure_ascii=False))
    return 2 if reasons else 0


if __name__ == "__main__":
    sys.exit(main())
