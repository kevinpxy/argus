"""Read-only host discovery and model-mapping reports for full setup and doctor."""
import hashlib
import json
import os
import re
import shutil
import tomllib
from pathlib import Path

from config_schema import ROLE_PURPOSES, model_catalog_entries, public


BUG_CHANNEL_BINARIES = {
    "feishu_cli": ("feishu-cli", "lark-cli", "lark", "feishu"),
    "wecom_cli": ("wecom-cli", "wecom"),
}


def detect_bug_channels(explicit=None):
    """只读探测本机已安装的在线表格 CLI 通道；支持显式传入或环境变量覆盖。"""
    if explicit is not None:
        return [c for c in explicit if c in BUG_CHANNEL_BINARIES]
    env = os.environ.get("ARGUS_DETECTED_BUG_CHANNELS")
    if env is not None:
        items = [item.strip() for item in env.split(",") if item.strip()]
        return [c for c in items if c in BUG_CHANNEL_BINARIES]
    return [channel for channel, binaries in BUG_CHANNEL_BINARIES.items()
            if any(shutil.which(binary) for binary in binaries)]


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
        record = {"source": str(path), "sha256": hashlib.sha256(raw).hexdigest(), "status": "declared", "model": "unknown", "provider": "unknown", "effort": "unknown"}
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
        records.append(record)
    return records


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


def model_mapping(config, session, catalog=None, explicit_roles=()):
    entries = model_catalog_entries(catalog) if catalog is not None else {}
    rows = []
    for role, description in ROLE_PURPOSES.items():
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
