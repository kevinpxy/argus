"""Argus config schema: validation, defaults, merge and atomic persistence."""
import fcntl
import json
import os
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "argus" / "scripts"))
from agent_roles import ROLE_PURPOSES


class ConfigError(ValueError):
    """错误信息只含固定文本与字段名，可原样返回给用户。"""


RUNTIME_KEYS = {"roles", "execution", "defaultEffort"}
PROJECT_KEYS = {"execution", "bugPublisher", "delivery", "caseFormat", "viewInProject"}
CASE_FORMATS = ("xlsx", "xmind", "csv")
# 已停用：旧配置读取时丢弃，下次保存即清除。测试目标与白名单只来自 web-private.json。
RETIRED_KEYS = {"decision", "coverage", "prdPath", "baseUrlEnv", "allowedHosts"}
RETIRED_EXECUTION_KEYS = {"webAssistant"}
LEGACY_ROLES = {"generation": ("script_generation",),
                "reasoning": ("case_review", "db_assertion"),
                "exploration": ("page_exploration",),
                "bug_analysis": (), "case_generation": (), "code_exploration": ()}


def without_retired(settings):
    result = {k: v for k, v in settings.items() if k not in RETIRED_KEYS}
    if isinstance(result.get("execution"), dict):
        result["execution"] = {k: v for k, v in result["execution"].items() if k not in RETIRED_EXECUTION_KEYS}
    return result


def execution_settings(execution):
    if type(execution.get("requireHumanCaseReview", True)) is not bool:
        raise ConfigError("execution.requireHumanCaseReview must be a boolean")
    for key in ("generationConcurrency", "executionConcurrency", "maxConcurrency", "workers"):
        if key in execution and (type(execution[key]) is not int or execution[key] < 1):
            raise ConfigError("execution." + key + " must be a positive integer")
    if type(execution.get("parallelEnabled", False)) is not bool:
        raise ConfigError("execution.parallelEnabled must be a boolean")


def project_settings(data):
    if set(data) - PROJECT_KEYS - {"schemaVersion"}:
        raise ConfigError("personal project settings contain unknown fields")
    if "execution" in data and not isinstance(data["execution"], dict):
        raise ConfigError("execution must be an object")
    execution_settings(data.get("execution", {}))
    if type(data.get("viewInProject", True)) is not bool:
        raise ConfigError("viewInProject must be a boolean")
    if data.get("caseFormat", "xlsx") not in CASE_FORMATS:
        raise ConfigError("caseFormat must be one of xlsx, xmind, csv")
    delivery = data.get("delivery", {})
    if (not isinstance(delivery, dict) or set(delivery) - {"mode", "requiresReadback", "onFailure"}
            or delivery.get("mode", "online") not in {"online", "local", "both"}
            or delivery.get("requiresReadback", True) is not True
            or delivery.get("onFailure", "ask") not in {"ask", "local", "stop"}):
        raise ConfigError("delivery requires readback and a valid fallback policy")
    publisher = data.get("bugPublisher", {})
    if (not isinstance(publisher, dict)
            or publisher.get("method", "auto") not in {"auto", "mcp", "api", "cli", "browser", "webhook", "local"}
            or publisher.get("tableAction", "existing") not in {"create", "existing", "import"}):
        raise ConfigError("invalid bug table method or action")
    if "localFormat" in publisher and publisher["localFormat"] not in ("xlsx", "csv"):
        raise ConfigError("bugPublisher.localFormat must be one of xlsx, csv")
    if publisher.get("csvConfirmed", True) is not True:
        raise ConfigError("bugPublisher.csvConfirmed must be true when present")
    if publisher.get("method") == "local" and delivery.get("mode", "online") in {"online", "both"}:
        raise ConfigError("local-only publisher cannot complete online delivery")
    return data


def update_sheet(path, overrides, validate):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with path.with_suffix(".lock").open("a") as lock:
        os.chmod(lock.name, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)
        # 先合并再校验：覆盖可以整体替换已保存但已失效的角色绑定。
        result = validate(merge(load_json(path), overrides))
        if not path.exists() or load_json(path) != result:
            write_json(path, result)
    return result


def agent_settings(data):
    if data.get("schemaVersion") != 1:
        raise ConfigError("unsupported Argus config version")
    runtime = without_retired({k: v for k, v in data.items() if k != "projects"})
    if isinstance(runtime.get("roles"), dict):
        saved_roles = runtime["roles"]
        runtime["roles"] = {role: binding for role, binding in saved_roles.items() if role not in LEGACY_ROLES}
        for legacy, replacements in LEGACY_ROLES.items():
            if legacy in saved_roles:
                for role in replacements:
                    runtime["roles"].setdefault(role, saved_roles[legacy])
    runtime = runtime_overrides(runtime)
    projects = data.get("projects", {})
    if not isinstance(projects, dict):
        raise ConfigError("invalid project settings map")
    projects = {pid: without_retired(s) if isinstance(s, dict) else s
                for pid, s in projects.items()}
    for project_id, settings in projects.items():
        if not re.fullmatch(r"[\w][\w.-]{0,127}", project_id) or project_id in {".", ".."} or not isinstance(settings, dict) or settings.get("schemaVersion") != 1:
            raise ConfigError("invalid project entry")
        project_settings(settings)
    return {**runtime, "projects": projects}


def load_json(path):
    if not path.is_file():
        return {"schemaVersion": 1}
    data = json.loads(path.read_text())
    if not isinstance(data, dict) or data.get("schemaVersion") != 1:
        raise ConfigError("unsupported config")
    return data


def runtime_overrides(data):
    if set(data) - RUNTIME_KEYS - {"schemaVersion"}:
        raise ConfigError("runtime sheet contains project or unknown fields")
    if any(not isinstance(data[k], dict) for k in RUNTIME_KEYS - {"defaultEffort"} if k in data):
        raise ConfigError("invalid runtime override")
    execution_settings(data.get("execution", {}))
    if "defaultEffort" in data:
        effort_value(data["defaultEffort"])
    result = dict(data)
    if "roles" in data:
        result["roles"] = dict(data["roles"])
    for role, binding in data.get("roles", {}).items():
        if role not in ROLE_PURPOSES or not isinstance(binding, dict):
            raise ConfigError("invalid role binding")
        binding = dict(binding)
        if binding.get("mode") == "host":
            binding["mode"] = "delegate"
            binding.pop("inherit", None)
        if binding.get("model") in {"inherit-parent", "auto", "host.default"}:
            binding["model"] = "inherit-parent"
            binding.pop("inherit", None)
            binding.pop("provider", None)
        if binding.get("mode") == "api":
            raise ConfigError(f"roles.{role} uses retired api mode; save a delegate binding for it")
        if binding.get("mode") != "delegate" or "inherit" in binding:
            raise ConfigError("invalid role binding")
        if binding["mode"] == "delegate" and not binding.get("model"):
            binding["model"] = "inherit-parent"
        result["roles"][role] = binding
        if "effort" in binding:
            effort_value(binding["effort"])
    return result


def effort_value(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", value):
        raise ConfigError("invalid reasoning effort")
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


def public(value):
    # Model identifiers only; endpoints may contain credentials, queries or tenant secrets.
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_./:@+-]{1,160}", value) and "://" not in value else "unknown"


def initial_config():
    config = {"schemaVersion": 1, "host": {"detect": "auto"},
              "defaultEffort": "session",
              "roles": {r: {"mode": "delegate", "model": "inherit-parent"} for r in ROLE_PURPOSES},
              "execution": {"retries": 1, "requireHumanCaseReview": True},
              "delivery": {"mode": "online", "requiresReadback": True},
              "bugPublisher": {"provider": "none", "enabled": False}}
    config["roles"]["vision"]["requires"] = ["image-input"]
    return config


def model_catalog_entries(data):
    if data.get("schemaVersion") != 1 or not isinstance(data.get("models"), list):
        raise ConfigError("invalid model catalog")
    entries = {}
    for entry in data["models"]:
        name = entry["id"]
        if public(name) == "unknown" or name in entries:
            raise ConfigError("invalid or duplicate model catalog ID")
        efforts = entry.get("efforts", [])
        modes = entry.get("modes", [])
        capabilities = entry.get("capabilities", [])
        if (not isinstance(efforts, list) or any(effort_value(v) in {"session", "model-default"} for v in efforts)
                or not isinstance(modes, list) or set(modes) - {"host", "delegate", "api"}
                or not isinstance(capabilities, list) or any(not isinstance(v, str) for v in capabilities)):
            raise ConfigError("invalid model capabilities")
        entries[name] = {"id": name, "provider": public(entry.get("provider")), "efforts": efforts,
                         "modes": modes, "capabilities": capabilities}
    return entries


def load_override(value):
    if value is None:
        return None
    if value.lstrip().startswith("{"):
        data = json.loads(value)
        if not isinstance(data, dict) or data.get("schemaVersion") != 1:
            raise ConfigError("unsupported config")
        return data
    path = Path(value)
    if not path.is_file():
        raise ConfigError("override file missing")
    return load_json(path)
