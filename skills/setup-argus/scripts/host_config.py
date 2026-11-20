#!/usr/bin/env python3
"""Load one Argus configuration per agent and keep run outputs outside repositories."""
import argparse
import hashlib
import json
import os
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_schema import agent_settings, load_json, load_override, merge, model_catalog_entries, public
from discovery import (codex_session, host_agent_slots, inspect_config, mapping_markdown, model_mapping,
                       publication_status, resolve_declared)
from ensure_run import STAGES, ensure_run, parse_answers
from workspace import auto_prune, configure_session, runtime_directory


PATHS = {
    "cursor": (),
    "codex": (".codex/config.toml",),
    "pi": (".pi/agent/settings.json",),
    "claude": (".claude/settings.json",),
    "grok": (".grok/config.toml",),
    "agy": (".gemini/settings.json",),
}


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
