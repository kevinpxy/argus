"""Create or reuse a run, asking only for the settings the current stage still needs."""
import hashlib
import json
import os
import shlex
import sys
from datetime import datetime, timezone
from pathlib import Path

from bug_questions import DEFINITIONS as BUG_QUESTIONS, format_choice, format_settled, next_questions as next_bug_questions
from config_schema import CASE_FORMATS, ConfigError, ROLE_PURPOSES, agent_settings, load_json, merge, write_json
from discovery import detect_bug_channels, host_agent_slots
from layout import git_work_tree, stray_entries
from publication_config import publication_configured, resolve_publication
from workspace import auto_prune, configure, configure_session, workspace_paths


STAGES = ("cases", "explore", "scripts", "execute", "publish")
TARGET_STAGES = {"explore", "execute"}
BUG_STAGES = {"execute", "publish"}
CONFIG_UI_SCRIPT = Path(__file__).resolve().parent / "config_ui.py"


def execution_choice(key):
    return lambda runtime, project: key in runtime.get("execution", {}) or key in project.get("execution", {})


def boolean_options(key, yes, no, recommended):
    options = [{"value": "yes", "label": yes[0], "description": yes[1], "patch": {"execution": {key: True}}},
               {"value": "no", "label": no[0], "description": no[1], "patch": {"execution": {key: False}}}]
    return options if recommended == "yes" else options[::-1]


INHERIT_ROLES = {r: {"mode": "delegate", "model": "inherit-parent"} for r in ROLE_PURPOSES}
INHERIT_ROLES["vision"] = {**INHERIT_ROLES["vision"], "requires": ["image-input"]}


# 每项设置：适用阶段、是否已显式保存、问题文本与选项补丁；applies 可按项目路径决定是否需要问。新增按需设置只改这张表。
SETTINGS = (
    {"id": "project_view", "stages": set(STAGES), "scope": "project",
     "applies": lambda project: git_work_tree(project) is not None,
     "answered": lambda runtime, project: "viewInProject" in project,
     "recommended": "yes", "summary": "产物同步到 .argus/",
     "header": "产物位置", "question": "用例表、测试报告和失败截图是否同步到项目目录 .argus/ 下查看？",
     "options": [
         {"value": "yes", "label": "是（推荐）",
          "description": ".argus/ 自带 .gitignore，不进入远程仓库；日志、录屏等排查文件仍留在本机 Argus 目录。",
          "patch": {"viewInProject": True}},
         {"value": "no", "label": "否", "description": "全部产物只保存在本机 Argus 目录。",
          "patch": {"viewInProject": False}}]},
    {"id": "model_mapping", "stages": {"cases", "explore", "scripts", "execute"}, "scope": "runtime",
     "answered": lambda runtime, project: "roles" in runtime,
     "recommended": "inherit", "summary": "模型继承当前会话",
     "header": "模型映射", "question": "Argus 各测试角色使用哪套模型？",
     "options": [
         {"value": "inherit", "label": "全部继承当前会话（推荐）",
          "description": "、".join(ROLE_PURPOSES.values()) + "都用当前会话的模型和推理强度，随会话切换。",
          "patch": {"defaultEffort": "session", "roles": INHERIT_ROLES}},
         {"value": "custom", "label": "逐角色自定义", "description": "按角色分别选择模型和推理强度。",
          "guide": "references/models.md"}]},
    {"id": "case_format", "stages": {"cases"}, "scope": "project",
     "answered": lambda runtime, project: "caseFormat" in project,
     "recommended": "xlsx", "summary": "用例 Excel",
     "header": "用例格式", "question": "用例评审文件用哪种格式？",
     "options": [
         {"value": "xlsx", "label": "Excel（推荐）", "description": "表格评审，测试结果列带下拉选项。",
          "patch": {"caseFormat": "xlsx"}},
         {"value": "xmind", "label": "XMind", "description": "思维导图，按场景和用例展开。",
          "patch": {"caseFormat": "xmind"}},
         {"value": "csv", "label": "CSV", "description": "便于导入用例管理平台。",
          "patch": {"caseFormat": "csv"}}]},
    {"id": "human_case_review", "stages": {"explore", "scripts", "execute"}, "scope": "project",
     "answered": execution_choice("requireHumanCaseReview"),
     "recommended": "yes", "summary": "开启人工评审",
     "header": "用例评审", "question": "生成的用例是否需要人工评审后才能开始验证？",
     "options": boolean_options("requireHumanCaseReview", ("是（推荐）", "评审通过后才探索和执行。"),
                                ("否", "跳过人工评审门禁，并记录本次关闭授权。"), "yes")},
    {"id": "parallel_enabled", "stages": {"execute"}, "scope": "project",
     "answered": execution_choice("parallelEnabled"),
     "recommended": "no", "summary": "串行执行",
     "header": "并行执行", "question": "是否启用测试并行执行？",
     "options": boolean_options("parallelEnabled", ("是", "按实际资源动态并行，需在私有文件准备专用账号池。"),
                                ("否（推荐）", "固定串行执行。"), "no")},
)

SETTING_IDS = {d["id"] for d in SETTINGS} | set(BUG_QUESTIONS)


def choose(definition, raw):
    for option in definition["options"]:
        if raw in (option["value"], option["label"]):
            return option
    raise ConfigError("invalid answer: " + definition["id"])


def asked(definition):
    return {"id": definition["id"], "header": definition["header"], "question": definition["question"],
            "options": [{"label": o["label"], "description": o["description"]} for o in definition["options"]]}


def parse_answers(value):
    if value is None:
        return {}
    data = json.loads(value if value.lstrip().startswith("{") else Path(value).read_text())
    if not isinstance(data, dict):
        raise ConfigError("answers must be a JSON object")
    return data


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


PERFORMANCE_TEMPLATE = {
    "schemaVersion": 1,
    "targetHost": "",
    "nonProductionConfirmed": False,
    "maxVUs": 10,
    "maxDuration": "60s",
    "window": "",
    "slo": {"p95Ms": None, "errorRateMax": None},
}


def performance_fields(data):
    missing = blank_fields(data, ["targetHost", "maxDuration", "window"])
    if data.get("nonProductionConfirmed") is not True:
        missing.append("nonProductionConfirmed")
    if type(data.get("maxVUs")) is not int or data.get("maxVUs") < 1:
        missing.append("maxVUs")
    return missing


SECURITY_TEMPLATE = {
    "schemaVersion": 1,
    "allowedHosts": [],
    "excludePaths": [],
    "scanMode": "passive",
    "activeScanAuthorized": False,
    "validWindow": "",
    "maxRequestsPerSecond": 5,
}


def security_fields(data):
    missing = []
    hosts = data.get("allowedHosts")
    if not isinstance(hosts, list) or not [h for h in hosts if isinstance(h, str) and h.strip()]:
        missing.append("allowedHosts")
    if not data.get("validWindow"):
        missing.append("validWindow")
    if data.get("scanMode") == "active" and data.get("activeScanAuthorized") is not True:
        missing.append("activeScanAuthorized")
    return missing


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


def private_files(project_dir, stage, platform, create_templates=True, skills=()):
    """按阶段与平台报告或创建必需私有文件；MySQL 只报告状态，不创建、不连接。"""
    files = []
    skill_set = set(skills or ())
    if stage in TARGET_STAGES and platform in {"web", "both"}:
        files.append(private_file(project_dir, "web-private.json", True,
                                  {"baseUrl": "", "accounts": {"default": {"username": "", "password": ""}}},
                                  web_fields, create_templates=create_templates))
    if stage in TARGET_STAGES and platform in {"mobile", "both"}:
        files.append(private_file(project_dir, "mobile-private.json", True, MOBILE_TEMPLATE,
                                  mobile_fields, create_templates=create_templates))
    if stage == "execute":
        files.append(private_file(project_dir, "mysql-private.json", False,
                                  check=lambda data: blank_fields(data, ["host", "database", "username", "password"]),
                                  create_templates=False))
    if "performance" in skill_set:
        files.append(private_file(project_dir, "performance-private.json", True, PERFORMANCE_TEMPLATE,
                                  performance_fields, create_templates=create_templates))
    if "security" in skill_set:
        files.append(private_file(project_dir, "security-private.json", True, SECURITY_TEMPLATE,
                                  security_fields, create_templates=create_templates))
    return files


def build_config_ui(project, host, stage, platform, project_id, runtime_dir, state_dir, reasons, skills=()):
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
    if skills:
        base_args.extend(["--skills", ",".join(sorted(set(skills)))])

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


def recommended_patches(project, stage, runtime, project_entry, case_format):
    """计算当前阶段尚未配置项的安全推荐默认值（永不关闭人工评审门禁）。"""
    patches = {"runtime": {}, "project": {}}
    summary = []
    for definition in SETTINGS:
        key = definition["id"]
        if (stage not in definition["stages"]
                or not definition.get("applies", lambda _: True)(project)
                or definition["answered"](runtime, project_entry)
                or (key == "case_format" and case_format is not None)):
            continue
        option = choose(definition, definition["recommended"])
        patches[definition["scope"]] = merge(patches[definition["scope"]], option["patch"])
        summary.append(definition["summary"])
    if stage in BUG_STAGES:
        if "mode" not in project_entry.get("delivery", {}):
            patches["project"] = merge(patches["project"], {
                "delivery": {"mode": "local", "requiresReadback": True, "onFailure": "ask"},
                "bugPublisher": {"provider": "local", "method": "local", "tableAction": "create",
                                 "enabled": True, "localFormat": "xlsx"},
            })
            summary.append("Bug 记本地 Excel")
        else:
            publisher = project_entry.get("bugPublisher", {})
            needs_local = (project_entry["delivery"]["mode"] in {"local", "both"}
                           or publisher.get("tableAction") == "import"
                           or project_entry["delivery"].get("onFailure") == "local")
            if needs_local and not format_settled(publisher):
                patches["project"] = merge(patches["project"], {"bugPublisher": format_choice("xlsx")})
                summary.append("本地 Bug 表用 Excel")
    return patches, summary


def preset_question(summary_parts, has_incomplete_private):
    summary = "、".join(summary_parts) if summary_parts else "全部采用安全推荐默认"
    web_opt = {
        "value": "web_form",
        "label": "打开本地配置页（推荐）" if has_incomplete_private else "打开本地配置页",
        "description": "在浏览器一页填完流程偏好与测试地址/账号，自动 0600 落盘，凭据不进聊天。",
    }
    rec_opt = {
        "value": "recommended",
        "label": "按推荐默认一键配置" if has_incomplete_private else "按推荐默认一键配置（推荐）",
        "description": f"直接应用推荐项：{summary}。",
    }
    custom_opt = {
        "value": "custom",
        "label": "逐项自定义配置",
        "description": "在对话中逐项选择每项偏好。",
    }
    options = [web_opt, rec_opt, custom_opt] if has_incomplete_private else [rec_opt, web_opt, custom_opt]
    return {
        "id": "setup_preset",
        "header": "快速配置",
        "question": "当前阶段有多项待配置，选择配置方式：",
        "options": options,
    }


def resolve_preset_value(raw):
    if raw in ("recommended", "按推荐默认一键配置", "按推荐默认一键配置（推荐）"):
        return "recommended"
    if raw in ("web_form", "打开本地配置页", "打开本地配置页（推荐）"):
        return "web_form"
    if raw in ("custom", "逐项自定义配置"):
        return "custom"
    raise ConfigError("invalid answer: setup_preset")


def effective(config):
    execution = config["execution"]
    return {"requireHumanCaseReview": execution.get("requireHumanCaseReview", True),
            "parallelEnabled": execution.get("parallelEnabled", False),
            "deliveryMode": config["delivery"]["mode"],
            "localFormat": config.get("bugPublisher", {}).get("localFormat"),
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


def ensure_run(project, host, stage, platform, answers, session, records, runtime_dir=None, state_dir=None,
               project_id=None, session_id=None, new_task=False, run_id=None, config_only=False, case_format=None,
               suite=None, available_channels=None, skills=(), device=None, mode=None):
    """新 run 的唯一入口：只问本阶段缺的设置，答案立即保存；全部就绪才创建或复用 run。
    config_only 用于单独 setup：只保存设置并报告私有文件，不创建 run。"""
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
    pending_path = paths["projectDir"] / "setup-answers.json"
    pending = {**load_json(pending_path).get("answers", {}), **answers}
    saved = agent_settings(load_json(paths["configPath"]))
    runtime = {k: v for k, v in saved.items() if k != "projects"}
    project_entry = saved["projects"].get(project_id, {})
    detected_channels = detect_bug_channels(available_channels)
    preview_private = private_files(paths["projectDir"], stage, platform, create_templates=False, skills=skills)
    has_incomplete_private = any(f["blocking"] and f["status"] != "FILLED" for f in preview_private)

    preset = resolve_preset_value(pending["setup_preset"]) if "setup_preset" in pending else None
    patches = {"runtime": {}, "project": {}}
    questions, guides, consumed = [], [], set()

    if preset == "recommended":
        rec_patches, _ = recommended_patches(project, stage, runtime, project_entry, case_format)
        patches["runtime"] = merge(patches["runtime"], rec_patches["runtime"])
        patches["project"] = merge(patches["project"], rec_patches["project"])
        consumed.add("setup_preset")
    elif preset == "web_form":
        ui_info = build_config_ui(project, host, stage, platform, project_id, runtime_dir, state_dir,
                                  ["missing_settings", *(["incomplete_private_files"] if has_incomplete_private else [])],
                                  skills=skills)
        guides.append({"id": "setup_preset", "mode": "web-form", "command": ui_info["webFormCommand"]})
        pending.pop("setup_preset", None)
    else:
        for definition in SETTINGS:
            key = definition["id"]
            if (stage not in definition["stages"]
                    or not definition.get("applies", lambda _: True)(project)
                    or definition["answered"](runtime, project_entry)
                    or (key == "case_format" and case_format is not None)):
                consumed.add(key)
            elif key not in pending:
                questions.append(asked(definition))
            elif "patch" in (option := choose(definition, pending[key])):
                patches[definition["scope"]] = merge(patches[definition["scope"]], option["patch"])
                consumed.add(key)
            else:
                guides.append({"id": key, "guide": option["guide"]})
        if stage in BUG_STAGES and "mode" not in project_entry.get("delivery", {}):
            if format_settled(project_entry.get("bugPublisher", {})):
                pending["local_format"] = project_entry["bugPublisher"]["localFormat"]
            bug = next_bug_questions({"schemaVersion": 1, "suggestedTableName": f"{project_id} Bug 记录",
                                      "availableChannels": detected_channels,
                                      "answers": {k: v for k, v in pending.items() if k in BUG_QUESTIONS}})
            if bug["status"] == "AWAITING_USER":
                questions.extend(bug["questions"])
            else:
                patches["project"] = merge(patches["project"], bug["projectOverrides"])
                consumed |= set(BUG_QUESTIONS)
        if stage in BUG_STAGES and "mode" in project_entry.get("delivery", {}):
            publisher = project_entry.get("bugPublisher", {})
            if (project_entry["delivery"]["mode"] in {"local", "both"}
                    or publisher.get("tableAction") == "import"
                    or project_entry["delivery"].get("onFailure") == "local") and not format_settled(publisher):
                definition = {"id": "local_format", **BUG_QUESTIONS["local_format"]}
                if "local_format" in pending:
                    option = choose(definition, pending["local_format"])
                    patches["project"] = merge(patches["project"], {"bugPublisher": format_choice(option["value"])})
                    consumed.add("local_format")
                else:
                    questions.append(asked(definition))

    if patches["runtime"] or patches["project"]:
        configure(project, host, runtime_dir, {"schemaVersion": 1, **patches["runtime"]}, save=True,
                  state_dir=state_dir, project_overrides={"schemaVersion": 1, **patches["project"]},
                  project_id=project_id)
    if not questions and not guides:
        consumed.add("setup_preset")
    pending = {k: v for k, v in pending.items() if k not in consumed}
    if pending:
        write_json(pending_path, {"schemaVersion": 1, "answers": pending})
        pending_path.chmod(0o600)
    else:
        pending_path.unlink(missing_ok=True)
    base = {"schemaVersion": 1, "stage": stage, "platform": platform, "projectId": project_id,
            "projectDir": str(paths["projectDir"]), "configPath": str(paths["configPath"])}
    if stage in BUG_STAGES:
        base["detectedChannels"] = detected_channels
    if questions or guides:
        has_itemized = any(k in SETTING_IDS for k in {**answers, **pending})
        needs_multi_round = (len(questions) > 3
                             or (stage in BUG_STAGES and "mode" not in project_entry.get("delivery", {}) and len(questions) >= 3)
                             or (has_incomplete_private and len(questions) >= 2))
        if preset is None and not has_itemized and not guides and needs_multi_round:
            _, summary_parts = recommended_patches(project, stage, runtime, project_entry, case_format)
            p_def = preset_question(summary_parts, has_incomplete_private)
            out_questions = [asked(p_def)]
        else:
            out_questions = questions[:3]
        reasons = ["missing_settings"] + (["incomplete_private_files"] if has_incomplete_private else [])
        ui_info = build_config_ui(project, host, stage, platform, project_id, runtime_dir, state_dir, reasons, skills=skills)
        return {**base, "status": "NEEDS_INPUT", "questions": out_questions, "guides": guides,
                "privateFiles": preview_private, "configUi": ui_info}
    final_private = private_files(paths["projectDir"], stage, platform, create_templates=True, skills=skills)
    private_reasons = ["incomplete_private_files"] if any(f["blocking"] and f["status"] != "FILLED" for f in final_private) else []
    ui_info = build_config_ui(project, host, stage, platform, project_id, runtime_dir, state_dir, private_reasons, skills=skills)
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
    manifest_data = json.loads(manifest.read_text())
    if reused and stage in BUG_STAGES:
        publication = dict(manifest_data.get("publication", {}))
        if not publication_configured(frozen) and "delivery" not in publication:
            current = configure(project, host, runtime_dir, state_dir=state_dir, project_id=project_id)[0]
            publication.update({key: current[key] for key in ("delivery", "bugPublisher")})
        else:
            selected_format = merge(project_entry, patches["project"]).get("bugPublisher", {}).get("localFormat")
            publisher = publication.get("bugPublisher", frozen["config"].get("bugPublisher", {}))
            if selected_format and "localFormat" not in publisher:
                publication.setdefault("localFormat", selected_format)
        if publication != manifest_data.get("publication", {}):
            manifest_data["publication"] = publication
            write_json(manifest, manifest_data)
    config = resolve_publication(frozen, manifest_data)
    (snapshot.parent / "cases").mkdir(exist_ok=True, mode=0o700)
    report = {**base, "status": "READY", "runId": run_id, "runConfigPath": str(snapshot),
              "runConfigHash": run_config_hash, "manifestPath": str(manifest),
              "workspacePath": str(snapshot.parent), "sessionRunReused": reused,
              "suite": frozen["sources"].get("suite"), "viewRoot": frozen["sources"].get("viewRoot"),
              "suiteRuns": suite_history(snapshot.parent),
              "agentSlots": host_agent_slots(host, records),
              "effective": effective(config),
              "privateFiles": final_private,
              "configUi": ui_info}
    if not reused and (pruned := auto_prune(sources["stateRoot"])):
        report["autoPruned"] = pruned
    if stray := stray_entries(paths["projectDir"]):
        report["strayEntries"] = stray
    return report
