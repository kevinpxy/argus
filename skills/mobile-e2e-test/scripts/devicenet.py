#!/usr/bin/env python3
"""Point a device at the run's proxy, switch its network, and restore it; every change is read back.

Usage:
  python3 devicenet.py set-proxy   <mobile-private.json> <runDir> --device <id> --user-consented [--system-ca]
  python3 devicenet.py clear-proxy <mobile-private.json> <runDir> --device <id> --user-consented
  python3 devicenet.py network     <mobile-private.json> <runDir> --device <id> --mode online|offline|airplane --user-consented
set-proxy verifies proxy liveness and Android 7+ APK user CA trust (for HTTPS targets), then adds
network-observe / network-fault to the run's capabilities.json only when the readback matches and
proxy.caInstalled is true; clear-proxy restores the recorded previous value and removes them.
iOS goes through WDA (wda.py start first): set-proxy fills Settings > Wi-Fi > Configure Proxy and proves it by
opening HTTP then HTTPS probe URLs in Safari that must reach the run's mitmdump; the HTTPS probe proves CA trust
(proxy.caInstalled is ignored on iOS), and when it fails Safari downloads the CA profile from the probe host while the user
finishes install + trust on the device. airplane flips the Settings switch; offline holds a go-ios 100%-loss
device condition until online.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import time

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS.parents[1] / "argus/scripts"))
from common import run_layout, write_json_atomic  # noqa: E402
from appium_server import pid_alive, terminate_pids  # noqa: E402
import iossettings  # noqa: E402
from netproxy import CA_PATH, PROBE_HOST, probe_seen, tcp_reachable  # noqa: E402
from probe import FIND, find_aapt, inspect_android_apk_tls  # noqa: E402

NETWORK_CAPS = ("network-fault", "network-observe")

MODES = {"offline": ["svc wifi disable", "svc data disable", "cmd connectivity airplane-mode disable"],
         "airplane": ["cmd connectivity airplane-mode enable"],
         "online": ["cmd connectivity airplane-mode disable", "svc wifi enable", "svc data enable"]}
LOSS_CONDITION = ("SlowNetworkCondition", "SlowNetwork100PctLoss")
CA_DOWNLOAD_URL = f"http://{PROBE_HOST}{CA_PATH}"
# Non-supervised iPhones only accept a CA after on-device confirmation (passcode + trust switch); no host tool can do it.
IOS_CA_STEPS = [
    f"Safari on the device was sent to {CA_DOWNLOAD_URL} through the proxy: tap Allow to download the profile "
    "(if no prompt appears, open that URL in Safari again while the Wi-Fi proxy is set)",
    "Settings > General > VPN & Device Management (通用 > VPN与设备管理) > mitmproxy > Install, enter the passcode",
    "Settings > General > About > Certificate Trust Settings (通用 > 关于本机 > 证书信任设置) > turn on mitmproxy",
    "rerun devicenet.py set-proxy; it re-probes HTTPS and enables network capabilities once the handshake succeeds",
]


def ios_network_ref(run_dir, device):
    return f"{run_layout.rel(run_dir, 'network')}/ios-network-{device}.json"


def record_ref(run_dir):
    return f"{run_layout.rel(run_dir, 'network')}/device-proxy.json"


def ios_wda(target):
    return iossettings.Wda(target["wdaLocalPort"])


def spawn(cmd, log):
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("ab") as out:
        return subprocess.Popen(cmd, stdout=out, stderr=subprocess.STDOUT, start_new_session=True).pid


def shell_run(cmd):
    done = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    return done.returncode, done.stdout


def adb(shell, device, command):
    return shell(["adb", "-s", device, "shell", *command.split()])


def read_proxy(shell, device):
    return adb(shell, device, "settings get global http_proxy")[1].strip()


def update_capabilities(run_dir, add):
    path = run_layout.path(run_dir, "capabilities")
    available = set(json.loads(path.read_text()).get("available", [])) if path.is_file() else set()
    available = available | set(NETWORK_CAPS) if add else available - set(NETWORK_CAPS)
    write_json_atomic(path, {"available": sorted(available)})


def set_proxy(run_dir, target, proxy, shell, *, tcp_check=None, service_url=None, system_ca=False, aapt=FIND,
              wda=ios_wda, probe_wait=15.0):
    if not isinstance(proxy, dict) or not proxy.get("host") or not proxy.get("port"):
        update_capabilities(run_dir, False)
        return {"status": "BLOCKED", "reason": "proxy not configured in mobile-private.json"}
    device, wanted = target["deviceId"], f"{proxy['host']}:{proxy['port']}"
    if tcp_check is not None and not tcp_check(proxy["host"], proxy["port"]):
        update_capabilities(run_dir, False)
        return {"status": "BLOCKED", "reason": f"proxy {wanted} is not listening; start it with netproxy.py start"}
    if target["platform"] != "android":
        return set_ios_proxy(run_dir, target, proxy, wda(target), probe_wait)
    apk_tls = None
    if service_url and target.get("appPath") and not system_ca:
        resolved_aapt = find_aapt() if aapt is FIND else aapt
        apk_tls = inspect_android_apk_tls(target["appPath"], service_url, shell, resolved_aapt)
        if apk_tls["trustsUserCa"] is False:
            update_capabilities(run_dir, False)
            return {"status": "BLOCKED", "reason": apk_tls["reason"], "apkTls": apk_tls}
    record_path = Path(run_dir) / record_ref(run_dir)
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


def wait_probe(run_dir, token, probe_wait):
    deadline = time.monotonic() + probe_wait
    while not probe_seen(run_dir, token) and time.monotonic() < deadline:
        time.sleep(0.5)
    return probe_seen(run_dir, token)


def set_ios_proxy(run_dir, target, proxy, client, probe_wait):
    device, record_path = target["deviceId"], Path(run_dir) / record_ref(run_dir)
    update_capabilities(run_dir, False)
    if not client.ready():
        return {"status": "BLOCKED", "reason": "WDA not reachable on wdaLocalPort; start it with wda.py start"}
    token = f"{device}-{time.time_ns()}"
    tls_token = f"{token}-tls"
    try:
        with client:
            previous, mode = iossettings.set_wifi_proxy(client, proxy["host"], proxy["port"])
            if record_path.is_file():
                previous = json.loads(record_path.read_text())["previous"]
            write_json_atomic(record_path, {"deviceId": device, "platform": "ios", "previous": previous,
                                            "wanted": f"{proxy['host']}:{proxy['port']}", "readback": mode,
                                            "caInstalled": proxy["caInstalled"]})
            client.open_url(f"http://{PROBE_HOST}/{token}")
            reached = mode == "manual" and wait_probe(run_dir, token, probe_wait)
            trusted = False
            if reached:
                # proxy.caInstalled is only a declaration; an HTTPS probe proves the device trusts the mitmproxy CA.
                client.open_url(f"https://{PROBE_HOST}/{tls_token}")
                trusted = wait_probe(run_dir, tls_token, probe_wait)
                if not trusted:
                    client.open_url(CA_DOWNLOAD_URL)
    except (iossettings.SettingsError, OSError) as exc:
        return {"status": "BLOCKED", "reason": str(exc)}
    if not reached:
        return {"status": "BLOCKED", "readback": mode,
                "reason": "Safari probe did not reach the proxy; check Wi-Fi proxy and that the device shares the host network"}
    if not trusted:
        return {"status": "BLOCKED", "readback": mode, "probe": token,
                "reason": "device does not trust the mitmproxy CA: the HTTPS probe failed the TLS handshake, "
                          "so HTTPS requests cannot be observed or faulted (proxy.caInstalled is not proof)",
                "userActionRequired": IOS_CA_STEPS}
    update_capabilities(run_dir, True)
    return {"status": "SET", "readback": mode, "probe": token, "tlsProbe": tls_token, "warnings": [],
            "capabilities": list(NETWORK_CAPS)}


def clear_proxy(run_dir, target, shell, *, wda=ios_wda):
    record_path = Path(run_dir) / record_ref(run_dir)
    if target["platform"] != "android":
        return clear_ios_proxy(run_dir, record_path, wda(target))
    previous = json.loads(record_path.read_text())["previous"] if record_path.is_file() else ":0"
    adb(shell, target["deviceId"], "settings put global http_proxy " + (previous if previous not in ("", "null") else ":0"))
    readback = read_proxy(shell, target["deviceId"])
    update_capabilities(run_dir, False)
    if readback not in (previous, ":0", "null", ""):
        return {"status": "BLOCKED", "reason": "proxy readback after restore differs; restore it on the device by hand"}
    record_path.unlink(missing_ok=True)
    return {"status": "RESTORED", "readback": readback}


def clear_ios_proxy(run_dir, record_path, client):
    update_capabilities(run_dir, False)
    if not record_path.is_file():
        return {"status": "NOT_SET"}
    previous = json.loads(record_path.read_text())["previous"]
    try:
        with client:
            readback = iossettings.restore_wifi_proxy(client, previous)
    except (iossettings.SettingsError, OSError) as exc:
        return {"status": "BLOCKED", "reason": f"{exc}; restore the Wi-Fi proxy on the device by hand"}
    if readback != previous["mode"]:
        return {"status": "BLOCKED", "reason": "Wi-Fi proxy readback after restore differs; restore it by hand"}
    record_path.unlink(missing_ok=True)
    return {"status": "RESTORED", "readback": readback}


def ios_network(run_dir, target, mode, shell, client, spawn_process):
    device = target["deviceId"]
    state_path = Path(run_dir) / ios_network_ref(run_dir, device)
    state = json.loads(state_path.read_text()) if state_path.is_file() else {"deviceId": device}
    if mode != "offline" and state.get("conditionPid"):
        terminate_pids([state.pop("conditionPid")])
    if mode == "offline" and not pid_alive(state.get("conditionPid", -1)):
        code, listed = shell(["ios", "devicestate", "list", f"--udid={device}"])
        if code != 0 or LOSS_CONDITION[1] not in listed:
            return {"status": "BLOCKED", "reason": f"go-ios devicestate does not offer {LOSS_CONDITION[1]}: {listed[-300:]}"}
        log = run_layout.path(run_dir, "network") / f"devicestate-{device}.log"
        pid = spawn_process(["ios", "devicestate", "enable", *LOSS_CONDITION, f"--udid={device}"], log)
        time.sleep(2)
        if not pid_alive(pid):
            write_json_atomic(state_path, state)
            return {"status": "BLOCKED", "reason": "ios devicestate enable exited early", "logRef": str(log)}
        state["conditionPid"] = pid
    if mode != "offline" and (mode == "airplane" or state.get("airplane")):
        if not client.ready():
            return {"status": "BLOCKED", "reason": "WDA not reachable on wdaLocalPort; start it with wda.py start"}
        try:
            with client:
                readback = iossettings.set_airplane(client, mode == "airplane")
        except (iossettings.SettingsError, OSError) as exc:
            return {"status": "BLOCKED", "reason": str(exc)}
        if readback != ("1" if mode == "airplane" else "0"):
            return {"status": "BLOCKED", "reason": f"Airplane Mode switch reads {readback}"}
        state["airplane"] = mode == "airplane"
    if mode == "online":
        state_path.unlink(missing_ok=True)
    else:
        write_json_atomic(state_path, state)
    return {"status": "SET", "mode": mode}


def network(run_dir, target, mode, shell, *, wda=ios_wda, spawn_process=spawn):
    if target["platform"] != "android":
        return ios_network(run_dir, target, mode, shell, wda(target), spawn_process)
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
            report = network(args.run_dir, target, args.mode, shell)
    print(json.dumps(report, ensure_ascii=False))
    return 2 if report["status"] == "BLOCKED" else 0


if __name__ == "__main__":
    raise SystemExit(main())
