"""Argus 项目工作区布局：run 按用例方案归组在 suites/<方案>/runs/<runId>，旧版 runs/<runId> 只读兼容。"""
import re
from pathlib import Path

from config_schema import ConfigError

SUITES = "suites"
LEGACY_RUNS = "runs"
VIEW_DIR = ".argus"
# projectDir 根目录只允许这些条目；其他条目由 ensure-run 报告为 strayEntries，不自动删除。
PROJECT_ENTRIES = {".project-id", ".prune.lock", ".DS_Store", ".sessions", SUITES, LEGACY_RUNS, "tables", "view",
                   "packages", "web-private.json", "mobile-private.json", "mysql-private.json",
                   "performance-private.json", "security-private.json",
                   "mysql-verification.json", "setup-answers.json"}


def suite_slug(name):
    slug = re.sub(r"[^\w.-]+", "-", str(name or ""), flags=re.UNICODE).strip("-._")[:80]
    if not slug:
        raise ConfigError("suite name is required for a new run")
    return slug


def suite_runs(project_dir, suite):
    return Path(project_dir) / SUITES / suite_slug(suite) / "runs"


def run_dirs(project_dir):
    """所有 run 目录（方案下与旧版平铺），不跟随符号链接。"""
    project_dir = Path(project_dir)
    parents = [project_dir / LEGACY_RUNS]
    suites = project_dir / SUITES
    if suites.is_dir() and not suites.is_symlink():
        parents += [s / "runs" for s in sorted(suites.iterdir()) if s.is_dir() and not s.is_symlink()]
    for parent in parents:
        if parent.is_dir() and not parent.is_symlink():
            yield from (r for r in sorted(parent.iterdir()) if r.name != ".DS_Store")


def find_run(project_dir, run_id):
    for run_dir in run_dirs(project_dir):
        if run_dir.name == run_id and run_dir.is_dir() and not run_dir.is_symlink():
            return run_dir
    return None


def is_run_location(project_dir, run_dir):
    """run 目录必须是 projectDir/runs/<id> 或 projectDir/suites/<方案>/runs/<id>。"""
    project_dir, parent = Path(project_dir).resolve(), Path(run_dir).resolve().parent
    return parent == project_dir / LEGACY_RUNS or (
        parent.name == "runs" and parent.parent.parent == project_dir / SUITES)


def stray_entries(project_dir):
    project_dir = Path(project_dir)
    if not project_dir.is_dir():
        return []
    return sorted(p.name for p in project_dir.iterdir()
                  if p.name not in PROJECT_ENTRIES and not p.name.endswith(".lock"))


def can_hold_view(project):
    """当前会话目录能否放产物视图 .argus/：家目录和文件系统根不算项目，其余目录（含非 Git）都可以。"""
    project = Path(project).resolve()
    return project not in {Path.home().resolve(), Path(project.anchor)}
