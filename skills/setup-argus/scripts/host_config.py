#!/usr/bin/env python3
"""Load one Argus configuration per agent and keep run outputs outside repositories."""
import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
import tomllib
import uuid
import fcntl
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bug_questions import DEFINITIONS as BUG_QUESTIONS, next_questions as next_bug_questions
from prune_runs import prune_state_root

PATHS = {
    "cursor": (),
    "codex": (".codex/config.toml",),
    "pi": (".pi/agent/settings.json",),
    "claude": (".claude/settings.json",),
    "grok": (".grok/config.toml",),
    "agy": (".gemini/settings.json",),
}
RUNTIME_DIRS = {
    "cursor": (None, ".cursor"),
    "codex": ("CODEX_HOME", ".codex"),
    "pi": ("PI_CODING_AGENT_DIR", ".pi/agent"),
    "claude": ("CLAUDE_CONFIG_DIR", ".claude"),
    "grok": ("GROK_HOME", ".grok"),
    "agy": (None, ".gemini/config"),
}
RUNTIME_KEYS = {"roles", "decision", "execution", "defaultEffort"}
PROJECT_KEYS = {"prdPath", "baseUrlEnv", "allowedHosts", "coverage", "execution", "bugPublisher", "delivery"}


def workspace_paths(project, host, runtime_dir=None, state_dir=None, project_id=None, allocate=False):
    project = project.resolve()
    root = (state_dir or Path(os.environ.get("ARGUS_HOME") or
            str(Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state"))) / "argus"))).expanduser().resolve()
    if root.is_relative_to(project) or any((parent / ".git").exists() for parent in [root, *root.parents]):
        raise ValueError("personal state must be outside project and Git repositories")
    projects = root / "projects"
    if project_id is not None:
        if not re.fullmatch(r"[\w][\w.-]{0,127}", project_id) or project_id in {".", ".."}:
            raise ValueError("invalid project ID")
        existing = projects / project_id
        if existing.is_symlink() or not existing.is_dir():
            raise ValueError("existing project directory not found")
    else:
        fingerprint = hashlib.sha256(str(project).encode()).hexdigest()[:24]
        legacy = projects / fingerprint
        if legacy.is_dir() and not legacy.is_symlink():
            project_id = fingerprint
        else:
            name = re.sub(r"[^\w.-]+", "-", project.name, flags=re.UNICODE).strip("-._")[:110] or "project"
            def find_project():
                if projects.is_dir():
                    for entry in projects.iterdir():
                        marker = entry / ".project-id"
                        if not entry.is_symlink() and marker.is_file() and marker.read_text().strip() == fingerprint:
                            return entry.name
                if not os.path.lexists(projects / name):
                    return name
                sequence = 1
                while os.path.lexists(projects / f"{name}-{sequence:02d}"):
                    sequence += 1
                return f"{name}-{sequence:02d}"
            if allocate:
                projects.mkdir(parents=True, exist_ok=True, mode=0o700)
                with (projects / ".lock").open("a") as lock:
                    os.chmod(lock.name, 0o600)
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    project_id = find_project()
                    directory = projects / project_id
                    if not directory.exists():
                        directory.mkdir(mode=0o700)
                        marker = directory / ".project-id"
                        marker.write_text(fingerprint + "\n")
                        marker.chmod(0o600)
            else:
                project_id = find_project()
    native_dir = runtime_directory(host, runtime_dir) if host != "unknown" or runtime_dir else None
    config_path = native_dir / "argus-model.json" if native_dir else None
    if config_path:
        resolved = config_path.resolve()
        if resolved.is_relative_to(project) or any((parent / ".git").exists() for parent in [resolved, *resolved.parents]):
            raise ValueError("agent setup configuration must be outside Git repositories")
    return {"stateRoot": root, "projectId": project_id, "projectDir": root / "projects" / project_id,
            "configPath": config_path}


def project_settings(data):
    if set(data) - PROJECT_KEYS - {"schemaVersion"}:
        raise ValueError("personal project settings contain unknown fields")
    if "execution" in data and (not isinstance(data["execution"], dict) or
            type(data["execution"].get("requireHumanCaseReview", True)) is not bool):
        raise ValueError("execution.requireHumanCaseReview must be a boolean")
    for key in ("generationConcurrency", "executionConcurrency", "maxConcurrency", "workers"):
        value = data.get("execution", {}).get(key)
        if key in data.get("execution", {}) and (type(value) is not int or value < 1):
            raise ValueError("execution." + key + " must be a positive integer")
    if type(data.get("execution", {}).get("parallelEnabled", False)) is not bool:
        raise ValueError("execution.parallelEnabled must be a boolean")
    if data.get("execution", {}).get("webAssistant", "none") not in ("none", "ego"):
        raise ValueError("execution.webAssistant must be none or ego")
    delivery = data.get("delivery", {})
    if (not isinstance(delivery, dict) or set(delivery) - {"mode", "requiresReadback", "onFailure"}
            or delivery.get("mode", "online") not in {"online", "local", "both"}
            or delivery.get("requiresReadback", True) is not True
            or delivery.get("onFailure", "ask") not in {"ask", "local", "stop"}):
        raise ValueError("delivery requires readback and a valid fallback policy")
    publisher = data.get("bugPublisher", {})
    if (not isinstance(publisher, dict)
            or publisher.get("method", "auto") not in {"auto", "mcp", "api", "cli", "browser", "webhook", "local"}
            or publisher.get("tableAction", "existing") not in {"create", "existing", "import"}):
        raise ValueError("invalid bug table method or action")
    if publisher.get("method") == "local" and delivery.get("mode", "online") in {"online", "both"}:
        raise ValueError("local-only publisher cannot complete online delivery")
    return data


def update_sheet(path, overrides, validate):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with path.with_suffix(".lock").open("a") as lock:
        os.chmod(lock.name, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)
        result = validate(merge(validate(load_json(path)), overrides))
        if not path.exists() or load_json(path) != result:
            write_json(path, result)
    return result


def agent_settings(data):
    if data.get("schemaVersion") != 1:
        raise ValueError("unsupported Argus config version")
    runtime = runtime_overrides({k: v for k, v in data.items() if k != "projects"})
    projects = data.get("projects", {})
    if not isinstance(projects, dict):
        raise ValueError("invalid project settings map")
    for project_id, settings in projects.items():
        if not re.fullmatch(r"[\w][\w.-]{0,127}", project_id) or project_id in {".", ".."} or not isinstance(settings, dict) or settings.get("schemaVersion") != 1:
            raise ValueError("invalid project entry")
        project_settings(settings)
    return {**runtime, "projects": projects}


def runtime_directory(host, explicit=None):
    if explicit:
        return explicit.expanduser().resolve()
    if host not in RUNTIME_DIRS:
        raise ValueError("runtime identity is required")
    env, relative = RUNTIME_DIRS[host]
    return Path(os.environ[env]).expanduser().resolve() if env and os.environ.get(env) else Path.home() / relative


def load_json(path):
    if not path.is_file():
        return {"schemaVersion": 1}
    data = json.loads(path.read_text())
    if not isinstance(data, dict) or data.get("schemaVersion") != 1:
        raise ValueError("unsupported config")
    return data


def runtime_overrides(data):
    if set(data) - RUNTIME_KEYS - {"schemaVersion"}:
        raise ValueError("runtime sheet contains project or unknown fields")
    if any(not isinstance(data[k], dict) for k in RUNTIME_KEYS - {"defaultEffort"} if k in data):
        raise ValueError("invalid runtime override")
    if type(data.get("execution", {}).get("requireHumanCaseReview", True)) is not bool:
        raise ValueError("execution.requireHumanCaseReview must be a boolean")
    for key in ("generationConcurrency", "executionConcurrency", "maxConcurrency", "workers"):
        value = data.get("execution", {}).get(key)
        if key in data.get("execution", {}) and (type(value) is not int or value < 1):
            raise ValueError("execution." + key + " must be a positive integer")
    if type(data.get("execution", {}).get("parallelEnabled", False)) is not bool:
        raise ValueError("execution.parallelEnabled must be a boolean")
    if data.get("execution", {}).get("webAssistant", "none") not in ("none", "ego"):
        raise ValueError("execution.webAssistant must be none or ego")
    if "defaultEffort" in data:
        effort_value(data["defaultEffort"])
    result = dict(data)
    if "roles" in data:
        result["roles"] = dict(data["roles"])
    for role, binding in data.get("roles", {}).items():
        if role not in {"reasoning", "generation", "exploration", "bug_analysis", "vision"} or not isinstance(binding, dict):
            raise ValueError("invalid role binding")
        binding = dict(binding)
        if binding.get("mode") == "host":
            binding["mode"] = "delegate"
            binding.pop("inherit", None)
        if binding.get("model") in {"inherit-parent", "auto", "host.default"}:
            binding["model"] = "inherit-parent"
            binding.pop("inherit", None)
            binding.pop("provider", None)
        if binding.get("mode") not in {"delegate", "api"} or "inherit" in binding:
            raise ValueError("invalid role binding")
        if binding["mode"] == "delegate" and not binding.get("model"):
            binding["model"] = "inherit-parent"
        result["roles"][role] = binding
        if "effort" in binding:
            effort_value(binding["effort"])
    return result


def effort_value(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", value):
        raise ValueError("invalid reasoning effort")
    return value


def merge(base, override):
    result = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            # A role binding is replaced as a unit so api mode never retains host inheritance.
            result[key] = {**result[key], **value} if key == "roles" else merge(result[key], value)
        else:
            result[key] = value
    return result


def write_json(path, data, immutable=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(temporary)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        if immutable:
            try:
                os.link(temporary, path)
            except FileExistsError:
                if load_json(path) != data:
                    raise FileExistsError("run config belongs to a different execution; use a new runId")
        else:
            temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def configure(project, host, runtime_dir=None, overrides=None, initialize=False, run_id=None, session=None,
              state_dir=None, project_overrides=None, model_catalog=None, project_id=None, config_only=False):
    if config_only and run_id is not None:
        raise ValueError("cannot combine --config-only with --run-id")
    if run_id is not None and not re.fullmatch(r"[\w][\w.-]{0,127}", run_id):
        raise ValueError("invalid runId")
    paths = workspace_paths(project, host, runtime_dir, state_dir, project_id, initialize or run_id is not None)
    runtime_path = paths["configPath"]
    if initialize and runtime_path is None:
        raise ValueError("select a runtime before initializing")
    overrides = runtime_overrides(overrides or {"schemaVersion": 1})
    current = agent_settings(load_json(runtime_path)) if runtime_path else {"schemaVersion": 1, "projects": {}}
    if model_catalog is not None:
        catalog = model_catalog_entries(model_catalog)
        for binding in overrides.get("roles", {}).values():
            model = binding.get("model")
            if model and model != "inherit-parent" and model not in catalog:
                raise ValueError("selected model was not discovered")
            if model and model != "inherit-parent" and binding.get("effort", "session") not in {"session", "model-default"} and binding["effort"] not in catalog[model]["efforts"]:
                raise ValueError("selected effort is unsupported for this model")
        if overrides.get("defaultEffort") not in {None, "session", "model-default"}:
            if not any(overrides["defaultEffort"] in entry["efforts"] for entry in catalog.values()):
                raise ValueError("default effort was not discovered")
            preview = merge(merge(initial_config(), {k: v for k, v in current.items() if k != "projects"}), overrides)
            for binding in preview["roles"].values():
                level = binding.get("effort", preview["defaultEffort"])
                model = binding.get("model", "inherit-parent")
                if model == "inherit-parent":
                    model = (session or {}).get("model", "unknown")
                if level not in {"session", "model-default"} and (model not in catalog or level not in catalog[model]["efforts"]):
                    raise ValueError("default effort is not verified for every assigned model")
    project_overrides = project_settings(project_overrides or {"schemaVersion": 1})
    if initialize:
        current = update_sheet(runtime_path, {**overrides, "projects": {paths["projectId"]: project_overrides}}, agent_settings)
    else:
        current = agent_settings(merge(current, {**overrides, "projects": {paths["projectId"]: project_overrides}}))
    runtime = {k: v for k, v in current.items() if k != "projects"}
    common = current["projects"][paths["projectId"]]
    effective = merge(merge(initial_config(), common), runtime)
    effective.pop("host", None)
    project_settings({"schemaVersion": 1, "delivery": effective["delivery"], "bugPublisher": effective["bugPublisher"]})
    sources = {"configPath": str(runtime_path) if runtime_path else None,
               "projectId": paths["projectId"],
               "projectDir": str(paths["projectDir"]), "stateRoot": str(paths["stateRoot"])}
    snapshot = None
    if not config_only and (initialize or run_id is not None):
        if run_id is None:
            runs = paths["projectDir"] / "runs"
            runs.mkdir(parents=True, exist_ok=True, mode=0o700)
            while True:
                run_id = str(uuid.uuid4())
                try:
                    (runs / run_id).mkdir(mode=0o700)
                    break
                except FileExistsError:
                    continue
        snapshot = paths["projectDir"] / "runs" / run_id / "argus-model.json"
        write_json(snapshot, {"schemaVersion": 1, "runId": run_id, "host": host,
                              "config": effective, "sources": sources, "sessionEffective": session or {}}, immutable=True)
    return effective, sources, runtime_path, snapshot, run_id


def configure_session(project, host, runtime_dir, overrides, initialize, run_id, session,
                      state_dir, project_overrides, model_catalog, project_id, session_id, new_task, config_only=False):
    if config_only or not session_id or not (initialize or run_id is not None):
        return (*configure(project, host, runtime_dir, overrides, initialize, run_id, session,
                           state_dir, project_overrides, model_catalog, project_id, config_only=config_only), False)
    paths = workspace_paths(project, host, runtime_dir, state_dir, project_id, True)
    sessions = paths["projectDir"] / ".sessions"
    sessions.mkdir(mode=0o700, exist_ok=True)
    key = hashlib.sha256((host + "\0" + session_id).encode()).hexdigest()
    marker = sessions / (key + ".json")
    with (sessions / (key + ".lock")).open("a") as lock:
        os.chmod(lock.name, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)
        previous = load_json(marker) if marker.exists() else None
        if previous and not new_task:
            bound_id = previous["runId"]
            snapshot = paths["projectDir"] / "runs" / bound_id / "argus-model.json"
            if snapshot.is_file():
                if overrides or project_overrides:
                    raise ValueError("existing session run: use the config change route")
                data = load_json(snapshot)
                return data["config"], data["sources"], paths["configPath"], snapshot, bound_id, True
            if snapshot.parent.exists():
                raise ValueError("existing session run snapshot is missing")
            run_id = bound_id
        else:
            run_id = run_id or str(uuid.uuid4())
            if not re.fullmatch(r"[\w][\w.-]{0,127}", run_id) or run_id in {".", ".."}:
                raise ValueError("invalid runId")
            write_json(marker, {"schemaVersion": 1, "runId": run_id})
        try:
            return (*configure(project, host, runtime_dir, overrides, initialize, run_id, session,
                               state_dir, project_overrides, model_catalog, paths["projectId"]), False)
        except Exception:
            if previous:
                write_json(marker, previous)
            else:
                marker.unlink(missing_ok=True)
            raise


def public(value):
    # Model identifiers only; endpoints may contain credentials, queries or tenant secrets.
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_./:@+-]{1,160}", value) and "://" not in value else "unknown"


def codex_session(runtime_dir):
    thread = os.environ.get("CODEX_THREAD_ID") or os.environ.get("CODEX_SESSION_ID", "")
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", thread):
        return {}
    sessions = runtime_dir / "sessions"
    matches = list(sessions.glob(f"*/*/*/rollout-*-{thread}.jsonl"))
    if len(matches) != 1:
        return {}
    result, verified = {}, False
    try:
        with matches[0].open() as stream:
            for line in stream:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                payload = event.get("payload", {})
                if event.get("type") == "session_meta":
                    verified = payload.get("id") == thread
                elif event.get("type") == "turn_context":
                    result = {"model": public(payload.get("model")),
                              "effort": public(payload.get("effort"))}
    except (OSError, UnicodeError, AttributeError):
        return {}
    return result if verified else {}


# Codex 宿主每会话子 Agent 线程硬上限；未显式配置时按实测 3 个槽位规划，避免细分片在宿主里排队。
CODEX_OBSERVED_SLOTS = 3


def codex_agent_slots(obj):
    for layer in (obj.get("agents"), obj.get("features", {}).get("multi_agent_v2")):
        value = layer.get("max_concurrent_threads_per_session") if isinstance(layer, dict) else None
        if type(value) is int and value > 0:
            return value, "config"
    return CODEX_OBSERVED_SLOTS, "observed-default"


def host_agent_slots(host, records):
    """宿主子 Agent 硬上限：调度用 min(配置并发, value)；null 表示未知硬上限，按默认并发 10。"""
    for record in reversed(records):
        if record.get("agentSlots"):
            return {"value": record["agentSlots"], "source": record["agentSlotsSource"]}
    if host == "codex":
        return {"value": CODEX_OBSERVED_SLOTS, "source": "observed-default"}
    return {"value": None, "source": "no-known-host-limit"}


def inspect_config(host, paths, profile=None):
    records = []
    for path in paths:
        path = Path(path).expanduser()
        if not path.is_file():
            continue
        raw = path.read_bytes()
        before = hashlib.sha256(raw).hexdigest()
        record = {"source": str(path), "sha256": before, "status": "declared", "model": "unknown", "provider": "unknown", "effort": "unknown"}
        try:
            obj = tomllib.loads(raw.decode()) if path.suffix == ".toml" else json.loads(raw)
            if host == "codex":
                active = profile or obj.get("profile")
                layer = obj.get("profiles", {}).get(active, {}) if active else {}
                record["model"] = public(layer.get("model", obj.get("model")))
                record["provider"] = public(layer.get("model_provider", obj.get("model_provider")))
                record["effort"] = public(layer.get("model_reasoning_effort", obj.get("model_reasoning_effort")))
                record["profile"] = public(active)
                record["agentSlots"], record["agentSlotsSource"] = codex_agent_slots(obj)
            elif host == "grok":
                record["model"] = public(obj.get("models", {}).get("default"))
            elif host == "pi":
                record["model"] = public(obj.get("defaultModel"))
                record["provider"] = public(obj.get("defaultProvider"))
            elif host == "claude":
                record["model"] = public(obj.get("model"))
            elif host == "agy":
                value = obj.get("model", {})
                record["model"] = public(value.get("name") if isinstance(value, dict) else value)
                record["status"] = "candidate-unverified-for-installed-version"
        except (ValueError, TypeError, AttributeError, UnicodeError):
            record["status"] = "unreadable-format"
        record["unchanged"] = hashlib.sha256(path.read_bytes()).hexdigest() == before
        records.append(record)
    return records


def initial_config():
    config = {"schemaVersion": 1, "host": {"detect": "auto"},
              "defaultEffort": "session",
              "roles": {r: {"mode": "delegate", "model": "inherit-parent"} for r in ["reasoning", "generation", "exploration", "bug_analysis", "vision"]},
              "coverage": {"ruleCoverage": 0.9, "matrixCoverage": 0.9,
                           "score": 0.9, "scenarioThreshold": 0.95, "p0Threshold": 1, "failOnFlaky": True},
              "execution": {"retries": 1, "requireHumanCaseReview": True},
              "delivery": {"mode": "online", "requiresReadback": True},
              "bugPublisher": {"provider": "none", "enabled": False}}
    config["roles"]["vision"]["requires"] = ["image-input"]
    return config


def resolve_declared(records):
    result = {"status": "declared", "model": "unknown", "provider": "unknown", "effort": "unknown", "sources": {}}
    for record in records:
        for field in ["model", "provider", "effort"]:
            if record.get(field, "unknown") != "unknown":
                result[field] = record[field]
                result["sources"][field] = record["source"]
    return result


def publication_status(config):
    if config["delivery"]["mode"] == "local":
        return "LOCAL_NOT_VERIFIED"
    publisher = config["bugPublisher"]
    configured = (publisher.get("enabled") and publisher.get("provider") not in {None, "none", "local"}
                  and (publisher.get("targetEnv") or publisher.get("targetUrl")))
    return "NOT_VERIFIED" if configured else "PENDING_TARGET"


def model_catalog_entries(data):
    if data.get("schemaVersion") != 1 or not isinstance(data.get("models"), list):
        raise ValueError("invalid model catalog")
    entries = {}
    for entry in data["models"]:
        name = entry["id"]
        if public(name) == "unknown" or name in entries:
            raise ValueError("invalid or duplicate model catalog ID")
        efforts = entry.get("efforts", [])
        modes = entry.get("modes", [])
        capabilities = entry.get("capabilities", [])
        if (not isinstance(efforts, list) or any(effort_value(v) in {"session", "model-default"} for v in efforts)
                or not isinstance(modes, list) or set(modes) - {"host", "delegate", "api"}
                or not isinstance(capabilities, list) or any(not isinstance(v, str) for v in capabilities)):
            raise ValueError("invalid model capabilities")
        entries[name] = {"id": name, "provider": public(entry.get("provider")), "efforts": efforts,
                         "modes": modes, "capabilities": capabilities}
    return entries


def model_mapping(config, session, catalog=None, explicit_roles=()):
    entries = model_catalog_entries(catalog) if catalog is not None else {}
    descriptions = {"reasoning": "PRD 理解与复杂推理", "generation": "测试场景与代码生成",
                    "exploration": "代码与配置路径探索", "bug_analysis": "失败复现与根因分析", "vision": "截图与视觉检查"}
    rows = []
    for role, description in descriptions.items():
        binding = config["roles"][role]
        mode = binding["mode"]
        configured = binding.get("model", "inherit-parent")
        model = public(session.get("model")) if configured in {"inherit-parent", "auto", "host.default"} else public(configured)
        requested = binding.get("effort", config["defaultEffort"])
        effort = public(session.get("effort")) if requested == "session" else requested
        issues = []
        entry = entries.get(model)
        if not entry or mode not in entry["modes"]:
            issues.append("execution-mode-unverified")
        if catalog is not None and model != "unknown" and entry is None:
            issues.append("model-not-in-catalog")
        if entry and requested not in {"session", "model-default"} and requested not in entry["efforts"]:
            issues.append("effort-unsupported")
        if requested == "session" and effort == "unknown":
            issues.append("session-effort-unavailable")
        if role == "vision" and not (entry and "image-input" in entry["capabilities"]):
            issues.append("image-input-unverified")
        rows.append({"role": role, "purpose": description, "configuredModel": configured,
                     "resolvedModel": model, "provider": public(binding.get("provider", entry["provider"] if entry else session.get("provider") if configured == "inherit-parent" else None)),
                     "mode": mode, "requestedEffort": requested, "resolvedEffort": effort,
                     "source": "runtime-role-override" if role in explicit_roles else "skill-default",
                     "issues": issues, "executionStatus": "NOT_INVOKED"})
    return rows


def mapping_markdown(report):
    lines = [f"当前宿主：{report['host']}；默认推理强度：{report['defaultEffort']}",
             f"配置文件：{report['configPath']}",
             f"会话最后记录：模型 {report.get('sessionEffective', {}).get('model', 'unknown')}，强度 {report.get('sessionEffective', {}).get('effort', 'unknown')}（来源：{report.get('sessionEffective', {}).get('source', 'unknown')}）",
             "", "| 角色 | 职责 | 配置模型 | 解析后的目标模型 | 推理强度（配置 → 解析） | 执行方式 | 来源 | 待处理 |",
             "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for row in report["modelMapping"]:
        values = [row["role"], row["purpose"], row["configuredModel"], row["resolvedModel"],
                  row["requestedEffort"] + " → " + row["resolvedEffort"], row["mode"], row["source"],
                  ", ".join(row["issues"]) or "配置已解析；未执行验证"]
        lines.append("| " + " | ".join(str(v).replace("|", "\\|").replace("\n", " ") for v in values) + " |")
    lines.extend(["", "可用模型：" + (", ".join(report["detectedModels"]) or "尚未由宿主提供，不能猜测"),
                  "推理强度按各模型已发现能力提供选项；session 无法解析时先明确选择，不假装已切换。"])
    return "\n".join(lines)


STAGES = ("cases", "explore", "scripts", "execute", "publish")
TARGET_STAGES = {"explore", "execute"}
BUG_STAGES = {"execute", "publish"}
ROLE_NAMES = ("reasoning", "generation", "exploration", "bug_analysis", "vision")


def execution_choice(key):
    return lambda runtime, project: key in runtime.get("execution", {}) or key in project.get("execution", {})


def boolean_options(key, yes, no, recommended):
    options = [{"value": "yes", "label": yes[0], "description": yes[1], "patch": {"execution": {key: True}}},
               {"value": "no", "label": no[0], "description": no[1], "patch": {"execution": {key: False}}}]
    return options if recommended == "yes" else options[::-1]


INHERIT_ROLES = {r: {"mode": "delegate", "model": "inherit-parent"} for r in ROLE_NAMES}
INHERIT_ROLES["vision"] = {**INHERIT_ROLES["vision"], "requires": ["image-input"]}

# 每项设置：适用阶段、是否已显式保存、问题文本与选项补丁。新增按需设置只改这张表。
SETTINGS = (
    {"id": "model_mapping", "stages": {"cases", "explore", "scripts", "execute"}, "scope": "runtime",
     "answered": lambda runtime, project: "roles" in runtime,
     "header": "模型映射", "question": "Argus 各测试角色使用哪套模型？",
     "options": [
         {"value": "inherit", "label": "全部继承当前会话（推荐）",
          "description": "五个角色都用当前会话的模型和推理强度，随会话切换。",
          "patch": {"defaultEffort": "session", "roles": INHERIT_ROLES}},
         {"value": "custom", "label": "逐角色自定义", "description": "按角色分别选择模型和推理强度。",
          "guide": "references/models.md"}]},
    {"id": "human_case_review", "stages": {"explore", "scripts", "execute"}, "scope": "project",
     "answered": execution_choice("requireHumanCaseReview"),
     "header": "用例评审", "question": "生成的用例是否需要人工评审后才能开始验证？",
     "options": boolean_options("requireHumanCaseReview", ("是（推荐）", "评审通过后才探索和执行。"),
                                ("否", "跳过人工评审门禁，并记录本次关闭授权。"), "yes")},
    {"id": "parallel_enabled", "stages": {"execute"}, "scope": "project",
     "answered": execution_choice("parallelEnabled"),
     "header": "并行执行", "question": "是否启用测试并行执行？",
     "options": boolean_options("parallelEnabled", ("是", "按实际资源动态并行，需在私有文件准备专用账号池。"),
                                ("否（推荐）", "固定串行执行。"), "no")},
    {"id": "web_assistant", "stages": TARGET_STAGES, "scope": "project",
     "when": lambda context: context["platform"] in {"web", "both"} and context["darwin"],
     "answered": execution_choice("webAssistant"),
     "header": "ego 辅助", "question": "是否使用 ego 辅助探索页面和排查失败？",
     "options": [
         {"value": "none", "label": "仅 Playwright（推荐）", "description": "只用隔离的 Playwright。",
          "patch": {"execution": {"webAssistant": "none"}}},
         {"value": "ego", "label": "Playwright + ego 辅助", "description": "需要本机安装 Ego Lite，断言仍由 Playwright 负责。",
          "patch": {"execution": {"webAssistant": "ego"}}}]},
)


def choose(definition, raw):
    for option in definition["options"]:
        if raw in (option["value"], option["label"]):
            return option
    raise ValueError("invalid answer: " + definition["id"])


def asked(definition):
    return {"id": definition["id"], "header": definition["header"], "question": definition["question"],
            "options": [{"label": o["label"], "description": o["description"]} for o in definition["options"]]}


def parse_answers(value):
    if value is None:
        return {}
    data = json.loads(value if value.lstrip().startswith("{") else Path(value).read_text())
    if not isinstance(data, dict):
        raise ValueError("answers must be a JSON object")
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


def private_file(project_dir, name, blocking, template=None, check=None):
    path = project_dir / name
    entry = {"file": name, "path": str(path), "blocking": blocking}
    created = template is not None and create_private(path, template)
    if not path.is_file():
        return {**entry, "status": "MISSING" if blocking else "NOT_CONFIGURED"}
    try:
        data = json.loads(path.read_text())
        missing = check(data) if check else []
    except (ValueError, AttributeError):
        return {**entry, "status": "UNREADABLE"}
    if path.stat().st_mode & 0o077:
        entry["issues"] = ["permissions-not-0600"]
    return {**entry, "status": "TEMPLATE_CREATED" if created else "INCOMPLETE" if missing else "FILLED",
            "missingFields": missing}


def private_files(project_dir, stage, platform):
    """只创建本阶段必需的 Web 模板；Mobile 与 MySQL 只报告状态，不创建、不连接。"""
    files = []
    if stage in TARGET_STAGES and platform in {"web", "both"}:
        files.append(private_file(project_dir, "web-private.json", True,
                                  {"baseUrl": "", "accounts": {"default": {"username": "", "password": ""}}}, web_fields))
    if stage in TARGET_STAGES and platform in {"mobile", "both"}:
        files.append(private_file(project_dir, "mobile-private.json", True))
    if stage == "execute":
        files.append(private_file(project_dir, "mysql-private.json", False,
                                  check=lambda data: blank_fields(data, ["host", "database", "username", "password"])))
    return files


def auto_prune(state_root):
    if os.environ.get("ARGUS_AUTO_PRUNE", "1") == "0":
        return None
    retention_hours = float(os.environ.get("ARGUS_AUTO_PRUNE_HOURS", "168"))
    if retention_hours <= 0:
        return None
    pruned = prune_state_root(state_dir=state_root, older_than_hours=retention_hours, apply=True)
    if not (pruned["totalPrunedProjects"] or pruned["totalPrunedRuns"] or pruned["totalPrunedSessions"]):
        return None
    return {"projects": pruned["totalPrunedProjects"], "runs": pruned["totalPrunedRuns"],
            "sessions": pruned["totalPrunedSessions"], "bytesFreed": pruned["totalBytesFreed"]}


def ensure_run(project, host, stage, platform, answers, session, records, runtime_dir=None, state_dir=None,
               project_id=None, session_id=None, new_task=False):
    """新 run 的唯一入口：只问本阶段缺的设置，答案立即保存；全部就绪才创建或复用 run。"""
    if stage in TARGET_STAGES and platform is None:
        raise ValueError("platform is required for this stage")
    paths = workspace_paths(project, host, runtime_dir, state_dir, project_id, allocate=True)
    if paths["configPath"] is None:
        raise ValueError("select a runtime before initializing")
    project_id = paths["projectId"]
    pending_path = paths["projectDir"] / "setup-answers.json"
    pending = {**load_json(pending_path).get("answers", {}), **answers}
    saved = agent_settings(load_json(paths["configPath"]))
    runtime = {k: v for k, v in saved.items() if k != "projects"}
    project_entry = saved["projects"].get(project_id, {})
    context = {"platform": platform, "darwin": os.uname().sysname == "Darwin"}
    patches = {"runtime": {}, "project": {}}
    questions, guides, consumed = [], [], set()
    for definition in SETTINGS:
        key = definition["id"]
        if (stage not in definition["stages"] or not definition.get("when", lambda _: True)(context)
                or definition["answered"](runtime, project_entry)):
            consumed.add(key)
        elif key not in pending:
            questions.append(asked(definition))
        elif "patch" in (option := choose(definition, pending[key])):
            patches[definition["scope"]] = merge(patches[definition["scope"]], option["patch"])
            consumed.add(key)
        else:
            guides.append({"id": key, "guide": option["guide"]})
    if stage in BUG_STAGES and "mode" not in project_entry.get("delivery", {}):
        bug = next_bug_questions({"schemaVersion": 1, "suggestedTableName": f"{project_id} Bug 记录",
                                  "answers": {k: v for k, v in pending.items() if k in BUG_QUESTIONS}})
        if bug["status"] == "AWAITING_USER":
            questions.extend(bug["questions"])
        else:
            patches["project"] = merge(patches["project"], bug["projectOverrides"])
            consumed |= set(BUG_QUESTIONS)
    if patches["runtime"] or patches["project"]:
        configure(project, host, runtime_dir, {"schemaVersion": 1, **patches["runtime"]}, initialize=True,
                  state_dir=state_dir, project_overrides={"schemaVersion": 1, **patches["project"]},
                  project_id=project_id, config_only=True)
    pending = {k: v for k, v in pending.items() if k not in consumed}
    if pending:
        write_json(pending_path, {"schemaVersion": 1, "answers": pending})
        pending_path.chmod(0o600)
    else:
        pending_path.unlink(missing_ok=True)
    base = {"schemaVersion": 1, "stage": stage, "platform": platform, "projectId": project_id,
            "projectDir": str(paths["projectDir"]), "configPath": str(paths["configPath"])}
    if questions or guides:
        return {**base, "status": "NEEDS_INPUT", "questions": questions[:3], "guides": guides}
    config, sources, _, snapshot, run_id, reused = configure_session(
        project, host, runtime_dir, None, False, str(uuid.uuid4()), session, state_dir, None, None,
        project_id, session_id, new_task)
    execution = config["execution"]
    report = {**base, "status": "READY", "runId": run_id, "runConfigPath": str(snapshot),
              "runConfigHash": hashlib.sha256(snapshot.read_bytes()).hexdigest(),
              "workspacePath": str(snapshot.parent), "sessionRunReused": reused,
              "agentSlots": host_agent_slots(host, records),
              "effective": {"requireHumanCaseReview": execution.get("requireHumanCaseReview", True),
                            "parallelEnabled": execution.get("parallelEnabled", False),
                            "webAssistant": execution.get("webAssistant", "none"),
                            "deliveryMode": config["delivery"]["mode"]},
              "privateFiles": private_files(paths["projectDir"], stage, platform)}
    if not reused and (pruned := auto_prune(sources["stateRoot"])):
        report["autoPruned"] = pruned
    return report


def load_override(value):
    if value is None:
        return None
    if value.lstrip().startswith("{"):
        data = json.loads(value)
        if not isinstance(data, dict) or data.get("schemaVersion") != 1:
            raise ValueError("unsupported config")
        return data
    path = Path(value)
    if not path.is_file():
        raise FileNotFoundError("override file missing")
    return load_json(path)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", nargs="?", choices=["ensure-run"], help="Create or reuse a run, asking only for this stage's missing settings")
    p.add_argument("--stage", choices=STAGES, help="ensure-run: the workflow stage about to start")
    p.add_argument("--platform", choices=["web", "mobile", "api", "both"], help="ensure-run: target platform for explore/execute")
    p.add_argument("--answers", help="ensure-run: JSON object of question id to chosen label or value")
    p.add_argument("--host", choices=[*PATHS, "unknown"], default="unknown", help="Use session metadata, not model-name guesses")
    p.add_argument("--config", type=Path, action="append", help="Explicit config source(s), in documented low-to-high precedence")
    p.add_argument("--profile")
    p.add_argument("--session-model", default="unknown")
    p.add_argument("--session-provider", default="unknown")
    p.add_argument("--session-effort", default="unknown", help="Observed current-turn effort; do not substitute a config default")
    p.add_argument("--model-catalog", type=Path, help="Nonsecret model IDs, per-model efforts/modes/capabilities discovered from this host")
    p.add_argument("--format", choices=["json", "markdown"], default="json")
    p.add_argument("--project", type=Path, default=Path.cwd())
    p.add_argument("--project-id", help="Reuse an existing private project ID when the source path is unavailable")
    p.add_argument("--runtime-dir", type=Path, help="Native agent home; setup settings go in argus-model.json")
    p.add_argument("--state-dir", type=Path, help="Private state root outside all Git repositories; defaults to ARGUS_HOME or XDG state/argus")
    p.add_argument("--project-overrides", help="JSON file path or nonsecret inline JSON for project settings")
    p.add_argument("--overrides", help="JSON file path or nonsecret inline JSON for runtime settings")
    p.add_argument("--run-id", help="Freeze this execution's immutable config; omitted with --init creates a random UUID")
    p.add_argument("--session-id", help="Stable host session identity for reusing the current task")
    p.add_argument("--new-task", action="store_true", help="Start an independent task in this session")
    p.add_argument("--init", action="store_true", help="Initialize this agent's argus-model.json; repository stays untouched")
    p.add_argument("--config-only", action="store_true", help="Save setup configuration without creating a run snapshot or session binding")
    args = p.parse_args()
    stage = "host-config-discovery"
    try:
        paths = args.config or [Path.home() / x for x in PATHS.get(args.host, ())]
        if args.host == "codex" and not args.config and os.environ.get("CODEX_HOME"):
            paths = [Path(os.environ["CODEX_HOME"]) / "config.toml"]
        if args.host == "pi" and not args.config and os.environ.get("PI_CODING_AGENT_DIR"):
            paths = [Path(os.environ["PI_CODING_AGENT_DIR"]) / "settings.json"]
        if args.host in {"claude", "grok"} and not args.config:
            paths = [runtime_directory(args.host) / ("config.toml" if args.host == "grok" else "settings.json")]
        if args.runtime_dir and not args.config and args.host != "cursor":
            paths = [args.runtime_dir / ("config.toml" if args.host in {"codex", "grok"} else "settings.json")]
        records = inspect_config(args.host, paths, args.profile)
        discovered = codex_session(runtime_directory("codex", args.runtime_dir)) if args.host == "codex" else {}
        session = {"model": public(args.session_model), "provider": public(args.session_provider), "effort": public(args.session_effort), "source": "caller-supplied-session-metadata"}
        session["sources"] = {}
        for field in ("model", "effort"):
            if session[field] != "unknown":
                session["sources"][field] = "caller-supplied-session-metadata"
            elif discovered.get(field, "unknown") != "unknown":
                session[field] = discovered[field]
                session["sources"][field] = "codex-last-recorded-turn-context"
        if session["sources"] and all(v == "codex-last-recorded-turn-context" for v in session["sources"].values()):
            session["source"] = "codex-last-recorded-turn-context"
        if args.model_catalog and not args.model_catalog.is_file():
            raise FileNotFoundError("override file missing")
        overrides = load_override(args.overrides)
        project_overrides = load_override(args.project_overrides)
        catalog = load_json(args.model_catalog) if args.model_catalog else None
        stage = "workspace-and-argus-config"
        session_id = args.session_id or ((os.environ.get("CODEX_THREAD_ID") or os.environ.get("CODEX_SESSION_ID")) if args.host == "codex" else None)
        if args.command == "ensure-run":
            if args.stage is None or args.init or args.config_only or args.run_id or overrides or project_overrides:
                raise ValueError("ensure-run takes --stage and rejects --init/--config-only/--run-id/overrides")
            stage = "ensure-run"
            print(json.dumps(ensure_run(args.project, args.host, args.stage, args.platform, parse_answers(args.answers),
                                        session, records, args.runtime_dir, args.state_dir, args.project_id,
                                        session_id, args.new_task), ensure_ascii=False, indent=2))
            return 0
        config, sources, runtime_path, snapshot, run_id, reused = configure_session(
            args.project, args.host, args.runtime_dir,
            overrides, args.init, args.run_id, session,
            args.state_dir, project_overrides, catalog, args.project_id, session_id, args.new_task,
            config_only=args.config_only)
        auto_pruned = auto_prune(sources["stateRoot"]) if not args.config_only and not reused and snapshot is not None else None
        stage = "report-generation"
        delivery_status = publication_status(config)
        tla_env = os.environ.get("TLA2TOOLS")
        tla_default = Path(sources["stateRoot"]) / "tools" / "tla2tools.jar"
        tla_jar = Path(tla_env).expanduser() if tla_env and Path(tla_env).expanduser().is_file() else (tla_default if tla_default.is_file() else None)
        report = {"schemaVersion": 1, "host": args.host, "testedAt": datetime.now(timezone.utc).isoformat(),
                  "configuredSources": records,
                  "configuredDefault": resolve_declared(records) if args.config and records else {"status": "candidate", "reason": "host must resolve managed/project/env/session precedence", "candidates": records},
                  "sessionEffective": session,
                  "agentSlots": host_agent_slots(args.host, records),
                  "configSources": sources, "configPath": str(runtime_path) if runtime_path else None,
                  "projectId": sources["projectId"],
                  "workspacePath": str(Path(snapshot).parent) if snapshot else None,
                  "storagePolicy": "private-external", "deliveryStatus": delivery_status,
                  "runId": run_id, "runConfigPath": str(snapshot) if snapshot else None,
                  "runConfigHash": hashlib.sha256(snapshot.read_bytes()).hexdigest() if snapshot else None,
                  "roles": {k: {"mode": v.get("mode"), "inherit": v.get("inherit"), "model": public(v.get("model")),
                                "provider": public(v.get("provider")), "status": "requires-host-verification"} for k, v in config["roles"].items()},
                  "executables": {k: {"path": shutil.which(k), "status": "found-not-verified" if shutil.which(k) else "not-found"} for k in ["node", "npx", "java", "k6", "sysbench", "docker"]},
                  "formalTools": {"tla2tools": {"path": str(tla_jar) if tla_jar else str(tla_default), "status": "found-not-verified" if tla_jar else "not-found"}},
                  "integrationStatus": "NOT_VERIFIED", "configWritten": str(runtime_path) if args.init and not reused else None,
                  "sessionRunReused": reused}
        if auto_pruned is not None:
            report["autoPruned"] = auto_pruned
        explicit_roles = merge({k: v for k, v in agent_settings(load_json(runtime_path)).items() if k != "projects"} if runtime_path else {},
                               overrides or {}).get("roles", {})
        report.update({"defaultEffort": config["defaultEffort"], "modelMapping": model_mapping(config, session, catalog, explicit_roles),
                       "detectedModels": list(model_catalog_entries(catalog)) if catalog is not None else []})
        print(mapping_markdown(report) if args.format == "markdown" else json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, TypeError, OSError) as exc:
        # Parser exception text may embed secret input; report the type only.
        safe_reasons = {
            "personal state must be outside project and Git repositories",
            "agent setup configuration must be outside Git repositories",
            "invalid project ID", "existing project directory not found",
            "existing session run: use the config change route",
            "existing session run snapshot is missing",
            "invalid runId", "override file missing", "unsupported Argus config version",
            "cannot combine --config-only with --run-id",
            "ensure-run takes --stage and rejects --init/--config-only/--run-id/overrides",
            "platform is required for this stage", "answers must be a JSON object",
            "select a runtime before initializing",
        }
        safe = str(exc) in safe_reasons or re.fullmatch(r"invalid (answer|choice): [a-z_]+", str(exc))
        reason = str(exc) if safe else "inspect the indicated stage and local configuration"
        print(json.dumps({"schemaVersion": 1, "status": "BLOCKED", "stage": stage,
                          "errorType": type(exc).__name__, "reason": reason}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
