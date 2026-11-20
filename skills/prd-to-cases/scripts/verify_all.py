#!/usr/bin/env python3
"""Run the delivery checks in one process.

  verify_all.py <runDir> --draft [--source-id ID]
      Before the generation plan is frozen.

  verify_all.py <runDir> --cases [--baseline DIR]
      After cases are merged, before review slices are dispatched.

  verify_all.py <runDir> [--round 1] [--feature NAME] [--source-id ID] [--baseline DIR]
      After the workbook is rendered. --feature adds the publish precheck
      and does not publish.

Exit 0 when every section is clean, otherwise 2. The three case gates are the
same functions coverage_check, assertion_check and notes_check already use.
"""
import argparse
import hashlib
import io
import json
import re
import sys
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

VERSION_REASONS = {
    "unparseable": "版本历史无法解析",
    "ambiguous": "版本历史不唯一",
    "mismatch": "记录版本与文档不一致",
    "hash": "需求文档快照哈希不一致",
    "bad-ref": "sourceRef 不是 run://",
    "binary": "需求快照无法提取文本，无法读取版本历史",
    "missing-file": "sourceRef 指向的快照不存在",
    "no-hash": "需求快照缺少 sourceHash",
    "error": "无法读取影响分析",
}


def read_json(path):
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def section(gaps):
    return {"status": "PASSED" if not gaps else "BLOCKED", "gaps": gaps}


def case_gates(run, baseline, previous=None, *, for_review=False, latest_approved=False):
    from assertion_check import check as assertion_check
    from coverage_check import check as coverage_check
    from notes_check import check as notes_check

    sections = {}
    for name, call in (
        ("coverage", lambda: coverage_check(run, previous, for_review=for_review,
                                            latest_approved=latest_approved)),
        ("assertion", lambda: assertion_check(run)),
        ("notes", lambda: notes_check(run, baseline)),
    ):
        captured = io.StringIO()
        try:
            with redirect_stdout(captured):
                result = call()
            sections[name] = section(list(result.get("gaps") or []))
            if name == "coverage" and for_review:
                sections[name]["warnings"] = result.get("warnings") or []
                sections[name]["coverage"] = result.get("coverage") or {}
                if result.get("historyDiff") is not None:
                    sections[name]["historyDiff"] = result["historyDiff"]
        except SystemExit:
            text = captured.getvalue().strip() or f"{name} 未完成"
            sections[name] = section([text])
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            sections[name] = section([str(exc)])
    return sections


def missing_scenario_ac_gaps(acs, scenarios):
    """Return a blocking gap message when acs.json entries are absent from scenarios.json."""
    if not isinstance(acs, list) or not isinstance(scenarios, list):
        return []
    covered_acs = {
        aid
        for row in scenarios
        if isinstance(row, dict)
        for aid in (row.get("acIds") or [])
    }
    missing_acs = [
        row.get("acId")
        for row in acs
        if isinstance(row, dict) and row.get("acId") and row.get("acId") not in covered_acs
    ]
    return [f"以下验收标准尚未落到任何场景：{missing_acs}"] if missing_acs else []


def pre_presentation_gaps(run, cases=None):
    """汇总进入评审表分片前必须通过的门禁缺口。"""
    from coverage_check import scenario_granularity_gaps
    from decision_table import TABLE, blocking, load

    gaps = []
    acs = read_json(run / "cases/acs.json")
    scenarios = read_json(run / "cases/scenarios.json")
    table = read_json(run / TABLE)
    if cases is None:
        raw_cases = read_json(run / "cases/cases.json")
        cases = raw_cases.get("cases") if isinstance(raw_cases, dict) else raw_cases

    if isinstance(table, dict) and table and not (run / "cases/coverage-matrix.json").is_file():
        gaps.append("缺少 cases/coverage-matrix.json（请先运行 decision_table.py expand 展开覆盖矩阵）")

    if (
        isinstance(acs, list)
        and isinstance(scenarios, list)
        and (run / "cases/impact-analysis.json").is_file()
        and (run / "cases/coverage-matrix.json").is_file()
    ):
        sections = case_gates(run, None, for_review=True)
        for name, sec in sections.items():
            for gap in sec.get("gaps") or []:
                gaps.append(f"{name}: {gap}")
        return gaps

    if isinstance(scenarios, list):
        gaps.extend(scenario_granularity_gaps(scenarios, cases if isinstance(cases, list) else None))
        gaps.extend(missing_scenario_ac_gaps(acs, scenarios))
    if isinstance(table, dict) and table.get("dimensions"):
        try:
            gaps.extend(blocking(load(run, TABLE), run))
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            gaps.append(str(exc))
    return gaps


_EXPLICIT_AC_RE = re.compile(r'(?:^|\|\s*|\t)\s*(AC-[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)+)\b', re.MULTILINE)


def explicit_prd_acs(run):
    """Extract explicit AC IDs (e.g. AC-6.1-01) from frozen PRD text snapshots."""
    candidates = []
    sources_dir = run / "cases/sources"
    if sources_dir.is_dir():
        candidates.extend(sorted(sources_dir.glob("prd*.md")))
        candidates.extend(sorted(sources_dir.glob("prd*.txt")))
    collection_dir = run / "cases/source-collection"
    if collection_dir.is_dir():
        candidates.extend(sorted(collection_dir.glob("*/normalized.txt")))
    found = []
    seen = set()
    for path in candidates:
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for ac_id in _EXPLICIT_AC_RE.findall(text):
            if ac_id not in seen:
                seen.add(ac_id)
                found.append(ac_id)
    return found


def draft_gaps(run, source_id):
    from coverage_check import scenario_granularity_gaps
    from decision_table import TABLE, blocking, load
    from merge_impact_candidates import evidence_errors
    from publish_review import version_status

    gaps = []
    impact = read_json(run / "cases/impact-analysis.json")
    units = []
    standalone = read_json(run / "cases/sources/units.json")
    if isinstance(standalone, list):
        units.extend(standalone)
    if isinstance(impact, dict):
        units.extend(impact.get("sourceUnits") or [])
    if not units:
        gaps.append("还没有来源单元")
    for unit in units:
        if not isinstance(unit, dict):
            gaps.append("来源单元不是对象")
            continue
        for issue in evidence_errors(unit.get("evidenceRef")):
            gaps.append(f"{unit.get('unitId')}: {issue}")
    acs = read_json(run / "cases/acs.json")
    catalog = {row.get("acId") for row in acs} if isinstance(acs, list) else set()
    if not catalog:
        gaps.append("缺少 cases/acs.json，义务还不能写 acIds")
    else:
        missing_explicit = [aid for aid in explicit_prd_acs(run) if aid not in catalog]
        if missing_explicit:
            gaps.append(f"PRD 原文显式 AC 尚未全部写入 cases/acs.json（漏抽 {len(missing_explicit)} 条）：{missing_explicit}")
    for duty in (impact or {}).get("obligations") or []:
        if not isinstance(duty, dict):
            continue
        label = duty.get("obligationId") or "<no-id>"
        ac_ids = duty.get("acIds") or []
        clarifying = (duty.get("reviewStatus") == "needs_clarification"
                      and not str(duty.get("expected") or "").strip())
        if catalog and not clarifying and not ac_ids:
            gaps.append(f"{label}: 义务要当场写 acIds")
        unknown = [item for item in ac_ids if item not in catalog]
        if unknown:
            gaps.append(f"{label}: acIds 不在验收条件里：{unknown}")
    scenarios = read_json(run / "cases/scenarios.json")
    if isinstance(scenarios, list):
        gaps.extend(scenario_granularity_gaps(scenarios))
        gaps.extend(missing_scenario_ac_gaps(acs, scenarios))
    try:
        table = load(run, TABLE)
        gaps.extend(blocking(table, run))
        if isinstance(scenarios, list) and isinstance(table, dict):
            covered_sids = {
                sid
                for row in (table.get("rows") or [])
                if isinstance(row, dict) and (row.get("status") or row.get("disposition")) == "covered"
                for sid in (row.get("scenarios") or [])
                if isinstance(sid, str) and sid
            }
            p0_missing = [
                row.get("scenarioId")
                for row in scenarios
                if isinstance(row, dict)
                and row.get("priority") == "P0"
                and row.get("scenarioId")
                and row.get("scenarioId") not in covered_sids
            ]
            if p0_missing:
                gaps.append(
                    f"P0 场景未进入决策表 covered 行：{p0_missing}；"
                    "P0 不参与等价类抽样，冻结前必须先在决策表覆盖"
                )
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        gaps.append(str(exc))
    try:
        status = version_status(run, source_id)
        if status.get("reason") in VERSION_REASONS:
            gaps.append(VERSION_REASONS[status["reason"]])
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        gaps.append("版本：" + str(exc))
    return gaps


def workbook_issues(path):
    from openpyxl import load_workbook
    from render_review_table import HEAD_MAIN, HEAD_NOTES, RESULTS

    book = load_workbook(path)
    issues = []
    if "用例主表" not in book.sheetnames:
        return ["缺少工作表「用例主表」"]
    sheet = book["用例主表"]
    headers = [cell.value for cell in next(sheet.iter_rows(min_row=1, max_row=1, max_col=6))]
    if headers != HEAD_MAIN:
        issues.append(f"主表表头应为 {HEAD_MAIN}，实际 {headers}")
    expected = '"' + ",".join(RESULTS) + '"'
    formulas = [item.formula1 for item in sheet.data_validations.dataValidation]
    if expected not in formulas:
        issues.append("测试结果下拉与约定选项不一致")
    for row in range(2, (sheet.max_row or 1) + 1):
        if sheet.cell(row, 6).value != "未测试":
            issues.append(f"第 {row} 行测试结果不是「未测试」")
            break
    for row in range(1, (sheet.max_row or 1) + 1):
        height = sheet.row_dimensions[row].height
        if height is not None and height > 409:
            issues.append(f"第 {row} 行行高 {height} 超过 409")
    for merge in sheet.merged_cells.ranges:
        if merge.min_col != 1 or merge.max_col != 1:
            issues.append(f"合并超出分组列：{merge.coord}")
    if "待确认事项" in book.sheetnames:
        notes = book["待确认事项"]
        got = [cell.value for cell in next(notes.iter_rows(min_row=1, max_row=1, max_col=3))]
        if got != HEAD_NOTES:
            issues.append(f"待确认事项表头应为 {HEAD_NOTES}，实际 {got}")
    return issues


def workbook_gaps(run, round_id):
    gaps = []
    paths = [run / "cases/cases.xlsx", run / "cases/presentation" / round_id / "cases.xlsx"]
    for path in paths:
        rel = path.relative_to(run).as_posix()
        if not path.is_file():
            gaps.append("缺少 " + rel)
            continue
        gaps.extend(f"{rel}: {issue}" for issue in workbook_issues(path))
    return gaps


def mapping_gaps(run, round_id):
    from notes_check import formal_blocked, formal_note_visible

    base = run / "cases/presentation" / round_id
    mapping = read_json(base / "mapping.json")
    content = read_json(base / "content.json")
    raw = read_json(run / "cases/cases.json")
    if not isinstance(mapping, dict) or not isinstance(content, dict) or raw is None:
        return ["缺少 mapping.json、content.json 或 cases.json"]
    cases = raw.get("cases") if isinstance(raw, dict) else raw
    by_id = {row.get("caseId"): row for row in cases if isinstance(row, dict)}
    gaps = []
    if formal_blocked(read_json(run / "manifest.json")) and not formal_note_visible(mapping):
        gaps.append('形式化路由 BLOCKED 必须在待确认事项工作表中可见')
    mapped = [row.get("caseId") for row in mapping.get("cases") or []]
    content_ids = [row.get("caseId") for row in content.get("cases") or []]
    if mapped != content_ids:
        gaps.append("mapping 与 content.json 的 caseId 顺序不一致")
    for row in mapping.get("cases") or []:
        case = by_id.get(row.get("caseId"))
        if case is None:
            gaps.append(f"mapping 有未知用例 {row.get('caseId')}")
            continue
        step_ids = [step.get("id") for step in case.get("steps") or []]
        covered = [sid for group in row.get("stepMapping") or [] for sid in group.get("sourceStepIds") or []]
        exempt = set(row.get("stepExemptions") or {})
        if set(covered) | exempt != set(step_ids) or set(covered) & exempt:
            gaps.append(f"{case.get('caseId')} 步骤映射与用例不一致")
        indexes = list(range(len(case.get("assertions") or [])))
        covered_assertions = [item for group in row.get("assertionMapping") or []
                              for item in group.get("sourceIndexes") or []]
        exempt_assertions = set()
        for key in row.get("assertionExemptions") or {}:
            try:
                exempt_assertions.add(int(key))
            except (TypeError, ValueError):
                gaps.append(f"{case.get('caseId')} 断言豁免键不是序号：{key}")
        if set(covered_assertions) | exempt_assertions != set(indexes) or set(covered_assertions) & exempt_assertions:
            gaps.append(f"{case.get('caseId')} 断言映射与用例不一致")
    return gaps


def hash_section(run, round_id):
    from render_review_table import artifact_refs

    missing, mismatch, hashes = [], [], {}
    for ref in artifact_refs(round_id):
        path = run / ref
        if not path.is_file():
            missing.append(ref)
            continue
        hashes[ref] = hashlib.sha256(path.read_bytes()).hexdigest()
    receipt = read_json(run / "cases/presentation" / round_id / "receipt.json") or {}
    recorded = receipt.get("artifactHashes") or {}
    for ref, digest in hashes.items():
        if ref in recorded and recorded[ref] != digest:
            mismatch.append(ref)
    gaps = [f"缺少 {ref}" for ref in missing] + [f"哈希不一致 {ref}" for ref in mismatch]
    return {"status": "PASSED" if not gaps else "BLOCKED", "gaps": gaps, "hashes": hashes}


def emit(report):
    gaps = [f"{name}: {gap}" for name, section in report["sections"].items() for gap in section.get("gaps") or []]
    report["status"] = "PASSED" if not gaps else "BLOCKED"
    report["gaps"] = gaps
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if not gaps else 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--draft", action="store_true")
    parser.add_argument("--cases", action="store_true")
    parser.add_argument("--round", default="1")
    parser.add_argument("--feature")
    parser.add_argument("--source-id")
    parser.add_argument("--baseline", type=Path)
    history = parser.add_mutually_exclusive_group()
    history.add_argument("--previous", help="指定历史评审表 .xlsx，输出评审提示")
    history.add_argument("--latest-approved", action="store_true", help="对比同范围最近一份人工评审通过的表")
    args = parser.parse_args()
    if args.draft and (args.cases or args.feature or args.previous or args.latest_approved):
        parser.error("--draft 仅校验生成前输入，合并后可使用 --cases 和历史对比参数")
    run = args.run.resolve()
    if args.draft:
        draft = draft_gaps(run, args.source_id)
        return emit({"mode": "draft", "sections": {"draft": section(draft)}})
    sections = case_gates(run, args.baseline, args.previous, for_review=True,
                          latest_approved=args.latest_approved)
    if args.cases:
        return emit({"mode": "cases", "sections": sections})
    sections["xlsx"] = section(workbook_gaps(run, args.round))
    sections["mapping"] = section(mapping_gaps(run, args.round))
    sections["hashes"] = hash_section(run, args.round)
    bypass_gaps = []
    if (run / "scripts/build_cases.py").is_file():
        bypass_gaps.append("检测到禁用的批量绕过脚本 scripts/build_cases.py")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "argus/scripts"))
    from phase_gate import verify_design_proof
    bypass_gaps.extend(verify_design_proof(run, read_json(run / "manifest.json")))
    if bypass_gaps:
        sections["gate"] = section(bypass_gaps)
    if args.feature:
        from publish_review import precheck
        try:
            report = precheck(run, args.feature, args.source_id)
            sections["precheck"] = section(list(report.get("issues") or []))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            sections["precheck"] = section([str(exc)])
    return emit({"mode": "delivery", "sections": sections})


if __name__ == "__main__":
    sys.exit(main())
