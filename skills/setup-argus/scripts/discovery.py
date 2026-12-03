"""Read-only host discovery and model-mapping reports for full setup and doctor."""
import hashlib
import json
import os
import re
import tomllib
from pathlib import Path

from config_schema import ROLE_PURPOSES, model_catalog_entries, public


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


_CONFLICT_ISSUES = {
    "model-not-in-catalog": "需重选（模型不可用）",
    "effort-unsupported": "需重选（强度不支持）",
}
_CATALOG_ISSUES = {
    "execution-mode-unverified": "执行方式不支持",
    "image-input-unverified": "不支持图片",
}


def _row_conflicts(row, has_catalog):
    notes = [_CONFLICT_ISSUES[i] for i in row["issues"] if i in _CONFLICT_ISSUES]
    if has_catalog and row["resolvedModel"] != "unknown":
        notes.extend(_CATALOG_ISSUES[i] for i in row["issues"] if i in _CATALOG_ISSUES)
    return notes


def _format_cell(value):
    return str(value).replace("|", "\\|").replace("\n", " ")


def mapping_markdown(report, verbose=False):
    session = report.get("sessionEffective", {})
    s_model = session.get("model", "unknown")
    s_effort = session.get("effort", "unknown")
    detected = report.get("detectedModels") or []
    rows = report["modelMapping"]
    if verbose:
        lines = [f"当前宿主：{report['host']}；默认推理强度：{report['defaultEffort']}",
                 f"配置文件：{report['configPath']}",
                 f"会话最后记录：模型 {s_model}，强度 {s_effort}（来源：{session.get('source', 'unknown')}）",
                 "", "| 角色 | 职责 | 配置模型 | 解析后的目标模型 | 推理强度（配置 → 解析） | 执行方式 | 来源 | 待处理 |",
                 "| --- | --- | --- | --- | --- | --- | --- | --- |"]
        for row in rows:
            values = [row["role"], row["purpose"], row["configuredModel"], row["resolvedModel"],
                      row["requestedEffort"] + " → " + row["resolvedEffort"], row["mode"], row["source"],
                      ", ".join(row["issues"]) or "配置已解析；未执行验证"]
            lines.append("| " + " | ".join(_format_cell(v) for v in values) + " |")
        lines.extend(["", "可用模型：" + (", ".join(detected) or "尚未由宿主提供，保持 unknown"),
                      "推理强度按各模型已发现能力提供选项；session 无法解析时先明确选择。"])
        return "\n".join(lines)

    has_catalog = bool(detected)
    default_effort = report["defaultEffort"]
    flagged = []
    for row in rows:
        conflicts = _row_conflicts(row, has_catalog)
        is_override = (row["source"] != "skill-default"
                       or row["configuredModel"] != "inherit-parent"
                       or row["requestedEffort"] != default_effort)
        if conflicts or is_override:
            flagged.append((row, conflicts, is_override))

    session_note = f"当前会话：模型 `{s_model}`，强度 `{s_effort}`"
    models_note = ", ".join(detected) if detected else "宿主未提供"
    if not flagged:
        return "\n".join([
            f"- **子 Agent 模型（{len(rows)}/{len(rows)} 默认继承）**：全部跟随当前会话，默认强度 `{default_effort}`（{session_note}）",
            f"- **可用模型**：{models_note}；完整逐角色明细可运行 `--format markdown --verbose`",
        ])

    lines = [
        f"默认强度 `{default_effort}` · {session_note} · 可用模型：{models_note}",
        "",
        "| 角色 | 模型 / 强度 | 状态 |",
        "| --- | --- | --- |",
    ]
    for row, conflicts, is_override in flagged:
        model_label = (f"继承({row['resolvedModel']})" if row["resolvedModel"] != "unknown" else "继承会话") \
            if row["configuredModel"] == "inherit-parent" else row["configuredModel"]
        effort_label = (f"session→{row['resolvedEffort']}" if row["resolvedEffort"] != "unknown" else "session") \
            if row["requestedEffort"] == "session" else row["requestedEffort"]
        if conflicts:
            status = "⚠️ " + "；".join(conflicts)
        elif "session-effort-unavailable" in row["issues"]:
            status = "自定义覆盖（会话强度未知）" if is_override else "会话强度未知"
        else:
            status = "自定义覆盖"
        values = [f"{row['purpose']}（{row['role']}）", f"{model_label} / {effort_label}", status]
        lines.append("| " + " | ".join(_format_cell(v) for v in values) + " |")
    rest = len(rows) - len(flagged)
    if rest:
        lines.append(f"\n其余 {rest} 个角色默认继承当前会话（强度 `{default_effort}`）；完整明细可加 `--verbose`。")
    else:
        lines.append("\n完整 8 列明细可加 `--verbose` 查看。")
    return "\n".join(lines)
