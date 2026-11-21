#!/usr/bin/env python3
"""Prune zero-yield Argus setup runs and orphaned session bindings."""

import argparse
import contextlib
import fcntl
import json
import os
import shutil
import time
from pathlib import Path

VALUABLE_ARTIFACTS = ("cases", "scripts", "evidence", "report.md", "bugs.csv", "runs.csv")
PRUNABLE_MANIFEST_STATES = {"initialized", "setup", "aborted", "cancelled"}
PROJECT_SHELL_ITEMS = {".project-id", ".prune.lock", ".DS_Store", "runs", ".sessions"}


def resolve_state_root(state_dir=None):
    """Argus 产物根：--state-dir > ARGUS_HOME > XDG_STATE_HOME/argus，setup 与清理共用。"""
    root = state_dir or Path(
        os.environ.get("ARGUS_HOME")
        or Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "argus"
    )
    return Path(root).expanduser().resolve()


def dir_stats(path):
    """Return (total_bytes, latest_mtime) for a directory without following symlinks."""
    total_bytes = 0
    latest_mtime = path.lstat().st_mtime
    for root, dirs, files in os.walk(path, followlinks=False):
        root_path = Path(root)
        for name in dirs + files:
            entry = root_path / name
            try:
                st = entry.lstat()
            except OSError:
                continue
            if st.st_mtime > latest_mtime:
                latest_mtime = st.st_mtime
            if not entry.is_symlink() and entry.is_file():
                total_bytes += st.st_size
    return total_bytes, latest_mtime


def classify_run(run_dir, cutoff_ts):
    """Return (prunable: bool, reason: str, size_bytes: int)."""
    if run_dir.is_symlink():
        return False, "symlink-skipped", 0
    if not run_dir.is_dir():
        return False, "not-a-directory", 0

    size_bytes, latest_mtime = dir_stats(run_dir)
    if latest_mtime > cutoff_ts:
        return False, "within-retention-window", size_bytes

    for artifact in VALUABLE_ARTIFACTS:
        target = run_dir / artifact
        if target.exists():
            if target.is_dir() and not any(target.iterdir()):
                continue
            return False, f"has-{artifact}", size_bytes

    manifest_path = run_dir / "manifest.json"
    if not manifest_path.exists():
        return True, "empty-setup-run", size_bytes

    if manifest_path.is_symlink():
        return False, "manifest-symlink-skipped", size_bytes

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False, "corrupt-manifest", size_bytes

    if not isinstance(manifest, dict):
        return False, "invalid-manifest", size_bytes

    state = manifest.get("state")
    if state in PRUNABLE_MANIFEST_STATES and not manifest.get("bugs") and not manifest.get("publication"):
        return True, f"aborted-empty-run:{state}", size_bytes

    return False, f"active-or-retained:{state or 'unknown'}", size_bytes


def load_session_run_id(marker_path):
    """Read runId from a .sessions/<hash>.json file, or return None if invalid."""
    if marker_path.is_symlink() or not marker_path.is_file():
        return None
    try:
        data = json.loads(marker_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    run_id = data.get("runId") if isinstance(data, dict) else None
    return run_id if isinstance(run_id, str) and run_id else None


@contextlib.contextmanager
def optional_lock(lock_path, apply):
    """Acquire an exclusive flock only when apply=True so dry-run stays strictly read-only."""
    if not apply:
        yield
        return
    with lock_path.open("a") as lock_file:
        os.chmod(lock_path, 0o600)
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        yield


def is_empty_project_shell(project_dir, cutoff_ts, pruned_run_ids, pruned_session_names, latest_mtime=None):
    """Return (prunable: bool, size_bytes: int) if project_dir has no valuable data or remaining runs/sessions."""
    if project_dir.is_symlink() or not project_dir.is_dir():
        return False, 0
    for item in project_dir.iterdir():
        if item.name not in PROJECT_SHELL_ITEMS:
            return False, 0
    runs_dir = project_dir / "runs"
    if runs_dir.is_dir() and not runs_dir.is_symlink():
        for r in runs_dir.iterdir():
            if r.name != ".DS_Store" and r.name not in pruned_run_ids:
                return False, 0
    sessions_dir = project_dir / ".sessions"
    if sessions_dir.is_dir() and not sessions_dir.is_symlink():
        for s in sessions_dir.iterdir():
            if s.name != ".DS_Store" and s.name not in pruned_session_names and not s.name.endswith(".lock"):
                return False, 0
    size_bytes, dir_mtime = dir_stats(project_dir)
    effective_mtime = dir_mtime if latest_mtime is None else latest_mtime
    if effective_mtime > cutoff_ts:
        return False, size_bytes
    return True, size_bytes


def prune_project(project_dir, cutoff_ts, apply=False, prune_empty_project=False):
    """Inspect and optionally prune zero-yield runs and stale sessions in one project."""
    result = {
        "projectId": project_dir.name,
        "projectDir": str(project_dir),
        "prunedRuns": [],
        "prunedSessions": [],
        "prunedProject": False,
        "keptRuns": [],
        "skipped": [],
        "bytesReclaimable": 0,
        "bytesFreed": 0,
    }
    if project_dir.is_symlink() or not project_dir.is_dir():
        return result

    _, pre_mtime = dir_stats(project_dir)
    with optional_lock(project_dir / ".prune.lock", apply):
        runs_dir = project_dir / "runs"
        existing_runs = set()
        pruned_run_ids = set()

        if runs_dir.is_dir() and not runs_dir.is_symlink():
            for run_dir in sorted(runs_dir.iterdir()):
                if run_dir.name == ".DS_Store" or not (run_dir.is_dir() or run_dir.is_symlink()):
                    continue
                existing_runs.add(run_dir.name)
                prunable, reason, size_bytes = classify_run(run_dir, cutoff_ts)
                if prunable:
                    entry = {"runId": run_dir.name, "reason": reason, "bytes": size_bytes}
                    result["bytesReclaimable"] += size_bytes
                    if apply:
                        shutil.rmtree(run_dir)
                        result["bytesFreed"] += size_bytes
                    result["prunedRuns"].append(entry)
                    pruned_run_ids.add(run_dir.name)
                elif reason.endswith("skipped") or reason in {"corrupt-manifest", "invalid-manifest"}:
                    result["skipped"].append({"runId": run_dir.name, "reason": reason})
                else:
                    result["keptRuns"].append({"runId": run_dir.name, "reason": reason})

        sessions_dir = project_dir / ".sessions"
        pruned_session_names = set()
        if sessions_dir.is_dir() and not sessions_dir.is_symlink():
            for entry in sorted(sessions_dir.iterdir()):
                if entry.suffix != ".json":
                    continue
                if entry.is_symlink():
                    result["skipped"].append({"sessionFile": entry.name, "reason": "symlink-skipped"})
                    continue
                bound_run_id = load_session_run_id(entry)
                try:
                    mtime = entry.lstat().st_mtime
                except OSError:
                    continue
                reason = None
                if bound_run_id is None:
                    if mtime <= cutoff_ts:
                        reason = "invalid-session-marker"
                elif bound_run_id in pruned_run_ids:
                    reason = "bound-to-pruned-run"
                elif bound_run_id not in existing_runs and mtime <= cutoff_ts:
                    reason = "orphaned-session-target-missing"

                if reason:
                    size_bytes = entry.lstat().st_size
                    lock_sibling = entry.with_suffix(".lock")
                    if lock_sibling.is_file() and not lock_sibling.is_symlink():
                        size_bytes += lock_sibling.lstat().st_size
                    result["bytesReclaimable"] += size_bytes
                    if apply:
                        entry.unlink(missing_ok=True)
                        if lock_sibling.exists() and not lock_sibling.is_symlink():
                            lock_sibling.unlink(missing_ok=True)
                        result["bytesFreed"] += size_bytes
                    result["prunedSessions"].append({
                        "sessionFile": entry.name,
                        "runId": bound_run_id,
                        "reason": reason,
                        "bytes": size_bytes,
                    })
                    pruned_session_names.add(entry.name)

            for entry in sorted(sessions_dir.iterdir()):
                if entry.suffix != ".lock" or entry.is_symlink():
                    continue
                if not entry.with_suffix(".json").exists() and entry.lstat().st_mtime <= cutoff_ts:
                    size_bytes = entry.lstat().st_size
                    result["bytesReclaimable"] += size_bytes
                    if apply:
                        entry.unlink(missing_ok=True)
                        result["bytesFreed"] += size_bytes
                    result["prunedSessions"].append({
                        "sessionFile": entry.name,
                        "runId": None,
                        "reason": "orphaned-session-lock",
                        "bytes": size_bytes,
                    })
                    pruned_session_names.add(entry.name)

    if prune_empty_project:
        empty_shell, shell_bytes = is_empty_project_shell(
            project_dir, cutoff_ts, set() if apply else pruned_run_ids, set() if apply else pruned_session_names,
            latest_mtime=pre_mtime,
        )
        if empty_shell:
            result["prunedProject"] = True
            if apply:
                result["bytesReclaimable"] += shell_bytes
                shutil.rmtree(project_dir)
                result["bytesFreed"] += shell_bytes
            else:
                result["bytesReclaimable"] = max(result["bytesReclaimable"], shell_bytes)

    return result


def prune_state_root(state_dir=None, project_id=None, older_than_hours=24.0, apply=False, now=None, prune_empty_projects=True):
    """Prune zero-yield runs, orphaned sessions, and empty project shells under state_root/projects."""
    root = resolve_state_root(state_dir)
    projects_dir = root / "projects"
    now_ts = time.time() if now is None else now
    cutoff_ts = now_ts - max(0.0, float(older_than_hours)) * 3600.0

    projects = []
    if projects_dir.is_dir():
        with optional_lock(projects_dir / ".lock", apply):
            if project_id:
                target = projects_dir / project_id
                if target.is_dir() and not target.is_symlink():
                    projects.append(prune_project(target, cutoff_ts, apply=apply, prune_empty_project=prune_empty_projects))
            else:
                for item in sorted(projects_dir.iterdir()):
                    if not item.is_dir() or item.is_symlink():
                        continue
                    projects.append(prune_project(item, cutoff_ts, apply=apply, prune_empty_project=prune_empty_projects))

    return {
        "schemaVersion": 1,
        "mode": "apply" if apply else "dry-run",
        "stateRoot": str(root),
        "olderThanHours": older_than_hours,
        "projects": projects,
        "totalPrunedRuns": sum(len(p["prunedRuns"]) for p in projects),
        "totalPrunedSessions": sum(len(p["prunedSessions"]) for p in projects),
        "totalPrunedProjects": sum(1 for p in projects if p["prunedProject"]),
        "totalBytesReclaimable": sum(p["bytesReclaimable"] for p in projects),
        "totalBytesFreed": sum(p["bytesFreed"] for p in projects),
    }


def format_markdown(report):
    """Render a concise Markdown summary of prune results."""
    lines = [
        f"Mode: `{report['mode']}` | State root: `{report['stateRoot']}` | Retention: `{report['olderThanHours']}h`",
        f"Projects: {report['totalPrunedProjects']} | Runs: {report['totalPrunedRuns']} | Sessions: {report['totalPrunedSessions']} | "
        + (f"Freed: {report['totalBytesFreed']} B" if report["mode"] == "apply" else f"Reclaimable: {report['totalBytesReclaimable']} B"),
        "",
        "| Project | Pruned Project | Pruned Runs | Pruned Sessions | Kept Runs | Reclaimable / Freed (B) |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for p in report["projects"]:
        size = p["bytesFreed"] if report["mode"] == "apply" else p["bytesReclaimable"]
        lines.append(
            f"| {p['projectId']} | {'yes' if p['prunedProject'] else 'no'} | {len(p['prunedRuns'])} | {len(p['prunedSessions'])} | {len(p['keptRuns'])} | {size} |"
        )
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description="Prune zero-yield Argus setup runs and orphaned sessions.")
    parser.add_argument("--state-dir", type=Path, help="Override Argus state root (defaults to ARGUS_HOME or XDG_STATE_HOME/argus)")
    parser.add_argument("--project-id", help="Only inspect/prune a specific projectId")
    parser.add_argument("--older-than-hours", type=float, default=24.0, help="Only prune items older than N hours (default: 24)")
    parser.add_argument("--apply", action="store_true", help="Delete matched items (default is dry-run)")
    parser.add_argument("--format", choices=["json", "markdown"], default="json")
    args = parser.parse_args()

    report = prune_state_root(
        state_dir=args.state_dir,
        project_id=args.project_id,
        older_than_hours=args.older_than_hours,
        apply=args.apply,
    )
    print(format_markdown(report) if args.format == "markdown" else json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
