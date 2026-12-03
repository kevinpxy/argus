"""Private project identity, immutable run snapshots and session-to-run binding."""
import fcntl
import hashlib
import os
import re
import uuid
from pathlib import Path

from config_schema import (ConfigError, agent_settings, initial_config, load_json, merge, model_catalog_entries,
                           project_settings, runtime_overrides, update_sheet, write_json)
from layout import VIEW_DIR, can_hold_view, find_run, suite_runs
from prune_runs import prune_state_root, resolve_state_root
import run_layout


# 宿主 → (Agent 根环境变量, 默认 Agent 根, 宿主模型配置相对 Agent 根的位置)
HOSTS = {
    "cursor": (None, ".cursor", None),
    "codex": ("CODEX_HOME", ".codex", "config.toml"),
    "pi": ("PI_CODING_AGENT_DIR", ".pi/agent", "settings.json"),
    "claude": ("CLAUDE_CONFIG_DIR", ".claude", "settings.json"),
    "grok": ("GROK_HOME", ".grok", "config.toml"),
    "agy": (None, ".gemini/config", "../settings.json"),
}


def workspace_paths(project, host, runtime_dir=None, state_dir=None, project_id=None, allocate=False):
    project = project.resolve()
    root = resolve_state_root(state_dir)
    if root.is_relative_to(project) or any((parent / ".git").exists() for parent in [root, *root.parents]):
        raise ConfigError("personal state must be outside project and Git repositories")
    projects = root / "projects"
    if project_id is not None:
        if not re.fullmatch(r"[\w][\w.-]{0,127}", project_id) or project_id in {".", ".."}:
            raise ConfigError("invalid project ID")
        existing = projects / project_id
        if existing.is_symlink() or not existing.is_dir():
            raise ConfigError("existing project directory not found")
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
            raise ConfigError("agent setup configuration must be outside Git repositories")
    return {"stateRoot": root, "projectId": project_id, "projectDir": root / "projects" / project_id,
            "configPath": config_path}


def runtime_directory(host, explicit=None):
    if explicit:
        return explicit.expanduser().resolve()
    if host not in HOSTS:
        raise ConfigError("runtime identity is required")
    env, relative, _ = HOSTS[host]
    return Path(os.environ[env]).expanduser().resolve() if env and os.environ.get(env) else Path.home() / relative


def host_config_files(host, runtime_dir=None):
    if HOSTS.get(host, (None, None, None))[2] is None:
        return []
    return [Path(os.path.normpath(runtime_directory(host, runtime_dir) / HOSTS[host][2]))]


def configure(project, host, runtime_dir=None, overrides=None, save=False, session=None, state_dir=None,
              project_overrides=None, model_catalog=None, project_id=None):
    """返回 (生效配置, 来源, argus-model.json 路径)；save=True 时合并写入，否则只读预览。不创建 run。"""
    paths = workspace_paths(project, host, runtime_dir, state_dir, project_id, allocate=save)
    runtime_path = paths["configPath"]
    if save and runtime_path is None:
        raise ConfigError("select a runtime before initializing")
    overrides = runtime_overrides(overrides or {"schemaVersion": 1})
    # 已保存配置先与覆盖合并再校验，覆盖可替换已失效的条目。
    current = load_json(runtime_path) if runtime_path else {"schemaVersion": 1}
    if model_catalog is not None:
        check_catalog(model_catalog, overrides, current, session)
    patch = {**overrides, "projects": {paths["projectId"]: project_settings(project_overrides or {"schemaVersion": 1})}}
    current = update_sheet(runtime_path, patch, agent_settings) if save else agent_settings(merge(current, patch))
    runtime = {k: v for k, v in current.items() if k != "projects"}
    effective = merge(merge(initial_config(), current["projects"][paths["projectId"]]), runtime)
    effective.pop("host", None)
    project_settings({"schemaVersion": 1, "delivery": effective["delivery"], "bugPublisher": effective["bugPublisher"]})
    sources = {"configPath": str(runtime_path) if runtime_path else None,
               "projectId": paths["projectId"],
               "projectDir": str(paths["projectDir"]), "stateRoot": str(paths["stateRoot"])}
    return effective, sources, runtime_path


def check_catalog(model_catalog, overrides, current, session):
    catalog = model_catalog_entries(model_catalog)
    for binding in overrides.get("roles", {}).values():
        model = binding.get("model")
        if model and model != "inherit-parent" and model not in catalog:
            raise ConfigError("selected model was not discovered")
        if model and model != "inherit-parent" and binding.get("effort", "session") not in {"session", "model-default"} and binding["effort"] not in catalog[model]["efforts"]:
            raise ConfigError("selected effort is unsupported for this model")
    if overrides.get("defaultEffort") not in {None, "session", "model-default"}:
        if not any(overrides["defaultEffort"] in entry["efforts"] for entry in catalog.values()):
            raise ConfigError("default effort was not discovered")
        merged = agent_settings(merge(current, overrides))
        preview = merge(initial_config(), {k: v for k, v in merged.items() if k != "projects"})
        for binding in preview["roles"].values():
            level = binding.get("effort", preview["defaultEffort"])
            model = binding.get("model", "inherit-parent")
            if model == "inherit-parent":
                model = (session or {}).get("model", "unknown")
            if level not in {"session", "model-default"} and (model not in catalog or level not in catalog[model]["efforts"]):
                raise ConfigError("default effort is not verified for every assigned model")


def view_root(project, project_dir, settings):
    """人看的产物根：未关闭 viewInProject 时为当前会话项目的 .argus/（不要求 Git），否则留在 projectDir/view。"""
    if settings.get("viewInProject", True) and can_hold_view(project):
        return project.resolve() / VIEW_DIR
    return project_dir / "view"


def freeze_run(project, host, run_id, session=None, runtime_dir=None, state_dir=None, project_id=None, case_format=None,
               suite=None):
    """按已保存配置写出不可变的 run 快照，返回 (生效配置, 来源, argus-model.json 路径, 快照路径)；续接旧 run 沿用其快照名。"""
    project_id = workspace_paths(project, host, runtime_dir, state_dir, project_id, allocate=True)["projectId"]
    effective, sources, runtime_path = configure(project, host, runtime_dir, state_dir=state_dir, project_id=project_id)
    if case_format is not None:
        effective["caseFormat"] = case_format
    saved = load_json(runtime_path) if runtime_path else {}
    project_saved = saved.get("projects", {}).get(project_id, {})
    delivery_configured = "mode" in project_saved.get("delivery", {})
    project_dir = Path(sources["projectDir"])
    runs = suite_runs(project_dir, suite)
    sources = {**sources, "suite": runs.parent.name,
               "viewRoot": str(view_root(project, project_dir, project_saved))}
    snapshot = run_layout.path(runs / run_id, "config")
    if not snapshot.is_file():
        snapshot = runs / run_id / run_layout.FILES["config"][-1]
    for directory in (runs.parent.parent, runs.parent, runs, snapshot.parent):
        directory.mkdir(exist_ok=True, mode=0o700)
    write_json(snapshot, {"schemaVersion": 1, "runId": run_id, "host": host,
                          "config": effective, "sources": sources, "sessionEffective": session or {},
                          "deliveryConfiguredAtFreeze": delivery_configured}, immutable=True)
    return effective, sources, runtime_path, snapshot


def check_reused_case_format(data, case_format):
    if case_format is not None and data.get("config", {}).get("caseFormat", "xlsx") != case_format:
        raise ConfigError("reused run already froze a different caseFormat; pass --new-task to start a run with --case-format")


def bound_snapshot(project_dir, run_id):
    run_dir = find_run(project_dir, run_id)
    return run_layout.path(run_dir, "config") if run_dir else None


def configure_session(project, host, runtime_dir, session, state_dir, project_id, session_id, new_task, run_id=None,
                      case_format=None, suite=None):
    if run_id is not None:
        if not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", run_id):
            raise ConfigError("invalid run ID")
        paths = workspace_paths(project, host, runtime_dir, state_dir, project_id)
        snapshot = bound_snapshot(paths["projectDir"], run_id)
        if snapshot is None or not snapshot.is_file():
            raise ConfigError("existing run snapshot not found")
        data = load_json(snapshot)
        check_reused_case_format(data, case_format)
        return data["config"], data["sources"], paths["configPath"], snapshot, run_id, True
    if not session_id:
        run_id = str(uuid.uuid4())
        return (*freeze_run(project, host, run_id, session, runtime_dir, state_dir, project_id, case_format, suite),
                run_id, False)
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
            snapshot = bound_snapshot(paths["projectDir"], bound_id)
            if snapshot is not None and snapshot.is_file():
                data = load_json(snapshot)
                check_reused_case_format(data, case_format)
                return data["config"], data["sources"], paths["configPath"], snapshot, bound_id, True
            if snapshot is not None:
                raise ConfigError("existing session run snapshot is missing")
            run_id = bound_id
        else:
            run_id = str(uuid.uuid4())
            write_json(marker, {"schemaVersion": 1, "runId": run_id})
        try:
            return (*freeze_run(project, host, run_id, session, runtime_dir, state_dir, paths["projectId"], case_format,
                                suite), run_id, False)
        except Exception:
            if previous:
                write_json(marker, previous)
            else:
                marker.unlink(missing_ok=True)
            raise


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
