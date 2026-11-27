"""Argus mobile harness: session, accounts, capability gate, per-case evidence and raw results.

Copied into <run>/harness by scaffold.py. Business steps live in tests/; this file stays business-neutral.
Options: --mobile-private <file> --device <deviceId> [--binding <claim binding json>] [--permissions auto|manual]
"""
import base64
from datetime import datetime, timezone
import importlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile

import pytest

HARNESS = Path(__file__).resolve().parent
RUN = HARNESS.parent
RAW = RUN / "evidence/appium-results.json"
CURRENT_CASE = RUN / "evidence/network/current-case"
sys.path.insert(0, str(HARNESS))
import mobile_kit  # noqa: E402


def now():
    return datetime.now(timezone.utc).isoformat()


def argus_scripts():
    settings = json.loads((HARNESS / "harness.json").read_text())
    sys.path.insert(0, settings["argusScripts"])


def pytest_addoption(parser):
    group = parser.getgroup("argus")
    group.addoption("--mobile-private", help="projectDir/mobile-private.json")
    group.addoption("--device", help="deviceId of the leased target")
    group.addoption("--binding", help="binding JSON returned by scheduler claim")
    group.addoption("--permissions", choices=("auto", "manual"), default="auto",
                    help="auto grants permissions through caps; manual leaves dialogs to the case")
    group.addoption("--discover-out", help="write [{caseId, automationRef}] and stop after collection")


def pytest_configure(config):
    config.argus_tests = {}
    config.argus_started = now()


def pytest_collection_modifyitems(session, config, items):
    rows, problems = [], []
    for item in items:
        marks = list(item.iter_markers("case"))
        if len(marks) != 1 or len(marks[0].args) != 1:
            problems.append(f"{item.nodeid}: needs exactly one @pytest.mark.case(caseId)")
            continue
        rows.append({"caseId": marks[0].args[0], "automationRef": "harness/" + item.nodeid})
    if config.getoption("discover_out"):
        Path(config.getoption("discover_out")).write_text(json.dumps({"tests": rows, "problems": problems}))
        items[:] = []
    elif problems:
        raise pytest.UsageError("; ".join(problems))


def available_capabilities():
    path = RUN / "capabilities.json"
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
        record = {"sessionId": session.session_id, "capabilities": session.capabilities, "startedAt": now()}
        write_json(RUN / f"evidence/sessions/{session.session_id}.json", record)
        yield session



@pytest.fixture(scope="session")
def accounts(pytestconfig, private):
    """Accounts reserved by the claim binding, keyed by (role, tenant); credentials stay in memory."""
    from execution import resolve_accounts
    binding = json.loads(Path(pytestconfig.getoption("binding")).read_text())
    resolved = resolve_accounts(private, binding)
    keyed = {}
    for ref, account in zip(binding.get("accountRefs", []), resolved):
        tenant = ref[2] if ref[0] == "accountPools" else account.get("tenant", "")
        keyed[(ref[1], tenant)] = account
    return keyed


@pytest.fixture
def login_as(driver, accounts):
    """login_as(role, tenant="") runs the app-specific tests/app_login.py login(driver, account)."""
    def login(role, tenant=""):
        importlib.import_module("app_login").login(driver, accounts[(role, tenant)])
    return login


@pytest.fixture(autouse=True)
def case_evidence(request):
    """Mark the current case for the network proxy and record video when the case drives the app."""
    case = request.node.get_closest_marker("case").args[0]
    CURRENT_CASE.parent.mkdir(parents=True, exist_ok=True)
    CURRENT_CASE.write_text(case)
    request.node.argus_dir = RUN / "evidence/cases" / case / request.config.argus_started.replace(":", "")
    session, recording = None, False
    try:
        session = request.getfixturevalue("driver") if "driver" in request.fixturenames else None
        if session is not None and not getattr(session, "_argus_recording_error", None):
            screen_recording(session, "start_recording_screen")
            recording = not getattr(session, "_argus_recording_error", None)
        yield
    finally:
        try:
            if recording:
                content = screen_recording(session, "stop_recording_screen")
                if content is not None:
                    request.node.argus_dir.mkdir(parents=True, exist_ok=True)
                    video = request.node.argus_dir / "video.mp4"
                    video.write_bytes(base64.b64decode(content))
                    request.node.argus_video = str(video.relative_to(RUN))
        finally:
            request.node.argus_recording_error = getattr(session, "_argus_recording_error", None)
            CURRENT_CASE.write_text("")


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
        "startedAt": now(), "outcome": "passed", "durationMs": 0})
    record["durationMs"] += int(report.duration * 1000)
    if report.skipped:
        blocked = getattr(item, "argus_blocked", None)
        record.update(outcome="blocked" if blocked else "skipped")
        if blocked:
            record["blockedReason"] = blocked
    elif report.failed:
        record["outcome"] = "failed" if report.when == "call" else "error"
        if call.excinfo:
            record.setdefault("error", f"{call.excinfo.typename}: {call.excinfo.value}"[:1000])
        session = item.funcargs.get("driver") if hasattr(item, "funcargs") else None
        if session and report.when == "call":
            platform = item.funcargs["target"]["platform"]
            saved = mobile_kit.save_failure_evidence(session, item.argus_dir, platform)
            record["evidence"] = {k: os.path.relpath(v, RUN) if not k.endswith("Error") else v for k, v in saved.items()}
    if report.when == "teardown" and getattr(item, "argus_video", None):
        record.setdefault("evidence", {})["video"] = item.argus_video
    if report.when == "teardown" and getattr(item, "argus_recording_error", None):
        record.setdefault("evidence", {})["videoError"] = item.argus_recording_error


def pytest_sessionfinish(session):
    tests = list(session.config.argus_tests.values())
    if not tests:
        return
    raw = json.loads(RAW.read_text()) if RAW.is_file() else {"schemaVersion": 1, "runner": "pytest-appium", "runs": []}
    run = {"startedAt": session.config.argus_started, "finishedAt": now(), "tests": tests}
    if session.config.getoption("device"):
        run["device"] = session.config.getoption("device")
    raw["runs"].append(run)
    write_json(RAW, raw)


def write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    with os.fdopen(fd, "w") as output:
        json.dump(payload, output, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
