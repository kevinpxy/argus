"""Argus mobile harness: session, accounts, capability gate, per-case evidence and raw results.

Copied into <run>/harness by scaffold.py. Business steps live in tests/; this file stays business-neutral.
Options: --mobile-private <file> --device <deviceId> [--binding <claim binding json>] [--permissions auto|manual]
"""
import base64
from datetime import datetime, timezone
import hashlib
import importlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

import pytest

HARNESS = Path(__file__).resolve().parent
RUN = HARNESS.parent
sys.path.insert(0, str(HARNESS))
import mobile_kit  # noqa: E402


def now():
    return datetime.now(timezone.utc).isoformat()


def argus_scripts():
    settings = json.loads((HARNESS / "harness.json").read_text())
    sys.path.insert(0, settings["argusScripts"])


def run_path(key, **fields):
    """run 内文件位置取自 setup-argus 的路径表，经 argus common 导入。"""
    argus_scripts()
    from common import run_layout
    return run_layout.path(RUN, key, **fields)


def mobile_scripts():
    settings = json.loads((HARNESS / "harness.json").read_text())
    path = settings.get("mobileScripts") or str(Path(settings["argusScripts"]).parents[1] / "mobile-e2e-test/scripts")
    if path not in sys.path:
        sys.path.insert(0, path)


def pytest_addoption(parser):
    group = parser.getgroup("argus")
    group.addoption("--mobile-private", help="projectDir/mobile-private.json")
    group.addoption("--device", help="deviceId of the leased target")
    group.addoption("--binding", help="binding JSON returned by scheduler claim")
    group.addoption("--permissions", choices=("auto", "manual"), default="auto",
                    help="auto grants permissions through caps; manual leaves dialogs to the case")
    group.addoption("--discover-out", help="write [{caseId, automationRef}] and stop after collection")


def script_hash():
    """Fingerprint of tests/ (specs and helpers); a failure followed by a pass under a new hash is a script repair."""
    digest = hashlib.sha256()
    for path in sorted(p for p in (HARNESS / "tests").rglob("*") if p.is_file() and "__pycache__" not in p.parts):
        digest.update(path.relative_to(HARNESS).as_posix().encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def pytest_configure(config):
    config.argus_tests = {}
    config.argus_started = now()
    config.argus_script_hash = script_hash()
    config.argus_mobile_state = mobile_kit.MobileState()


def pytest_collection_modifyitems(session, config, items):
    if not config.getoption("discover_out"):
        argus_scripts()
        from lifecycle import validate_published_scripts
        try:
            validate_published_scripts(RUN)
        except (ValueError, OSError, KeyError, TypeError) as error:
            raise pytest.UsageError("published scripts changed: " + str(error)) from error
    rows, problems = [], []
    for item in items:
        marks = list(item.iter_markers("case"))
        if len(marks) != 1 or len(marks[0].args) != 1:
            problems.append(f"{item.nodeid}: needs exactly one @pytest.mark.case(caseId)")
            continue
        try:
            checks = mobile_kit.required_checks(item)
        except ValueError as error:
            problems.append(f"{item.nodeid}: {error}")
            continue
        needs = sorted({c for mark in item.iter_markers("needs") for c in mark.args})
        rows.append({
            "caseId": marks[0].args[0],
            "automationRef": "harness/" + item.nodeid,
            "needs": needs,
            "requiredChecks": checks,
            "file": str(item.path),
            "qualname": getattr(getattr(item, "function", None), "__qualname__",
                                getattr(item, "originalname", item.name)),
        })
    if config.getoption("discover_out"):
        Path(config.getoption("discover_out")).write_text(json.dumps({"tests": rows, "problems": problems}))
        items[:] = []
    elif problems:
        raise pytest.UsageError("; ".join(problems))


def available_capabilities():
    path = run_path("capabilities")
    return set(json.loads(path.read_text()).get("available", [])) if path.is_file() else set()


def pytest_runtest_setup(item):
    needed = [c for mark in item.iter_markers("needs") for c in mark.args]
    missing = [c for c in needed if c not in available_capabilities()]
    if missing:
        item.argus_blocked = "missing capability: " + ", ".join(missing)
        pytest.skip(item.argus_blocked)


@pytest.fixture(scope="session")
def private(pytestconfig):
    argus_scripts()
    from execution import private_file
    return private_file(Path(pytestconfig.getoption("mobile_private")))


@pytest.fixture(scope="session")
def target(pytestconfig, private):
    device = pytestconfig.getoption("device")
    matches = [t for t in private["targets"] if t["deviceId"] == device]
    if len(matches) != 1:
        pytest.exit("BLOCKED: --device must name exactly one configured target", returncode=2)
    return matches[0]


@pytest.fixture(scope="session")
def driver(pytestconfig, private, target):
    caps = mobile_kit.build_caps(target, auto_permissions=pytestconfig.getoption("permissions") == "auto")
    with mobile_kit.open_session(private["appium"]["serverUrl"], caps) as session:
        if target.get("platform") == "ios":
            session._argus_wda_bundle_id = mobile_kit.wda_bundle_id(target)
            session._argus_target_virtual = bool(target.get("virtualDevice"))
        record = {"sessionId": session.session_id, "capabilities": session.capabilities, "startedAt": now()}
        write_json(run_path("sessions") / f"{session.session_id}.json", record)
        yield session



@pytest.fixture(scope="session")
def accounts(pytestconfig, private):
    """Accounts reserved by the claim binding: (role, tenant) -> instances in binding order; credentials stay in memory."""
    from execution import resolve_accounts
    binding = json.loads(Path(pytestconfig.getoption("binding")).read_text())
    resolved = resolve_accounts(private, binding)
    keyed = {}
    for ref, account in zip(binding.get("accountRefs", []), resolved):
        tenant = ref[2] if ref[0] == "accountPools" else account.get("tenant", "")
        keyed.setdefault((ref[1], tenant), []).append(account)
    return keyed


@pytest.fixture(scope="session")
def mobile_state(pytestconfig):
    """Session-scoped read-only precondition state tracker with automatic failure/session invalidation."""
    return pytestconfig.argus_mobile_state


@pytest.fixture
def login_as(request, driver, accounts, mobile_state):
    """login_as(role, tenant="", instance=0, actor=None) runs app_login.login and records redacted actor identity."""
    def login(role, tenant="", instance=0, actor=None):
        from execution import account_resources
        mobile_state.invalidate()
        account = accounts[(role, tenant)][instance]
        importlib.import_module("app_login").login(driver, account)
        records = getattr(request.node, "argus_actors", None)
        if records is None:
            records = []
            request.node.argus_actors = records
        records.append({
            "alias": actor or "", "role": role, "tenant": tenant,
            "instance": instance, "identities": account_resources(account),
        })
    return login


@pytest.fixture
def mobile_assertions(request, driver):
    def unavailable(message):
        request.node.argus_blocked = message
        pytest.skip(message)

    assertions = mobile_kit.MobileAssertions(driver, unavailable)
    request.node.argus_assertions = assertions
    return assertions


@pytest.fixture
def measure_typography(request, driver, target):
    """Measure field font size, line height and screenshot ink height into this case's attempt evidence."""
    def _measure(fields, **kwargs):
        records = getattr(request.node, "argus_typography", None)
        if records is None:
            records = []
            request.node.argus_typography = records
        index = len(records) + 1
        suffix = "" if index == 1 else f"-{index}"
        kwargs.setdefault("filename", f"typography{suffix}.json")
        kwargs.setdefault("screenshot_name", f"typography{suffix}.png")
        kwargs.setdefault("platform", target.get("platform"))
        result = mobile_kit.measure_typography(
            driver, fields, evidence_dir=request.node.argus_dir, **kwargs,
        )
        records.append(result)
        return result

    return _measure


@pytest.fixture
def precondition_ids(request):
    """Record IDs per fixture index from the case's precondition record; a missing receipt blocks the case."""
    case = request.node.get_closest_marker("case").args[0]
    path = run_path("precondition", case=case)
    if not path.is_file():
        request.node.argus_blocked = f"missing precondition evidence: {path.relative_to(RUN)}"
        pytest.skip(request.node.argus_blocked)
    content = path.read_bytes()
    request.node.argus_precondition_hash = hashlib.sha256(content).hexdigest()
    return {item["index"]: item["ids"] for item in json.loads(content).get("items", [])}


@pytest.fixture
def network_summary(request):
    """Read the redacted per-case proxy summary recorded by netproxy.py."""
    case = request.node.get_closest_marker("case").args[0]
    mobile_scripts()
    import netproxy
    return lambda case_id=None: netproxy.summary(RUN, case_id or case)


@pytest.fixture(autouse=True)
def case_evidence(request):
    """Mark the current case for the network proxy and record video when the case drives the app."""
    case = request.node.get_closest_marker("case").args[0]
    current_case = run_path("network") / "current-case"
    current_case.parent.mkdir(parents=True, exist_ok=True)
    current_case.write_text(case)
    request.node.argus_dir = run_path("caseEvidence", case=case) / request.config.argus_started.replace(":", "")
    request.node.argus_ui_driver_used = False
    session, recording, mjpeg = None, False, None
    try:
        session = request.getfixturevalue("driver") if "driver" in request.fixturenames else None
        request.node.argus_ui_driver_used = session is not None
        state = getattr(request.config, "argus_mobile_state", None)
        if state is not None:
            state.begin_case(getattr(session, "session_id", None), ui_used=session is not None)
        caps = getattr(session, "capabilities", {})
        port = caps.get("mjpegServerPort", caps.get("appium:mjpegServerPort"))
        if str(caps.get("platformName", "")).lower() == "android" and port:
            try:
                mjpeg = start_mjpeg_recording(port, request.node.argus_dir)
            except Exception as error:
                request.node.argus_recording_error = str(error)[:1000]
        elif session is not None and not getattr(session, "_argus_recording_error", None):
            screen_recording(session, "start_recording_screen")
            recording = not getattr(session, "_argus_recording_error", None)
        yield
    finally:
        try:
            if mjpeg is not None:
                try:
                    video = stop_mjpeg_recording(mjpeg)
                    request.node.argus_video = str(video.relative_to(RUN))
                except Exception as error:
                    request.node.argus_recording_error = str(error)[:1000]
            elif recording:
                content = screen_recording(session, "stop_recording_screen")
                if content is not None:
                    request.node.argus_dir.mkdir(parents=True, exist_ok=True)
                    video = request.node.argus_dir / "video.mp4"
                    video.write_bytes(base64.b64decode(content))
                    request.node.argus_video = str(video.relative_to(RUN))
        finally:
            request.node.argus_recording_error = (getattr(request.node, "argus_recording_error", None)
                                                  or getattr(session, "_argus_recording_error", None))
            current_case.write_text("")


def start_mjpeg_recording(port, directory):
    directory.mkdir(parents=True, exist_ok=True)
    fd, filename = tempfile.mkstemp(prefix="video-", suffix=".mp4", dir=directory)
    os.close(fd)
    video = Path(filename)
    log = tempfile.TemporaryFile()
    try:
        process = subprocess.Popen([
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-abort_on", "empty_output",
            "-rw_timeout", "5000000", "-probesize", "32", "-analyzeduration", "0",
            "-use_wallclock_as_timestamps", "1", "-f", "mjpeg", "-i", f"http://127.0.0.1:{port}",
            "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-c:v", "libx264", "-preset", "ultrafast",
            "-pix_fmt", "yuv420p", "-threads", "2", str(video),
        ], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log)
        return process, log, video
    except Exception:
        log.close()
        video.unlink(missing_ok=True)
        raise


def stop_mjpeg_recording(recording):
    process, log, video = recording
    saved = False
    try:
        try:
            process.communicate(b"q\n", timeout=10)
        except subprocess.TimeoutExpired:
            raise RuntimeError("MJPEG recording did not stop within 10s")
        if process.returncode != 0 or video.stat().st_size == 0:
            log.seek(0)
            message = log.read(1000).decode(errors="replace").strip()
            raise RuntimeError(message or "MJPEG recording produced no video")
        saved = True
        return video
    finally:
        try:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
        finally:
            log.close()
            if not saved:
                video.unlink(missing_ok=True)


def screen_recording(session, command):
    try:
        return getattr(session, command)()
    except Exception as error:
        message = str(error)
        if ("No screen recordings have been stored on the device so far" not in message
                and not re.search(r"The expected screen record file .+ does not exist after \d+ms", message)):
            raise
        session._argus_recording_error = message[:1000]


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    report = (yield).get_result()
    record = item.config.argus_tests.setdefault(item.nodeid, {
        "caseId": item.get_closest_marker("case").args[0], "nodeId": item.nodeid,
        "startedAt": now(), "outcome": "passed", "durationMs": 0, "scriptHash": item.config.argus_script_hash})
    driver_fixture = getattr(item._request, "_fixture_defs", {}).get("driver")
    cached = getattr(driver_fixture, "cached_result", None)
    record["uiDriverUsed"] = (record.get("uiDriverUsed", False) or getattr(item, "argus_ui_driver_used", False)
                              or bool(cached and cached[0] is not None))
    if hasattr(item, "argus_precondition_hash"):
        record["preconditionHash"] = item.argus_precondition_hash
    if hasattr(item, "argus_actors"):
        record["actors"] = item.argus_actors
    if record["uiDriverUsed"] and hasattr(item, "argus_dir"):
        record["evidenceDir"] = str(item.argus_dir.relative_to(RUN))
    required = mobile_kit.required_checks(item)
    assertions = getattr(item, "argus_assertions", None)
    if required or (assertions and assertions.checks):
        record["requiredChecks"] = required
        record["assertionChecks"] = assertions.checks if assertions else []
        observed_failure = any(check.get("passed") is False for check in record["assertionChecks"])
        if report.when == "call" and (report.passed or observed_failure and report.skipped):
            problems = mobile_kit.mobile_check_gaps(record)
            if problems:
                report.outcome = "failed"
                report.longrepr = "; ".join(problems)
                record.setdefault("error", report.longrepr)
    record["durationMs"] += int(report.duration * 1000)
    if report.skipped and record["outcome"] not in ("failed", "error"):
        blocked = getattr(item, "argus_blocked", None)
        record.update(outcome="blocked" if blocked else "skipped")
        if blocked:
            record["blockedReason"] = blocked
    elif report.failed:
        if record["outcome"] not in ("failed", "error"):
            record["outcome"] = "failed" if report.when == "call" else "error"
        if call.excinfo:
            record.setdefault("error", f"{call.excinfo.typename}: {call.excinfo.value}"[:1000])
    state = getattr(item.config, "argus_mobile_state", None)
    if state is not None:
        if report.when == "call" and state.case_reuse:
            record["stateReuse"] = state.case_reuse
        if report.failed:
            state.end_case("failed", ui_used=record["uiDriverUsed"])
        elif report.when == "call" and report.passed:
            state.end_case("passed", ui_used=record["uiDriverUsed"])
        elif report.when == "call" and report.skipped:
            state.end_case("skipped", ui_used=record["uiDriverUsed"])
    if report.when == "call" and (report.failed or report.skipped):
        session = item.funcargs.get("driver") if hasattr(item, "funcargs") else None
        if session:
            target_cfg = item.funcargs.get("target") or {}
            platform = target_cfg.get("platform") or str(session.capabilities["platformName"]).lower()
            saved = mobile_kit.save_failure_evidence(session, item.argus_dir, platform)
            record["evidence"] = {k: os.path.relpath(v, RUN) if not k.endswith("Error") else v for k, v in saved.items()}
            page_source = None
            if "page-source" in saved:
                try:
                    page_source = Path(saved["page-source"]).read_text(encoding="utf-8")
                except OSError:
                    page_source = None
            fg = mobile_kit.foreground_app(session, platform, expected=target_cfg.get("appId"), page_source=page_source)
            if fg:
                record["foregroundApp"] = fg
    if report.when == "teardown" and getattr(item, "argus_video", None):
        record.setdefault("evidence", {})["video"] = item.argus_video
    if report.when == "teardown" and getattr(item, "argus_recording_error", None):
        record.setdefault("evidence", {})["videoError"] = item.argus_recording_error
    typography = getattr(item, "argus_typography", None)
    if report.when == "call" and typography:
        files = [os.path.relpath(entry["evidenceFile"], RUN) for entry in typography if entry.get("evidenceFile")]
        shots = [os.path.relpath(entry["screenshot"], RUN) for entry in typography if entry.get("screenshot")]
        if files:
            record.setdefault("evidence", {})["typography"] = files[0] if len(files) == 1 else files
        if shots:
            record.setdefault("evidence", {})["typographyScreenshot"] = shots[0] if len(shots) == 1 else shots
        record["typography"] = [
            {
                "field": m["field"],
                "expectedDp": m["expectedDp"],
                "lineHeightDp": m["lineHeightDp"],
                "inkHeightDp": m["inkHeightDp"],
                "estimatedFontDp": m["estimatedFontDp"],
                "passed": m["passed"],
            }
            for entry in typography
            for m in entry.get("measurements") or []
        ]


def pytest_sessionfinish(session):
    tests = list(session.config.argus_tests.values())
    if not tests:
        return
    raw_path = run_path("appiumResults")
    raw = json.loads(raw_path.read_text()) if raw_path.is_file() else {"schemaVersion": 1, "runner": "pytest-appium", "runs": []}
    run = {"startedAt": session.config.argus_started, "finishedAt": now(), "tests": tests}
    if session.config.getoption("device"):
        run["device"] = session.config.getoption("device")
    raw["runs"].append(run)
    write_json(raw_path, raw)


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    if config.getoption("discover_out") or not getattr(config, "argus_tests", None):
        return
    settings = json.loads((HARNESS / "harness.json").read_text()) if (HARNESS / "harness.json").is_file() else {}
    argus_dir = settings.get("argusScripts", "<argus>/scripts")
    mobile_dir = settings.get("mobileScripts") or (
        str(Path(argus_dir).parents[1] / "mobile-e2e-test/scripts") if argus_dir != "<argus>/scripts"
        else "<mobile-e2e-test>/scripts"
    )
    terminalreporter.section("Argus 执行后必做交付（全部门禁通过才算完成）")
    terminalreporter.write_line(f"1. 汇总执行事实：python3 {mobile_dir}/results.py {RUN}")
    terminalreporter.write_line(f"2. 执行门禁：python3 {argus_dir}/phase_gate.py {RUN} --phase execution")
    terminalreporter.write_line(f"3. 交付 Bug 列表与测试汇总表（bug-reporter），再运行 --phase delivery")
    terminalreporter.write_line(f"4. 停止服务并释放临时文件：python3 {mobile_dir}/cleanup.py {RUN}")
    terminalreporter.write_line(f"5. 更新执行结果表并写 report.md，再运行 --phase report")


def write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    with os.fdopen(fd, "w") as output:
        json.dump(payload, output, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
