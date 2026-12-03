#!/usr/bin/env python3
"""把旧版平铺的 projectDir/runs/<runId> 按用例方案移到 suites/<方案>/runs/<runId>。

默认只预览；--apply 才移动。方案名取 cases/cases.json 的 feature，同一复用链（manifest.source.reusedFrom）
上的 run 跟随链头放进同一方案，保证复用仍是同目录兄弟。其他旧目录（deliverables、artifacts 等）只列出不动。
"""
import argparse
import fcntl
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "argus" / "scripts"))
from config_schema import ConfigError
from layout import LEGACY_RUNS, stray_entries, suite_runs, suite_slug
from publish_view import publish


def load(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def plan(project_dir):
    legacy = project_dir / LEGACY_RUNS
    runs = {r.name: r for r in sorted(legacy.iterdir()) if r.is_dir() and not r.is_symlink()} if legacy.is_dir() else {}
    parent = {name: (load(run / "manifest.json").get("source") or {}).get("reusedFrom") for name, run in runs.items()}

    def head(name, seen=()):
        source = parent.get(name)
        return head(source, (*seen, name)) if source in runs and source not in seen else name

    def suite_of(name):
        try:
            return suite_slug(load(runs[name] / "cases" / "cases.json").get("feature"))
        except ConfigError:
            return "未归类"

    return [{"runId": name, "suite": suite_of(head(name))} for name in runs]


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("project_dir", type=Path, help="产物根下的 projects/<projectId>")
    parser.add_argument("--apply", action="store_true", help="执行移动；缺省只预览")
    parser.add_argument("--view-root", type=Path, help="迁移后同步产物视图的位置，如 <项目>/.argus；缺省 projectDir/view")
    args = parser.parse_args()
    project_dir = args.project_dir.expanduser().resolve()
    if not project_dir.is_dir():
        parser.error("project directory not found")
    moves = plan(project_dir)
    if args.apply:
        with (project_dir / ".prune.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            for move in moves:
                target = suite_runs(project_dir, move["suite"]) / move["runId"]
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                (project_dir / LEGACY_RUNS / move["runId"]).rename(target)
                move["view"] = str(publish(target, args.view_root) or "")
            legacy = project_dir / LEGACY_RUNS
            if legacy.is_dir() and not any(p.name != ".DS_Store" for p in legacy.iterdir()):
                (legacy / ".DS_Store").unlink(missing_ok=True)
                legacy.rmdir()
    print(json.dumps({"status": "MIGRATED" if args.apply else "PLAN", "moves": moves,
                      "strayEntries": stray_entries(project_dir)}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
