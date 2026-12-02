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

CASE_TABLES = {".xlsx", ".xmind", ".csv"}
DELIVERABLES = {".xlsx", ".csv", ".md"}
UNPASSED = {"failed", "error", "flaky", "blocked"}
NOT_RUN = {"skipped", "cancelled", "not_run", "notrun"}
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


def platform_of(manifest):
    workflow = (manifest.get("scope") or {}).get("workflow") or {}
    return workflow.get("device") or (manifest.get("platforms") or [None])[0]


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
    """{视图文件名: 源文件}；执行结果表只取一份，优先命名副本，没有时用 cases/results.*。"""
    items = {}
    for path in [*files(run_dir, DELIVERABLES), *files(run_dir / "delivery", DELIVERABLES)]:
        if path.name != "doctor.md":
            items[type_name(path)] = path
    if not any(name.startswith("执行结果.") for name in items):
        for path in files(run_dir / "cases", CASE_TABLES):
            if path.stem == "results":
                items[f"执行结果{path.suffix}"] = path
    return items


def summary(results):
    statuses = [str(item.get("status") or "") for item in results]
    if not statuses:
        return {}
    return {"total": len(statuses), "executed": sum(s not in NOT_RUN for s in statuses),
            "passed": statuses.count("passed"), "unpassed": sum(s in UNPASSED for s in statuses)}


def is_partial(run_dir, results):
    """执行结果没覆盖 cases.json 全部用例时视为部分执行；缺少任一方时按全量处理。"""
    cases = load(run_dir / "cases" / "cases.json").get("cases") or []
    case_ids = {str(c["id"]) for c in cases if isinstance(c, dict) and c.get("id")}
    executed = {str(item.get("caseId")) for item in results}
    return bool(results and case_ids) and not case_ids <= executed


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
        written.append(copy(run_dir / "evidence" / "cases" / case_id, evidence))
        if isinstance(item.get("diagnosisRef"), str):
            written.append(copy(run_dir / item["diagnosisRef"], evidence / Path(item["diagnosisRef"]).name))
    return written


def publish(run_dir, view_root=None):
    """view_root 缺省取快照 sources.viewRoot；迁移来的旧 run 没有该字段时用 projectDir/view。"""
    run_dir = Path(run_dir).resolve()
    sources = load(run_dir / "argus-model.json").get("sources") or {}
    manifest = load(run_dir / "manifest.json")
    in_suite = run_dir.parent.name == "runs" and run_dir.parents[2].name == "suites"
    suite = sources.get("suite") or (run_dir.parents[1].name if in_suite else None)
    view_root = view_root or sources.get("viewRoot") or (in_suite and sources.get("projectDir") and
                                                         Path(sources["projectDir"]) / "view")
    if not suite or not view_root:
        return None
    view_root = Path(view_root)
    suite_dir = view_root / suite
    written = []

    if view_root.name == ".argus":
        view_root.mkdir(parents=True, exist_ok=True)
        (view_root / ".gitignore").write_text("*\n", encoding="utf-8")

    for table in files(run_dir / "cases", CASE_TABLES):
        if table.stem != "results":
            for stale in files(suite_dir, {table.suffix}):
                if stale.name.startswith("用例-评审版") and stale.name != case_name(table):
                    stale.unlink()
            written.append(copy(table, suite_dir / case_name(table)))

    platform = platform_of(manifest)
    results = load(run_dir / "results.json").get("results") or []
    items = deliverables(run_dir)
    if platform and (items or results):
        platform_dir = suite_dir / platform
        moment = beijing(manifest.get("createdAt"))
        current = {"runId": run_dir.name, "createdAt": moment.isoformat() if moment else "",
                   "label": f"{moment.strftime('%Y%m%d-%H%M') if moment else 'unknown'}-{run_dir.name[:8]}",
                   **summary(results)}
        previous = load(platform_dir / MARKER)
        if is_partial(run_dir, results):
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
