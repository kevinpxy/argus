"""Private project identity, immutable run snapshots and session-to-run binding."""
import fcntl
import hashlib
import os
import re
import uuid
from pathlib import Path

from config_schema import (ConfigError, agent_settings, initial_config, load_json, merge, model_catalog_entries,
                           project_settings, runtime_overrides, update_sheet, write_json)
from prune_runs import prune_state_root


RUNTIME_DIRS = {
    "cursor": (None, ".cursor"),
    "codex": ("CODEX_HOME", ".codex"),
    "pi": ("PI_CODING_AGENT_DIR", ".pi/agent"),
    "claude": ("CLAUDE_CONFIG_DIR", ".claude"),
    "grok": ("GROK_HOME", ".grok"),
    "agy": (None, ".gemini/config"),
}


def workspace_paths(project, host, runtime_dir=None, state_dir=None, project_id=None, allocate=False):
    project = project.resolve()
    root = (state_dir or Path(os.environ.get("ARGUS_HOME") or
            str(Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state"))) / "argus"))).expanduser().resolve()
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
    if host not in RUNTIME_DIRS:
        raise ConfigError("runtime identity is required")
    env, relative = RUNTIME_DIRS[host]
    return Path(os.environ[env]).expanduser().resolve() if env and os.environ.get(env) else Path.home() / relative


def configure(project, host, runtime_dir=None, overrides=None, initialize=False, run_id=None, session=None,
              state_dir=None, project_overrides=None, model_catalog=None, project_id=None, config_only=False):
    paths = workspace_paths(project, host, runtime_dir, state_dir, project_id, initialize or run_id is not None)
    runtime_path = paths["configPath"]
    if initialize and runtime_path is None:
        raise ConfigError("select a runtime before initializing")
    overrides = runtime_overrides(overrides or {"schemaVersion": 1})
    # 已保存配置先与覆盖合并再校验，覆盖可替换已失效的条目。
    current = load_json(runtime_path) if runtime_path else {"schemaVersion": 1}
    if model_catalog is not None:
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
        for directory in (snapshot.parent.parent, snapshot.parent):
            directory.mkdir(exist_ok=True, mode=0o700)
        write_json(snapshot, {"schemaVersion": 1, "runId": run_id, "host": host,
                              "config": effective, "sources": sources, "sessionEffective": session or {}}, immutable=True)
    return effective, sources, runtime_path, snapshot, run_id


def configure_session(project, host, runtime_dir, session, state_dir, project_id, session_id, new_task, run_id=None):
    if run_id is not None:
        if not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", run_id):
            raise ConfigError("invalid run ID")
        paths = workspace_paths(project, host, runtime_dir, state_dir, project_id)
        snapshot = paths["projectDir"] / "runs" / run_id / "argus-model.json"
        if not snapshot.is_file():
            raise ConfigError("existing run snapshot not found")
        data = load_json(snapshot)
        return data["config"], data["sources"], paths["configPath"], snapshot, run_id, True
    if not session_id:
        return (*configure(project, host, runtime_dir, None, False, str(uuid.uuid4()), session,
                           state_dir, None, None, project_id), False)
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
                data = load_json(snapshot)
                return data["config"], data["sources"], paths["configPath"], snapshot, bound_id, True
            if snapshot.parent.exists():
                raise ConfigError("existing session run snapshot is missing")
            run_id = bound_id
        else:
            run_id = str(uuid.uuid4())
            write_json(marker, {"schemaVersion": 1, "runId": run_id})
        try:
            return (*configure(project, host, runtime_dir, None, False, run_id, session,
                               state_dir, None, None, paths["projectId"]), False)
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
