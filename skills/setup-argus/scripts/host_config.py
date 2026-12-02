#!/usr/bin/env python3
"""Argus setup CLI: ensure-run prepares a new run, save persists confirmed settings, doctor reports read-only."""
import argparse
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_schema import CASE_FORMATS, ConfigError, agent_settings, load_json, load_override, merge, model_catalog_entries, public
from discovery import (codex_session, host_agent_slots, inspect_config, mapping_markdown, model_mapping,
                       publication_status, resolve_declared)
from ensure_run import DEVICES, RUN_MODES, STAGES, ensure_run, parse_answers
from preflight import run_preflight
from workspace import HOSTS, configure, host_config_files, runtime_directory


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=["ensure-run", "preflight", "save", "doctor"],
                   help="ensure-run: create or reuse a run, asking only for this stage's missing settings; "
                        "preflight: read-only check of missing settings, private files and dependencies; "
                        "save: persist confirmed settings without a run; doctor: read-only report")
    p.add_argument("--stage", choices=STAGES, help="ensure-run/preflight: the workflow stage about to start")
    p.add_argument("--platform", choices=["web", "mobile", "api", "both"], help="ensure-run/preflight: target platform for explore/execute")
    p.add_argument("--device", choices=list(DEVICES), help="ensure-run: target mobile OS for view grouping (android or ios)")
    p.add_argument("--mode", choices=list(RUN_MODES), help="ensure-run: run scope mode (full or regression)")
    p.add_argument("--skills", default="", help="ensure-run/preflight: comma-separated skills (web,mobile,mysql,performance,security)")
    p.add_argument("--detected-channels", help="ensure-run/preflight: comma-separated available online bug channels (feishu_cli,wecom_cli)")
    p.add_argument("--answers", help="ensure-run: JSON object of question id to chosen label or value")
    p.add_argument("--host", choices=[*HOSTS, "unknown"], default="unknown", help="Use session metadata, not model-name guesses")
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
    p.add_argument("--project-overrides", help="save: JSON file path or nonsecret inline JSON for project settings")
    p.add_argument("--overrides", help="save: JSON file path or nonsecret inline JSON for runtime settings")
    p.add_argument("--session-id", help="ensure-run: stable host session identity for reusing the current task")
    p.add_argument("--new-task", action="store_true", help="ensure-run: start an independent task in this session")
    p.add_argument("--run-id", help="ensure-run: reuse this existing run when the host exposes no session identity")
    p.add_argument("--config-only", action="store_true", help="ensure-run: save this stage's settings without creating a run")
    p.add_argument("--suite", help="ensure-run: case suite (feature) name that groups a new run with its earlier runs")
    p.add_argument("--case-format", choices=list(CASE_FORMATS),
                   help="ensure-run: one-shot case format override for this new run")
    args = p.parse_args()
    stage = "host-config-discovery"
    try:
        paths = args.config or host_config_files(args.host, args.runtime_dir)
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
            raise ConfigError("override file missing")
        overrides = load_override(args.overrides)
        project_overrides = load_override(args.project_overrides)
        catalog = load_json(args.model_catalog) if args.model_catalog else None
        stage = "workspace-and-argus-config"
        skills = tuple(s.strip() for s in (args.skills or "").split(",") if s.strip())
        explicit_channels = (
            [c.strip() for c in args.detected_channels.split(",") if c.strip()]
            if args.detected_channels is not None else None
        )
        if args.command == "preflight":
            if args.stage is None or overrides or project_overrides:
                raise ConfigError("preflight takes --stage and is read-only")
            stage = "preflight"
            print(json.dumps(run_preflight(
                args.project, args.host, args.stage, args.platform,
                args.runtime_dir, args.state_dir, args.project_id,
                skills=skills, available_channels=explicit_channels,
                case_format=args.case_format), ensure_ascii=False, indent=2))
            return 0
        if args.command == "ensure-run":
            if args.stage is None or overrides or project_overrides:
                raise ConfigError("ensure-run takes --stage and rejects overrides")
            stage = "ensure-run"
            session_id = args.session_id or ((os.environ.get("CODEX_THREAD_ID") or os.environ.get("CODEX_SESSION_ID")) if args.host == "codex" else None)
            print(json.dumps(ensure_run(args.project, args.host, args.stage, args.platform, parse_answers(args.answers),
                                        session, records, args.runtime_dir, args.state_dir, args.project_id,
                                        session_id, args.new_task, args.run_id, args.config_only,
                                        args.case_format, args.suite, available_channels=explicit_channels,
                                        skills=skills, device=args.device, mode=args.mode), ensure_ascii=False, indent=2))
            return 0
        if args.case_format is not None:
            raise ConfigError("--case-format is only valid for ensure-run")
        if args.device is not None or args.mode is not None:
            raise ConfigError("--device and --mode are only valid for ensure-run")
        save = args.command == "save"
        if not save and (overrides or project_overrides):
            raise ConfigError("doctor is read-only; use save for overrides")
        config, sources, runtime_path = configure(
            args.project, args.host, args.runtime_dir, overrides, save, session, args.state_dir,
            project_overrides, catalog, args.project_id)
        if save and args.format == "json":
            print(json.dumps({"schemaVersion": 1, "status": "SAVED", "projectId": sources["projectId"],
                              "configWritten": str(runtime_path)}, ensure_ascii=False))
            return 0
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
                  "storagePolicy": "private-external", "deliveryStatus": delivery_status,
                  "roles": {k: {"mode": v.get("mode"), "inherit": v.get("inherit"), "model": public(v.get("model")),
                                "provider": public(v.get("provider")), "status": "requires-host-verification"} for k, v in config["roles"].items()},
                  "executables": {k: {"path": shutil.which(k), "status": "found-not-verified" if shutil.which(k) else "not-found"} for k in ["node", "npx", "java", "k6", "sysbench", "docker"]},
                  "formalTools": {"tla2tools": {"path": str(tla_jar) if tla_jar else str(tla_default), "status": "found-not-verified" if tla_jar else "not-found"}},
                  "integrationStatus": "NOT_VERIFIED", "configWritten": str(runtime_path) if save else None}
        explicit_roles = merge({k: v for k, v in agent_settings(load_json(runtime_path)).items() if k != "projects"} if runtime_path else {},
                               overrides or {}).get("roles", {})
        report.update({"defaultEffort": config["defaultEffort"], "modelMapping": model_mapping(config, session, catalog, explicit_roles),
                       "detectedModels": list(model_catalog_entries(catalog)) if catalog is not None else []})
        print(mapping_markdown(report) if args.format == "markdown" else json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, TypeError, OSError) as exc:
        # Parser exception text may embed secret input; only ConfigError text is fixed and safe to show.
        reason = str(exc) if isinstance(exc, ConfigError) else "inspect the indicated stage and local configuration"
        print(json.dumps({"schemaVersion": 1, "status": "BLOCKED", "stage": stage,
                          "errorType": type(exc).__name__, "reason": reason}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
