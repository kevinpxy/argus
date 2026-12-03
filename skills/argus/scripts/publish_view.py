#!/usr/bin/env python3
"""把 run 中给人看的产物同步到产物视图：<视图根>/<方案>/ 放评审版用例，<方案>/<端>/ 放该端最近一次全量执行的结果。

视图只是副本，可随时删除重建；run 目录保持原样。同一 run 重复同步结果相同。只执行部分用例的 run（缺陷回归、定向执行）
写入 回归/<北京时间>-<runId前8位>/，外层全量结果保持不动；同一端有更新的全量 run 时，旧全量结果移入 历史/，
比当前更旧的全量 run 直接写入历史。
"""
import json
import re
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "setup-argus/scripts"))
import run_layout  # noqa: E402

CASE_TABLES = {".xlsx", ".xmind", ".csv"}
DELIVERABLES = {".xlsx", ".csv", ".md"}
UNPASSED = {"failed", "error", "flaky", "blocked"}
NOT_RUN = {"skipped", "cancelled", "not_run", "notrun"}
EXCLUDED_STATUSES = {"not_run", "notrun"}
CONCRETE_PLATFORMS = {"android", "ios", "web", "api"}
MOBILE_OS = {"android", "ios"}
REGRESSION_MODES = {"regression", "partial"}
REGRESSION_ENTRIES = {"regression", "display-regression"}
DISPLAY_REGRESSION_SKIP = "展示回归，预期来自缺陷说明"
PRD_VERSION = re.compile(r"^V\d", re.IGNORECASE)
BEIJING = timezone(timedelta(hours=8))
MARKER = ".run.json"
HISTORY = "历史"
REGRESSION = "回归"
FAILURES = "失败证据"
KEEP = {HISTORY, REGRESSION, MARKER}


def load(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def slug(name):
    return re.sub(r"[^\w.-]+", "-", str(name or ""), flags=re.UNICODE).strip("-._")[:80]


def copy(source, target):
    if source.is_symlink() or not source.exists():
        return None
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.is_dir():
        shutil.copytree(source, target, symlinks=True, dirs_exist_ok=True)
    else:
        shutil.copy2(source, target)
    return target


def files(directory, suffixes):
    if not directory.is_dir():
        return []
    return sorted(p for p in directory.iterdir() if p.is_file() and not p.is_symlink() and p.suffix in suffixes)


def platform_of(manifest, run_dir=None):
    workflow = (manifest.get("scope") or {}).get("workflow") or {}
    device = str(workflow.get("device") or "").strip().lower()
    if device:
        return device
    target = manifest.get("target") or {}
    target_plat = str(target.get("platform") or "").strip().lower()
    if target_plat in CONCRETE_PLATFORMS:
        return target_plat
    if run_dir is not None:
        run_dir = Path(run_dir)
        probe_targets = load(run_layout.path(run_dir, "probe")).get("targets") or []
        by_device = {
            str(t["deviceId"]): str(t.get("platform") or "").strip().lower()
            for t in probe_targets
            if isinstance(t, dict) and t.get("deviceId")
            and str(t.get("platform") or "").strip().lower() in MOBILE_OS
        }
        raw_runs = load(run_layout.path(run_dir, "appiumResults")).get("runs") or []
        used = {str(r["device"]) for r in raw_runs if isinstance(r, dict) and r.get("device")}
        if not used and target.get("deviceId"):
            used = {str(target["deviceId"])}
        matched = {by_device[d] for d in used if d in by_device}
        if len(matched) == 1:
            return next(iter(matched))
        sessions = run_layout.path(run_dir, "sessions")
        if sessions.is_dir():
            seen = {
                str((load(p).get("capabilities") or {}).get("platformName") or "").strip().lower()
                for p in files(sessions, {".json"})
            } & MOBILE_OS
            if len(seen) == 1:
                return next(iter(seen))
        ready = {
            str(t.get("platform") or "").strip().lower()
            for t in probe_targets
            if isinstance(t, dict) and t.get("status") == "READY"
        } & MOBILE_OS
        if len(ready) == 1:
            return next(iter(ready))
    wf_plat = str(workflow.get("platform") or "").strip().lower()
    if wf_plat in CONCRETE_PLATFORMS:
        return wf_plat
    return (manifest.get("platforms") or [None])[0]


def beijing(created_at):
    try:
        moment = datetime.fromisoformat(str(created_at).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).astimezone(BEIJING)


def case_name(table):
    """评审版用例统一命名，保留版本号：品牌查重 APP用例(V1.1).xlsx → 用例-评审版(V1.1).xlsx。"""
    version = re.search(r"\((V[^)]*)\)", table.stem)
    return f"用例-评审版{f'({version.group(1)})' if version else ''}{table.suffix}"


def type_name(path):
    """去掉交付命名的 YYYYMMDD-功能名- 前缀：20261201-品牌查重-测试报告.xlsx → 测试报告.xlsx。"""
    match = re.match(r"^\d{8}-.+-([^-]+)$", path.stem)
    return f"{match.group(1)}{path.suffix}" if match else path.name


def deliverables(run_dir):
    """{视图文件名: 源文件}；执行结果表只取一份，优先命名副本，没有时用 run 的 results.*。"""
    items = {}
    folders = dict.fromkeys([run_dir, run_layout.path(run_dir, "delivery"), run_layout.path(run_dir, "report").parent])
    for path in (path for folder in folders for path in files(folder, DELIVERABLES)):
        if path.name != "doctor.md" and path.stem != "results":
            items[type_name(path)] = path
    if not any(name.startswith("执行结果.") for name in items):
        for path in files(run_layout.path(run_dir, "resultTable", ext="").parent, CASE_TABLES):
            if path.stem == "results":
                items[f"执行结果{path.suffix}"] = path
    return items


def summary(results):
    statuses = [str(item.get("status") or "") for item in results]
    if not statuses:
        return {}
    return {"total": len(statuses), "executed": sum(s not in NOT_RUN for s in statuses),
            "passed": statuses.count("passed"), "unpassed": sum(s in UNPASSED for s in statuses)}


def explicit_scope_mode(manifest):
    scope = (manifest or {}).get("scope") or {}
    workflow = scope.get("workflow") or {}
    mode = str(workflow.get("mode") or scope.get("mode") or "").strip().lower()
    if mode in REGRESSION_MODES:
        return "regression"
    if mode == "full":
        return "full"
    entry = str(workflow.get("entry") or "").strip().lower()
    if entry in REGRESSION_ENTRIES or bool((manifest or {}).get("regression")):
        return "regression"
    return None


def is_display_regression(cases_doc):
    skipped = str(((cases_doc or {}).get("codeSurvey") or {}).get("skipped") or "")
    return DISPLAY_REGRESSION_SKIP in skipped


def case_ids_of(doc):
    cases = (doc or {}).get("cases") or []
    return {str(c["id"]) for c in cases if isinstance(c, dict) and c.get("id")}


def safe_sibling(run_dir, name):
    name = str(name or "").strip()
    if not name or name in {".", ".."} or "/" in name or "\\" in name or "\x00" in name:
        return None
    runs_root = Path(run_dir).resolve().parent
    candidate = runs_root / name
    if candidate.is_symlink() or not candidate.is_dir():
        return None
    resolved = candidate.resolve()
    if resolved.parent != runs_root or resolved == Path(run_dir).resolve():
        return None
    return resolved


def suite_baseline(run_dir):
    """同方案下已确立的全量用例基线（排除自身与回归 run）；用于识别单条/子集回归。"""
    resolved = Path(run_dir).resolve()
    runs_root = resolved.parent
    if runs_root.name != "runs" or not runs_root.is_dir():
        return set(), ""
    best = None
    for other in runs_root.iterdir():
        if other.is_symlink() or not other.is_dir() or other.resolve() == resolved:
            continue
        other_doc = load(other / "cases" / "cases.json")
        other_ids = case_ids_of(other_doc)
        if not other_ids:
            continue
        other_manifest = load(other / "manifest.json")
        if explicit_scope_mode(other_manifest) == "regression" or is_display_regression(other_doc):
            continue
        gates = other_manifest.get("gates") or {}
        established = (
            (gates.get("design") or {}).get("status") == "PASSED"
            or (gates.get("humanCaseReview") or {}).get("status") == "PASSED"
            or (other / "results.json").is_file()
            or run_layout.path(other, "report").is_file()
        )
        rank = (established, len(other_ids), str(other_manifest.get("createdAt") or ""))
        if best is None or rank > best[0]:
            best = (rank, other_ids, str(other_doc.get("version") or "").strip())
    return (best[1], best[2]) if best else (set(), "")


def is_newer_full_version(current_version, baseline_version):
    cur = str(current_version or "").strip()
    base = str(baseline_version or "").strip()
    return bool(PRD_VERSION.match(cur)) and cur.casefold() != base.casefold()


def is_regression_run(run_dir, manifest, cases_doc):
    """判定该 run 本身是否为回归/子集任务（即便尚未生成 results.json）。"""
    mode = explicit_scope_mode(manifest)
    if mode == "regression" or is_display_regression(cases_doc):
        return True
    if mode == "full":
        return False
    own_ids = case_ids_of(cases_doc)
    reused_from = ((manifest or {}).get("source") or {}).get("reusedFrom")
    parent = safe_sibling(run_dir, reused_from) if reused_from else None
    if parent is not None:
        parent_ids = case_ids_of(load(parent / "cases" / "cases.json"))
        if parent_ids and own_ids and not parent_ids <= own_ids:
            return True
    base_ids, base_version = suite_baseline(run_dir)
    if base_ids and own_ids and len(own_ids) < len(base_ids):
        if not is_newer_full_version((cases_doc or {}).get("version"), base_version):
            return True
    return False


def is_partial(run_dir, results, manifest=None, cases_doc=None):
    """回归任务，或执行结果未覆盖本 run / 复用来源全部用例时视为部分执行。"""
    manifest = load(run_dir / "manifest.json") if manifest is None else manifest
    cases_doc = load(run_dir / "cases" / "cases.json") if cases_doc is None else cases_doc
    if is_regression_run(run_dir, manifest, cases_doc):
        return True
    if not results:
        return False
    executed = {
        str(item.get("caseId"))
        for item in results
        if isinstance(item, dict) and item.get("caseId")
        and str(item.get("status") or "").strip().lower() not in EXCLUDED_STATUSES
    }
    own_ids = case_ids_of(cases_doc)
    if own_ids and not own_ids <= executed:
        return True
    reused_from = ((manifest or {}).get("source") or {}).get("reusedFrom")
    parent = safe_sibling(run_dir, reused_from) if reused_from else None
    if parent is not None:
        parent_ids = case_ids_of(load(parent / "cases" / "cases.json"))
        if parent_ids and not parent_ids <= executed:
            return True
    return False


def archive(platform_dir, label):
    """把端目录当前内容（文件与失败证据）移到 历史/<label>/。"""
    target = platform_dir / HISTORY / label
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    for item in platform_dir.iterdir():
        if item.name not in KEEP:
            shutil.move(str(item), target / item.name)


def write_platform(target, run_dir, items, results):
    written = [copy(source, target / name) for name, source in items.items()]
    for item in results:
        case_id = str(item.get("caseId") or "")
        if item.get("status") not in UNPASSED or not slug(case_id):
            continue
        evidence = target / FAILURES / slug(case_id)
        written.append(copy(run_layout.path(run_dir, "caseEvidence", case=case_id), evidence))
        if isinstance(item.get("diagnosisRef"), str):
            written.append(copy(run_dir / item["diagnosisRef"], evidence / Path(item["diagnosisRef"]).name))
    return written


def legacy_view_root(project_dir):
    """旧 run 的快照没有 viewRoot：沿用同项目最新快照记录的位置，都没有时用 projectDir/view。"""
    snapshots = sorted((path for name in run_layout.FILES["config"]
                        for path in Path(project_dir).glob(f"suites/*/runs/*/{name}")),
                       key=lambda path: path.stat().st_mtime, reverse=True)
    recorded = (load(path).get("sources", {}).get("viewRoot") for path in snapshots)
    return next((root for root in recorded if root), None) or Path(project_dir) / "view"


def publish(run_dir, view_root=None):
    """view_root 缺省取快照 sources.viewRoot；迁移来的旧 run 没有该字段时见 legacy_view_root。"""
    run_dir = Path(run_dir).resolve()
    sources = load(run_layout.path(run_dir, "config")).get("sources") or {}
    manifest = load(run_dir / "manifest.json")
    in_suite = run_dir.parent.name == "runs" and run_dir.parents[2].name == "suites"
    suite = sources.get("suite") or (run_dir.parents[1].name if in_suite else None)
    view_root = view_root or sources.get("viewRoot") or (in_suite and sources.get("projectDir") and
                                                         legacy_view_root(sources["projectDir"]))
    if not suite or not view_root:
        return None
    view_root = Path(view_root)
    suite_dir = view_root / suite
    written = []

    if view_root.name == ".argus":
        view_root.mkdir(parents=True, exist_ok=True)
        (view_root / ".gitignore").write_text("*\n", encoding="utf-8")

    cases_doc = load(run_dir / "cases" / "cases.json")
    results = load(run_dir / "results.json")
    results = (results if isinstance(results, list) else results.get("results")) or []
    partial = is_partial(run_dir, results, manifest, cases_doc)

    if not partial:
        for table in files(run_dir / "cases", CASE_TABLES):
            if table.stem != "results":
                for stale in files(suite_dir, {table.suffix}):
                    if stale.name.startswith("用例-评审版") and stale.name != case_name(table):
                        stale.unlink()
                written.append(copy(table, suite_dir / case_name(table)))

    platform = platform_of(manifest, run_dir)
    items = deliverables(run_dir)
    # 执行结果、报告和失败证据都以 results.json 为准；没有执行事实时只同步用例表。
    if platform and results:
        platform_dir = suite_dir / platform
        moment = beijing(manifest.get("createdAt"))
        current = {"runId": run_dir.name, "createdAt": moment.isoformat() if moment else "",
                   "label": f"{moment.strftime('%Y%m%d-%H%M') if moment else 'unknown'}-{run_dir.name[:8]}",
                   **summary(results)}
        previous = load(platform_dir / MARKER)
        if partial:
            target = platform_dir / REGRESSION / current["label"]
            shutil.rmtree(target, ignore_errors=True)
            written += write_platform(target, run_dir, items, results)
        elif previous and previous.get("runId") != current["runId"] and \
                previous.get("createdAt", "") > current["createdAt"]:
            target = platform_dir / HISTORY / current["label"]
            shutil.rmtree(target, ignore_errors=True)
            written += write_platform(target, run_dir, items, results)
        else:
            if previous and previous.get("runId") != current["runId"]:
                archive(platform_dir, previous.get("label") or "unknown")
            else:
                for item in platform_dir.iterdir() if platform_dir.is_dir() else []:
                    if item.name not in KEEP:
                        shutil.rmtree(item) if item.is_dir() else item.unlink()
            written += write_platform(platform_dir, run_dir, items, results)
            (platform_dir / MARKER).write_text(json.dumps(current, ensure_ascii=False), encoding="utf-8")

    written = [p for p in written if p]
    if not written:
        return None
    write_index(view_root)
    return suite_dir


def platform_line(suite, platform):
    marker = load(platform / MARKER)
    reports = [f"[{f.name}](<{suite.name}/{platform.name}/{f.name}>)" for f in files(platform, DELIVERABLES)]
    moment = marker.get("createdAt", "")[:16].replace("T", " ")
    head = f"最近全量执行 {moment}（{marker.get('runId', '')[:8]}）" if moment else "暂无全量执行"
    if marker.get("total"):
        head += (f"，已执行 {marker['executed']}/{marker['total']}，通过 {marker['passed']}，"
                 f"未通过 {marker['unpassed']}")
    failures = platform / FAILURES
    count = len([p for p in failures.iterdir() if p.is_dir()]) if failures.is_dir() else 0
    history = platform / HISTORY
    older = len([p for p in history.iterdir() if p.is_dir()]) if history.is_dir() else 0
    regression = platform / REGRESSION
    rounds = sorted(p.name for p in regression.iterdir() if p.is_dir()) if regression.is_dir() else []
    return (f"- {platform.name}：{head}。{'、'.join(reports) or '暂无报告'}；失败证据 {count} 条"
            + (f"；回归 {len(rounds)} 次，最近 [{rounds[-1]}](<{suite.name}/{platform.name}/{REGRESSION}/{rounds[-1]}>)"
               if rounds else "")
            + (f"；历史 {older} 次" if older else ""))


def write_index(view_root):
    now = datetime.now(BEIJING).strftime("%Y-%m-%d %H:%M")
    lines = ["# 测试产物", "", f"更新于 {now}（北京时间）。本目录是副本，删除后可重新生成。", ""]
    for suite in sorted(p for p in view_root.iterdir() if p.is_dir()):
        lines += [f"## {suite.name}", ""]
        lines += [f"- 用例：[{t.name}](<{suite.name}/{t.name}>)" for t in files(suite, CASE_TABLES)]
        lines += [platform_line(suite, p) for p in sorted(p for p in suite.iterdir() if p.is_dir())]
        lines.append("")
    (view_root / "README.md").write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: publish_view.py <runDir>", file=sys.stderr)
        raise SystemExit(1)
    target = publish(sys.argv[1])
    print(json.dumps({"status": "PUBLISHED" if target else "NOTHING_TO_PUBLISH", "view": str(target or "")},
                     ensure_ascii=False))
