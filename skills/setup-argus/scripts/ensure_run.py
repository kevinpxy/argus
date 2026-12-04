"""Create or reuse a run with default settings; only private test-target files may need user input."""
import hashlib
import json
import os
import shlex
import sys
from datetime import datetime, timezone
from pathlib import Path

from config_schema import CASE_FORMATS, ConfigError, load_json, write_json
from discovery import host_agent_slots
from layout import stray_entries
from workspace import auto_prune, configure, configure_session, workspace_paths


STAGES = ("cases", "explore", "scripts", "execute", "publish")
TARGET_STAGES = {"explore", "execute"}
CONFIG_UI_SCRIPT = Path(__file__).resolve().parent / "config_ui.py"


def create_private(path, data):
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w") as stream:
        stream.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return True


def blank_fields(data, fields, prefix=""):
    return [prefix + f for f in fields if data.get(f) in ("", None)]


def web_fields(data):
    accounts = data.get("accounts")
    if not isinstance(accounts, dict):
        return [*blank_fields(data, ["baseUrl"]), "accounts"]
    return [*blank_fields(data, ["baseUrl"]),
            *[f for role, account in accounts.items()
              for f in blank_fields(account if isinstance(account, dict) else {}, ["username", "password"], f"accounts.{role}.")]]


MOBILE_TEMPLATE = {"schemaVersion": 1, "appium": {"serverUrl": "http://127.0.0.1:4723"},
                   "targets": [{"platform": "", "deviceId": "", "appId": ""}],
                   "service": {"baseUrl": ""}, "accounts": {"default": {"username": "", "password": ""}}}


def mobile_fields(data):
    targets = data.get("targets") if isinstance(data.get("targets"), list) else []
    return [*blank_fields(data.get("service") or {}, ["baseUrl"], "service."),
            *(["targets"] if not targets else []),
            *[f for i, t in enumerate(targets)
              for f in blank_fields(t if isinstance(t, dict) else {}, ["platform", "deviceId", "appId"],
                                    f"targets[{i}].")],
            *[f for role, account in (data.get("accounts") or {}).items()
              for f in blank_fields(account if isinstance(account, dict) else {}, ["username", "password"],
                                    f"accounts.{role}.")]]


def mysql_fields(data):
    return blank_fields(data, ["host", "database", "username", "password"])


def private_file(project_dir, name, blocking, template=None, check=None, create_templates=True):
    path = project_dir / name
    entry = {"file": name, "path": str(path), "blocking": blocking}
    created = create_templates and template is not None and create_private(path, template)
    if not path.is_file():
        missing = check(template) if (check and template is not None) else []
        return {**entry, "status": "MISSING" if blocking else "NOT_CONFIGURED",
                **({"missingFields": missing} if missing else {})}
    try:
        data = json.loads(path.read_text())
        missing = check(data) if check else []
    except (ValueError, AttributeError):
        return {**entry, "status": "UNREADABLE"}
    if path.stat().st_mode & 0o077:
        entry["issues"] = ["permissions-not-0600"]
    return {**entry, "status": "TEMPLATE_CREATED" if created else "INCOMPLETE" if missing else "FILLED",
            "missingFields": missing}


def private_files(project_dir, stage, platform, create_templates=True):
    """按阶段与平台报告或创建必需私有文件；MySQL 只报告状态，不创建、不连接。"""
    files = []
    if stage in TARGET_STAGES and platform in {"web", "both"}:
        files.append(private_file(project_dir, "web-private.json", True,
                                  {"baseUrl": "", "accounts": {"default": {"username": "", "password": ""}}},
                                  web_fields, create_templates=create_templates))
    if stage in TARGET_STAGES and platform in {"mobile", "both"}:
        files.append(private_file(project_dir, "mobile-private.json", True, MOBILE_TEMPLATE,
                                  mobile_fields, create_templates=create_templates))
    if stage == "execute":
        files.append(private_file(project_dir, "mysql-private.json", False,
                                  check=mysql_fields,
                                  create_templates=False))
    return files


def build_config_ui(project, host, stage, platform, project_id, runtime_dir, state_dir, reasons):
    """构造可执行的本地配置页与终端向导命令，默认优先 web-form。"""
    base_args = [
        "--host", str(host),
        "--project", str(Path(project).resolve()),
        "--stage", str(stage),
    ]
    if platform:
        base_args.extend(["--platform", str(platform)])
    if project_id:
        base_args.extend(["--project-id", str(project_id)])
    if runtime_dir:
        base_args.extend(["--runtime-dir", str(Path(runtime_dir).resolve())])
    if state_dir:
        base_args.extend(["--state-dir", str(Path(state_dir).resolve())])

    def fmt(mode):
        cmd = [sys.executable, str(CONFIG_UI_SCRIPT), mode, *base_args]
        return " ".join(shlex.quote(part) for part in cmd)

    return {
        "preferredMode": "web-form",
        "needed": bool(reasons),
        "reasons": list(reasons),
        "webFormCommand": fmt("web-form"),
        "wizardCommand": fmt("wizard"),
    }


def effective(config):
    execution = config["execution"]
    return {"requireHumanCaseReview": execution.get("requireHumanCaseReview", True),
            "caseFormat": config.get("caseFormat", "xlsx")}


PLATFORMS = {"web": ["web"], "api": ["web"], "mobile": ["mobile"], "both": ["web", "mobile"]}
DEVICES = ("android", "ios")
RUN_MODES = ("full", "regression")


def write_manifest(run_dir, run_id, project_id, run_config_hash, platform, device=None, mode=None):
    """run 身份由脚本落盘；已有 manifest 原样保留，仅在显式传入 device/mode 时补齐 workflow 标识。"""
    path = run_dir / "manifest.json"
    workflow_patch = {k: v for k, v in (("device", device), ("mode", mode)) if v}
    if not path.exists():
        manifest = {"schemaVersion": 1, "runId": run_id, "projectId": project_id,
                    "runConfigHash": run_config_hash, "state": "initialized",
                    "createdAt": datetime.now(timezone.utc).isoformat()}
        if platform:
            manifest["platforms"] = PLATFORMS[platform]
        if workflow_patch:
            manifest["scope"] = {"workflow": workflow_patch}
        write_json(path, manifest)
        path.chmod(0o600)
    elif workflow_patch:
        manifest = json.loads(path.read_text())
        workflow = manifest.setdefault("scope", {}).setdefault("workflow", {})
        updated = {**workflow, **workflow_patch}
        if updated != workflow:
            manifest["scope"]["workflow"] = updated
            write_json(path, manifest)
    return path


def suite_history(run_dir):
    """同方案下其他已有用例的 run，新到旧；用于换端或回归时设置 manifest.source.reusedFrom。"""
    runs = []
    if run_dir.parent.parent.parent.name != "suites":
        return runs
    for other in run_dir.parent.iterdir():
        if other == run_dir or other.is_symlink() or not (other / "cases" / "cases.json").is_file():
            continue
        try:
            manifest = json.loads((other / "manifest.json").read_text())
        except (OSError, ValueError):
            manifest = {}
        workflow = (manifest.get("scope") or {}).get("workflow") or {}
        runs.append({"runId": other.name, "createdAt": manifest.get("createdAt"), "state": manifest.get("state"),
                     "platforms": manifest.get("platforms"), "device": workflow.get("device")})
    return sorted(runs, key=lambda r: r["createdAt"] or "", reverse=True)


def ensure_run(project, host, stage, platform, session, records, runtime_dir=None, state_dir=None,
               project_id=None, session_id=None, new_task=False, run_id=None, config_only=False, case_format=None,
               suite=None, device=None, mode=None):
    """新 run 的唯一入口：偏好不提问，未保存的项按默认值生效；私有文件缺项只报告，由本机配置页补齐。
    config_only 用于单独 setup：只报告生效配置与私有文件，不创建 run。"""
    if stage in TARGET_STAGES and platform is None:
        raise ConfigError("platform is required for this stage")
    if run_id is not None and new_task:
        raise ConfigError("--run-id cannot be combined with --new-task")
    if device is not None:
        if device not in DEVICES:
            raise ConfigError("device must be one of android, ios")
        if platform in {"web", "api"}:
            raise ConfigError("--device is only valid for mobile platform")
    if mode is not None and mode not in RUN_MODES:
        raise ConfigError("mode must be one of full, regression")
    if case_format is not None:
        if case_format not in CASE_FORMATS:
            raise ConfigError("caseFormat must be one of xlsx, xmind, csv")
        if config_only:
            raise ConfigError("--case-format cannot be combined with --config-only")
    paths = workspace_paths(project, host, runtime_dir, state_dir, project_id, allocate=True)
    if paths["configPath"] is None:
        raise ConfigError("select a runtime before initializing")
    project_id = paths["projectId"]
    base = {"schemaVersion": 1, "stage": stage, "platform": platform, "projectId": project_id,
            "projectDir": str(paths["projectDir"]), "configPath": str(paths["configPath"])}
    final_private = private_files(paths["projectDir"], stage, platform, create_templates=True)
    private_reasons = ["incomplete_private_files"] if any(f["blocking"] and f["status"] != "FILLED" for f in final_private) else []
    ui_info = build_config_ui(project, host, stage, platform, project_id, runtime_dir, state_dir, private_reasons)
    if config_only:
        config = configure(project, host, runtime_dir, state_dir=state_dir, project_id=project_id)[0]
        return {**base, "status": "CONFIGURED", "effective": effective(config),
                "privateFiles": final_private, "configUi": ui_info}
    config, sources, _, snapshot, run_id, reused = configure_session(
        project, host, runtime_dir, session, state_dir, project_id, session_id, new_task, run_id, case_format, suite)
    run_config_hash = hashlib.sha256(snapshot.read_bytes()).hexdigest()
    manifest = write_manifest(snapshot.parent, run_id, project_id, run_config_hash, platform,
                              device=device, mode=mode)
    frozen = load_json(snapshot)
    (snapshot.parent / "cases").mkdir(exist_ok=True, mode=0o700)
    report = {**base, "status": "READY", "runId": run_id, "runConfigPath": str(snapshot),
              "runConfigHash": run_config_hash, "manifestPath": str(manifest),
              "workspacePath": str(snapshot.parent), "sessionRunReused": reused,
              "suite": frozen["sources"].get("suite"), "viewRoot": frozen["sources"].get("viewRoot"),
              "suiteRuns": suite_history(snapshot.parent),
              "agentSlots": host_agent_slots(host, records),
              "effective": effective(frozen["config"]),
              "privateFiles": final_private,
              "configUi": ui_info}
    if not reused and (pruned := auto_prune(sources["stateRoot"])):
        report["autoPruned"] = pruned
    if stray := stray_entries(paths["projectDir"]):
        report["strayEntries"] = stray
    return report
