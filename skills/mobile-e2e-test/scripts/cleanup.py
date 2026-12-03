#!/usr/bin/env python3
"""Stop run-started mobile services (proxy, iOS WDA, Appium) and release runtime temporary files.

Usage:
  python3 cleanup.py <runDir> [--config <mobile-private.json>] [--device <deviceId>] [--user-consented] [--timeout <s>]
Stops services in reverse dependency order (iOS network -> device proxy -> mitmdump -> iOS WDA -> Appium Server),
then removes run-scoped temporary markers/caches (current-case, harness pytest/python caches, stopped tmp/ scratch)
and the videos of passed attempts that interaction-review.json does not cite.
Preserves all other execution evidence, logs (server.log, wda/*.log, proxy.log, *.jsonl), results, reports, and external caches.
Idempotent: running again after cleanup returns CLEANED (exit 0); returns BLOCKED (exit 2) if a service or proxy could not be released.
"""
import argparse
import json
from pathlib import Path
import shutil
import sys

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS.parents[1] / "argus/scripts"))

import appium_server  # noqa: E402
import devicenet  # noqa: E402
import netproxy  # noqa: E402
import wda  # noqa: E402
from common import run_layout  # noqa: E402


def _has_symlink(path: Path) -> bool:
    return path.is_symlink() or (path.is_dir() and any(p.is_symlink() for p in path.rglob("*")))


def _clean_runtime_files(run_dir: Path) -> tuple[list[str], list[str]]:
    removed, remaining_tmp = [], []

    marker = run_layout.path(run_dir, "network") / "current-case"
    if marker.is_file() and not marker.is_symlink():
        marker.unlink(missing_ok=True)
        removed.append(marker.relative_to(run_dir).as_posix())
    net_dir = marker.parent
    if net_dir.is_dir() and not net_dir.is_symlink() and not any(net_dir.iterdir()):
        net_dir.rmdir()

    harness = run_dir / "harness"
    if harness.is_dir() and not harness.is_symlink():
        pytest_cache = harness / ".pytest_cache"
        if pytest_cache.exists() and not _has_symlink(pytest_cache):
            shutil.rmtree(pytest_cache)
            removed.append("harness/.pytest_cache")
        for cache_dir in sorted(harness.rglob("__pycache__")):
            rel = cache_dir.relative_to(harness)
            if ".venv" in rel.parts or not cache_dir.is_dir() or _has_symlink(cache_dir):
                continue
            shutil.rmtree(cache_dir)
            removed.append(f"harness/{rel.as_posix()}")

    tmp_root = run_dir / "tmp"
    if tmp_root.is_dir() and not tmp_root.is_symlink():
        manifest_path = run_dir / "manifest.json"
        run_id = None
        if manifest_path.is_file():
            try:
                run_id = json.loads(manifest_path.read_text(encoding="utf-8")).get("runId")
            except (OSError, ValueError):
                run_id = None
        for task_dir in sorted(tmp_root.iterdir()):
            if task_dir.is_symlink() or not task_dir.is_dir():
                remaining_tmp.append(task_dir.relative_to(run_dir).as_posix())
                continue
            for attempt_dir in sorted(task_dir.iterdir()):
                rel = attempt_dir.relative_to(run_dir).as_posix()
                if attempt_dir.is_symlink() or not attempt_dir.is_dir() or _has_symlink(attempt_dir):
                    remaining_tmp.append(rel)
                    continue
                owner_path = attempt_dir / "owner.json"
                can_remove = False
                if owner_path.is_file() and not owner_path.is_symlink():
                    try:
                        owner = json.loads(owner_path.read_text(encoding="utf-8"))
                        attempt_num = int(attempt_dir.name)
                        can_remove = (
                            isinstance(owner, dict)
                            and owner.get("state") == "stopped"
                            and owner.get("taskId") == task_dir.name
                            and owner.get("attempt") == attempt_num
                            and (run_id is None or owner.get("runId") == run_id)
                        )
                    except (OSError, ValueError, TypeError):
                        can_remove = False
                if can_remove:
                    shutil.rmtree(attempt_dir)
                    removed.append(rel)
                else:
                    remaining_tmp.append(rel)
            if task_dir.is_dir() and not any(task_dir.iterdir()):
                task_dir.rmdir()
        if tmp_root.is_dir() and not any(tmp_root.iterdir()):
            tmp_root.rmdir()

    removed.extend(_drop_passed_videos(run_dir))
    return removed, remaining_tmp


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _drop_passed_videos(run_dir: Path) -> list[str]:
    raw_path = run_layout.path(run_dir, "appiumResults")
    review_path = run_layout.path(run_dir, "interactionReview")
    try:
        raw = json.loads(raw_path.read_text(encoding="utf-8")) if raw_path.is_file() else {}
        cited = set(_strings(json.loads(review_path.read_text(encoding="utf-8")))) if review_path.is_file() else set()
    except (OSError, ValueError):
        return []
    removed = []
    for run in raw.get("runs") or []:
        for test in run.get("tests") or []:
            ref = (test.get("evidence") or {}).get("video")
            if test.get("outcome") != "passed" or not isinstance(ref, str) or ref in cited:
                continue
            path = run_dir / ref
            if path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(run_layout.path(run_dir, "caseEvidenceRoot")):
                path.unlink()
                removed.append(ref)
    return removed


def _clear_network_caps(run_dir: Path) -> None:
    caps_path = run_layout.path(run_dir, "capabilities")
    if not caps_path.is_file():
        return
    try:
        available = set(json.loads(caps_path.read_text(encoding="utf-8")).get("available", []))
    except (OSError, ValueError):
        return
    if available & set(devicenet.NETWORK_CAPS):
        devicenet.update_capabilities(run_dir, False)


def cleanup_run(
    run_dir: Path,
    *,
    config_path: Path | None = None,
    device: str | None = None,
    user_consented: bool = False,
    timeout: float = 10.0,
    shell=devicenet.shell_run,
    check_ready=appium_server.ready,
    check_tcp=netproxy.tcp_reachable,
    ios_wda=devicenet.ios_wda,
) -> tuple[int, dict]:
    run_dir = Path(run_dir).resolve()
    private = None
    if config_path is not None:
        private = json.loads(Path(config_path).read_text(encoding="utf-8"))

    blocked = False

    # 1. Bring iOS devices this run took offline back online first; the Wi-Fi proxy page needs Wi-Fi on.
    device_network = {}
    for state_file in sorted(run_dir.glob(devicenet.ios_network_ref(run_dir, "*"))):
        target_device = json.loads(state_file.read_text(encoding="utf-8"))["deviceId"]
        target = next((t for t in (private or {}).get("targets", []) if t.get("deviceId") == target_device), None)
        if not user_consented or target is None:
            device_network[target_device] = {
                "status": "BLOCKED",
                "reason": "restoring iOS network needs --user-consented and --config (or run devicenet.py network --mode online)",
            }
        else:
            device_network[target_device] = devicenet.network(run_dir, target, "online", shell, wda=ios_wda)
        blocked = blocked or device_network[target_device]["status"] == "BLOCKED"

    # 1b. Restore device network proxy if recorded.
    device_proxy_path = run_dir / devicenet.record_ref(run_dir)
    if device_proxy_path.is_file():
        recorded = json.loads(device_proxy_path.read_text(encoding="utf-8"))
        target_device = device or recorded.get("deviceId")
        if not user_consented:
            device_proxy = {
                "status": "BLOCKED",
                "reason": "device proxy restoration needs --user-consented and --config (or run devicenet.py clear-proxy)",
            }
            blocked = True
        elif private is None:
            device_proxy = {
                "status": "BLOCKED",
                "reason": "device proxy restoration needs --config <mobile-private.json>",
            }
            blocked = True
        else:
            target = next((t for t in private.get("targets", []) if t.get("deviceId") == target_device), None)
            if target is None:
                device_proxy = {
                    "status": "BLOCKED",
                    "reason": f"device {target_device} not found in mobile-private.json",
                }
                blocked = True
            else:
                device_proxy = devicenet.clear_proxy(run_dir, target, shell, wda=ios_wda)
                if device_proxy["status"] == "BLOCKED":
                    blocked = True
    else:
        device_proxy = {"status": "NOT_SET"}

    # 2. Stop mitmdump proxy if started for this run.
    proxy_code, proxy_report = netproxy.stop(run_dir, check_tcp=check_tcp)
    if proxy_code != 0:
        blocked = True
    if not (run_dir / netproxy.state_ref(run_dir)).is_file() and not device_proxy_path.is_file():
        _clear_network_caps(run_dir)

    # 3. Stop iOS prebuilt WDA (runwda + forward) processes started for this run.
    wda_code, wda_report = wda.stop_all(run_dir, device=device, timeout=timeout, check_ready=check_ready)
    if wda_code != 0:
        blocked = True

    # 4. Stop Appium server started for this run.
    appium_code, appium_report = appium_server.stop_server(run_dir, timeout=timeout, check_ready=check_ready)
    if appium_code != 0:
        blocked = True

    # 5. Release run-scoped temporary files, caches and uncited passed-attempt videos.
    removed_files, remaining_tmp = _clean_runtime_files(run_dir)

    report = {
        "status": "BLOCKED" if blocked else "CLEANED",
        "deviceProxy": device_proxy,
        "deviceNetwork": device_network,
        "netproxy": proxy_report,
        "wda": wda_report,
        "appium": appium_report,
        "removedFiles": removed_files,
        "remainingTmp": remaining_tmp,
    }
    return (2 if blocked else 0), report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--config", type=Path, help="projectDir/mobile-private.json (needed when restoring device proxy)")
    parser.add_argument("--device", help="limit WDA/proxy cleanup to one deviceId; omit to stop all WDA devices in run")
    parser.add_argument("--user-consented", action="store_true", help="the user approved restoring the device proxy and network")
    parser.add_argument("--timeout", type=float, default=10.0)
    args = parser.parse_args(argv)
    if not args.run_dir.is_dir():
        print(json.dumps({"status": "BLOCKED", "reason": f"run directory not found: {args.run_dir}"}, ensure_ascii=False))
        return 2
    code, report = cleanup_run(
        args.run_dir,
        config_path=args.config,
        device=args.device,
        user_consented=args.user_consented,
        timeout=args.timeout,
    )
    print(json.dumps(report, ensure_ascii=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
