#!/usr/bin/env python3
"""Write the one business file a generation or review worker reads.

  slice_inputs.py <runDir> --plan <plan.json>

A review plan writes ``slices/<name>/input.md`` next to each planned content.json.
A generation plan writes ``inputs/<taskId>.md`` next to the plan. A generation
task with more than 7 caseIds is refused so the plan is split before it is frozen.
Exploration tasks stay on ``generation.py packet``.
"""
import argparse
import json
import sys
from pathlib import Path

MAX_CASES = 4
CASE_FILES = ("cases.json", "scenarios.json", "acs.json", "impact-analysis.json")


def load_json(path):
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def cases_of(data):
    if isinstance(data, dict):
        data = data.get("cases")
    if not isinstance(data, list):
        raise ValueError("cases.json 必须是用例数组")
    return data


def dump(value):
    return json.dumps(value, ensure_ascii=False, indent=2)


def by_id(rows, key):
    found = {}
    for row in rows or []:
        if isinstance(row, dict) and isinstance(row.get(key), str):
            found[row[key]] = row
    return found


def pick(rows, key, wanted):
    found = by_id(rows, key)
    missing = [item for item in wanted if item not in found]
    if missing:
        raise ValueError(f"计划引用了不存在的 {key}：{missing}")
    return [found[item] for item in wanted]


def slice_records(run, case_ids):
    cases = pick(cases_of(load_json(run / "cases/cases.json")), "caseId", case_ids)
    scenario_ids = []
    for case in cases:
        for scenario_id in case.get("scenarioIds") or []:
            if scenario_id not in scenario_ids:
                scenario_ids.append(scenario_id)
    scenarios = pick(load_json(run / "cases/scenarios.json"), "scenarioId", scenario_ids)
    ac_ids = []
    for scenario in scenarios:
        for ac_id in scenario.get("acIds") or []:
            if ac_id not in ac_ids:
                ac_ids.append(ac_id)
    acs = pick(load_json(run / "cases/acs.json"), "acId", ac_ids) if ac_ids else []
    impact = load_json(run / "cases/impact-analysis.json") or {}
    wanted = set(ac_ids)
    obligations = [row for row in impact.get("obligations") or []
                   if wanted.intersection(row.get("acIds") or [])]
    obligation_ids = {row.get("obligationId") for row in obligations}
    units = [row for row in impact.get("sourceUnits") or []
             if obligation_ids.intersection(row.get("obligationIds") or [])]
    return cases, scenarios, acs, obligations, units


def constraint_block():
    return "\n".join([
        "## 写的时候就定稿",
        "- 按来源复杂度提供足以定位业务规则的证据窗口。",
        "- 义务的 acIds 只从本文件的 AC 清单里选，和义务同一笔写上。预期未明才留空，并标 needs_clarification。",
        "- 预期写清本次操作后如何判断结果，表达方式按业务需要选择。",
        "",
    ])


def business_markdown(title, check, cases, scenarios, acs, obligations, units, existing_groups=None):
    parts = [
        f"# {title}",
        "",
        "只读本文件。不要打开 cases.json、scenarios.json、acs.json、impact-analysis.json、PRD 或仓库。",
        "",
        constraint_block(),
    ]
    if check:
        parts += ["自检命令：", "", "```", check, "```", ""]
    display_cases = (
        [{k: v for k, v in c.items() if k != "review"} if isinstance(c, dict) else c for c in cases]
        if check and cases else cases
    )
    sections = [("本片用例", display_cases), ("场景", scenarios), ("验收条件", acs),
                ("相关义务", obligations), ("来源单元", units)]
    for heading, rows in sections:
        parts += [f"## {heading}", "", "```json", dump(rows), "```", ""]
    if check and cases:
        def review_draft(case):
            review = case.get("review")
            if isinstance(review, dict):
                draft = dict(review)
                if not isinstance(draft.get("group"), str) or not draft["group"].strip():
                    draft["group"] = "填写业务分组"
                return draft
            return {"caseId": case["caseId"], "group": "填写业务分组", "title": "填写业务标题",
                    "fixtures": ["填写当前状态"], "steps": ["填写操作" for _ in case.get("steps", [])],
                    "expected": ["填写预期" for _ in case.get("assertions", [])],
                    "stepSources": [[step["id"]] for step in case.get("steps", [])],
                    "expectedSources": [[i] for i, _ in enumerate(case.get("assertions", []))],
                    "stepExemptions": {}, "assertionExemptions": {}}
        skeleton = {"title": title, "notes": [], "cases": [review_draft(case) for case in cases]}
        group_hint = ""
        if existing_groups:
            group_hint = f"全局已有简短模块分组参考（优先复用一致名称以便纵向合并）：{existing_groups}。"
        parts += ["## 输出映射骨架",
                  f"已有 case.review 可作为初稿参考；必须填写简短的「group（场景名称，2~8 字业务模块大类，如「配置开关」「表单校验」「状态流转」，全表控制在 3~8 个大类以利纵向合并，禁止照抄用例标题或一用例一分组）」。{group_hint}"
                  "核对前置条件、步骤和预期是否足以让测试人员独立执行与判定：前置条件每条编号只写一个原子条件（避免用分号把三四个背景条件挤在同一行）；操作步骤写出具体入口与动作（不用缩写）；预期结果必须明确可判定（严禁出现「确认前不采用……/不以……作通过条件/待确认：……」等逃避断言表述）；涉及链路或记录清单时写出具体链路与独立换行短列表。合并展示行时同步合并 Sources；步骤用字符串ID，断言用从0开始的整数序号。直接写文件，回复只给路径和检查结果。",
                  "```json", dump(skeleton), "```", ""]
    return "\n".join(parts)


def notes_markdown(run, check):
    from notes_check import missing_handoff_refs, missing_source_question_refs
    notes_file = load_json(run / "cases/notes.json") or {"notes": []}
    note_rows = notes_file.get("notes") if isinstance(notes_file, dict) else []
    gaps = load_json(run / "cases/exploration/impact-gaps.json") or {"gaps": []}
    unconsumed_handoffs = missing_handoff_refs(run, note_rows or [])
    unconsumed_questions = missing_source_question_refs(run, note_rows or [])
    parts = [
        "# 待确认事项",
        "",
        "只读本文件。不要打开 impact-analysis.json 或其他用例 JSON。",
        "按同一业务决策主题合并输出（同类 sourceRefs 合并到一条并完整保留 sourceRefs），避免按矩阵行号或原文条次重复拆行；每条保留明确的业务疑问、工作假设说明与备选处理。",
        "",
        constraint_block(),
    ]
    if check:
        parts += ["自检命令：", "", "```", check, "```", ""]
    parts += ["## 待确认事项", "", "```json", dump(notes_file), "```", "",
              "## 已登记缺口", "", "```json", dump(gaps), "```", ""]
    if unconsumed_handoffs:
        parts += ["## 未闭合跨模块探索交接（尚未纳入 notes.json，请合并吸收后保留 sourceRefs）", "", "```json", dump(unconsumed_handoffs), "```", ""]
    if unconsumed_questions:
        parts += ["## 未纳入 notes.json 的来源提取疑问与冲突（请按业务主题合并并保留 sourceRefs）", "", "```json", dump(unconsumed_questions), "```", ""]
    return "\n".join(parts)


def _matching_formal_findings(run, task, acs, scenarios):
    findings_doc = load_json(run / "cases/formal/findings.json")
    if not isinstance(findings_doc, dict):
        return []
    wanted_acs = set(task.get("acIds") or []) | {row.get("acId") for row in acs if isinstance(row, dict)}
    wanted_scns = set(task.get("scenarioIds") or []) | {row.get("scenarioId") for row in scenarios if isinstance(row, dict)}
    wanted_fids = set(task.get("findingIds") or [])
    matched = []
    for row in findings_doc.get("findings") or []:
        if not isinstance(row, dict):
            continue
        f_acs = set(row.get("acIds") or [])
        f_scns = set(row.get("scenarioIds") or [])
        if (
            (row.get("findingId") in wanted_fids)
            or (wanted_acs and (wanted_acs & f_acs))
            or (wanted_scns and (wanted_scns & f_scns))
        ):
            matched.append(row)
    return matched


def _compact_units(units):
    """Trim redundant metadata from sourceUnits while preserving evidenceRef and sourceExcerpt."""
    compact = []
    for row in units or []:
        if not isinstance(row, dict):
            continue
        disp = row.get("disposition")
        if disp == "not_applicable" and not (row.get("obligationIds") or []):
            continue
        item = {}
        for key in ("unitId", "evidenceRef", "obligationIds", "sourceExcerpt"):
            if key in row and row[key] not in (None, ""):
                item[key] = row[key]
        if disp in ("unknown", "out_of_scope"):
            item["disposition"] = disp
            if row.get("reason"):
                item["reason"] = row["reason"]
        compact.append(item or row)
    return compact


def generation_markdown(run, task, cases, scenarios, acs, obligations, units, out_dir=None):
    root = Path(__file__).resolve().parents[1] / "references"
    scripts_dir = Path(__file__).resolve().parent
    gen_dir = Path(out_dir).resolve() if out_dir else (Path(run).resolve() / "cases/generation")
    tid = task["taskId"]
    ac_ids = task.get("acIds") or [row["acId"] for row in acs]
    group = task["group"].strip() if isinstance(task.get("group"), str) and task["group"].strip() else ""
    group_arg = f" --group {group}" if group else " --group <2~8字业务模块大类>"
    tsv_path = gen_dir / f"{tid}.rows.tsv"
    notes_path = gen_dir / f"{tid}.notes.md"
    out_cases_path = gen_dir / tid / "1/cases.json"

    contract = (root / "shared-contract.md").read_text(encoding="utf-8").strip()
    quality = (root / "assertion-quality.md").read_text(encoding="utf-8").strip()
    body = business_markdown(
        f"生成任务 {tid}", "", cases, scenarios, acs, obligations, _compact_units(units))
    formal_findings = _matching_formal_findings(run, task, acs, scenarios)
    if formal_findings:
        body += "\n## 形式化验证反例与交错约束\n\n"
        body += "以下由 TLC 模型检查真实跑出的反例/交错约束：若尚未被已有用例覆盖，必须将逐步操作顺序、交错条件与最终持久化/副作用断言写入本片用例，并在 `evidence` 中引用对应 `formal/<checkId>/counterexample.md`；若已有用例覆盖，请在 `notes.md` 标明复用关系。\n\n"
        body += "```json\n" + dump(formal_findings) + "\n```\n\n"
    pending = "按本文件的场景、验收条件和义务写分配的 caseId，不要加任务以外的用例。"
    if not cases:
        pending = "用例还没写。" + pending
    group_line = (
        f"本任务场景分组（group）：{group}（调用 emit_cases.py 时传 `--group {group}` 或在 TSV 增加 `group` 列，出表可直接走 `--from-cases`）"
        if group
        else "推荐在 TSV 增加 `group` 列或调用 emit_cases.py 时传 `--group <2~8字业务模块大类>`，一次写齐评审文案后出表可直接走 `render_review_table.py --from-cases`。"
    )
    assigned = "\n".join([
        "",
        f"本任务 caseIds：{', '.join(task['caseIds'])}",
        f"本任务 acIds：{', '.join(ac_ids)}",
        group_line,
        pending,
        "",
        "## 一次写对执行契约（禁止读取 scripts/*.py 源码）",
        "",
        "请直接按下方 TSV 格式与命令落盘，**禁止**再读取 `emit_cases.py`、`render_review_table.py`、`generation.py` 等脚本源码；若校验报错，直接按 stderr 提示修改 TSV/notes 后重跑。",
        "",
        "1. 14 列制表符分隔 TSV（首行表头必须完全一致；同一 caseId 仅首行填 `scenarioId..fixtures`，后续步骤行这 6 列留空）：",
        "```tsv",
        "caseId\tscenarioId\ttitle\tpriority\tsuite\tspec\tfixtures\tstepId\tkind\taction\texpected\texemption\tevidence\tassertionEvidence",
        "CASE-01\tSCN-01\t开关默认关闭\tP0\tui\t\t模型已发布|操作人已登录\tCASE-01-S1\tsetup\t打开流程模型更多设置\t\t打开入口无需断言\trun://cases/source-collection/PRD-PDF/normalized.txt:10-12\t",
        "CASE-01\t\t\t\t\t\t\tCASE-01-S2\taction\t查看「允许驳回后继续审批」开关状态\t开关展示且默认处于关闭状态\t\trun://cases/source-collection/PRD-PDF/normalized.txt:10-12\trun://cases/source-collection/PRD-PDF/normalized.txt:10-12",
        "```",
        f"2. 写 `{tsv_path}` 与 `{notes_path}`（无待确认项写 `无`），然后依次执行：",
        "```sh",
        f"mkdir -p {out_cases_path.parent}",
        f"python3 {scripts_dir / 'emit_cases.py'} --tsv {tsv_path} --ac-ids {','.join(ac_ids)}{group_arg} --check",
        f"python3 {scripts_dir / 'emit_cases.py'} --tsv {tsv_path} --ac-ids {','.join(ac_ids)}{group_arg} --out {out_cases_path}",
        f"cp {notes_path} {out_cases_path.parent / 'notes.md'}",
        f"python3 {scripts_dir / 'generation.py'} {gen_dir / 'plan.json'} {gen_dir / 'state.json'} --root {gen_dir} --seal {tid} --gaps '[]'",
        "```",
        "3. 评审文案禁用词（禁止出现在 `title`/`fixtures`/`steps`/`expected` 中）：`待确认`、`确认前不采用`、`不以…作为通过条件`、`申请单号`、`造数标签`、`读回`、`第几条`、`版本号`、`接口`、`请求体`。",
        "",
        "## 共享契约",
        "",
        contract,
        "",
        "## 断言质量",
        "",
        "下面是写法。assertion_check 由主 Agent 在合并后运行，本任务不跑它。",
        "",
        quality,
        "",
    ])
    from render_review_table import REVIEW_LINE_BUDGET
    review = {field: {"width": width, "maxLines": limit}
              for field, (width, limit) in REVIEW_LINE_BUDGET.items()}
    assigned += "## 生成即校验的评审文案\n\n"
    assigned += "title≤2 行，fixtures≤4 行，steps≤5 行，expected≤10 行；按实际列宽换行计算，不接受密度例外。\n"
    assigned += "不得为迎合评审表行数预算而删减 rows.tsv 中的前置条件、验证步骤或断言，也不得把前置条件缩写成短标签。\n"
    assigned += "完整正文自然满足预算且不含禁用词时可沿用 1:1 映射；否则保留完整 rows.tsv，并通过 emit_cases --review 提供合并后的业务评审文案（含非空 group 场景名称）和 stepSources/expectedSources。\n"
    assigned += "TSV 填写提示：scenarioId/title/priority/suite/spec/fixtures 仅在每个 caseId 的首行填写，后续步骤行留空即可，避免重复填写不一致或列数错位。\n"
    assigned += "seal 将重用渲染器检查来源映射、禁用词、行数和密度，并把实际检查结果写入 result.json.reviewChecks。\n\n"
    assigned += "```json\n" + dump({"reviewBudgets": review, "requiredChecks": ["sourceMappings", "forbiddenText", "density"]}) + "\n```\n\n"
    return body + assigned


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return {"path": str(path), "bytes": len(text.encode("utf-8"))}


def review_plan(run, plan, plan_path):
    written = []
    all_cases = cases_of(load_json(run / "cases/cases.json")) if (run / "cases/cases.json").is_file() else []
    existing_groups = []
    for item in all_cases:
        review = item.get("review") if isinstance(item, dict) else None
        g = review.get("group") if isinstance(review, dict) else None
        if isinstance(g, str) and g.strip() and g.strip() != "填写业务分组" and g.strip() not in existing_groups:
            existing_groups.append(g.strip())
    for row in plan.get("slices") or []:
        output = row.get("output")
        if not isinstance(output, str):
            raise ValueError("评审分片缺少 output")
        target = (run / output).parent / "input.md"
        if row.get("kind") == "notes":
            text = notes_markdown(run, row.get("checkCommand") or "")
        else:
            cases, scenarios, acs, obligations, units = slice_records(run, row.get("caseIds") or [])
            text = business_markdown(f"评审分片 {row.get('name')}", row.get("checkCommand") or "",
                                     cases, scenarios, acs, obligations, units,
                                     existing_groups=existing_groups or None)
        written.append(write(target, text))
    if not written:
        raise ValueError("评审计划没有分片")
    return {"kind": "review", "plan": str(plan_path), "files": written}


def generation_plan(run, plan, plan_path):
    tasks = plan.get("tasks") or []
    oversized = [task.get("taskId") for task in tasks
                 if isinstance(task.get("caseIds"), list) and len(task["caseIds"]) > MAX_CASES]
    if oversized:
        raise ValueError(f"生成任务超过 {MAX_CASES} 条，先拆开再冻结计划：{oversized}")
    impact_data = load_json(run / "cases/impact-analysis.json")
    if not isinstance(impact_data, dict):
        raise ValueError("生成输入包需要 cases/impact-analysis.json")
    if not (impact_data.get("obligations") or []):
        raise ValueError("生成前必须先完成影响分析并提取真实 obligations，当前 cases/impact-analysis.json 缺少 obligations")
    decision_table = load_json(run / "cases/decision-table.json")
    if not isinstance(decision_table, dict) or not (
        (decision_table.get("dimensions") or decision_table.get("variables"))
        and (decision_table.get("rows") or decision_table.get("defaults"))
    ):
        raise ValueError("生成前必须先完成并校验 cases/decision-table.json")
    from generation import digest, file_hash, publish_bytes, require, safe_path, validate_plan
    from scheduler import locked, save

    original_hash = digest(plan)
    inputs = dict(plan.get("inputArtifacts") or {})
    frozen = {}
    for name in ("acs.json", "scenarios.json", "impact-analysis.json", "decision-table.json", "formal/findings.json"):
        path = run / "cases" / name
        if path.is_file():
            frozen["frozen/" + name.replace("/", "-")] = path.read_bytes()
    frozen["frozen/shared-contract.md"] = (Path(__file__).resolve().parents[1] / "references/shared-contract.md").read_bytes()
    packets = {}
    for task in tasks:
        case_ids = task.get("caseIds") or []
        scenario_ids = task.get("scenarioIds") or []
        scenarios = pick(load_json(run / "cases/scenarios.json"), "scenarioId", scenario_ids)
        ac_ids = list(task.get("acIds") or [])
        for scenario in scenarios:
            for ac_id in scenario.get("acIds") or []:
                if ac_id not in ac_ids:
                    ac_ids.append(ac_id)
        acs = pick(load_json(run / "cases/acs.json"), "acId", ac_ids) if ac_ids else []
        impact = load_json(run / "cases/impact-analysis.json") or {}
        wanted = set(ac_ids)
        obligations = [row for row in impact.get("obligations") or []
                       if wanted.intersection(row.get("acIds") or [])]
        obligation_ids = {row.get("obligationId") for row in obligations}
        units = [row for row in impact.get("sourceUnits") or []
                 if obligation_ids.intersection(row.get("obligationIds") or [])]
        # 生成任务包不读入已合并的 cases/cases.json，避免 refreeze 时因上一版合并产物污染 inputs/<tid>.md 哈希导致无法复用未变分片
        cases = []
        packets[f"inputs/{task['taskId']}.md"] = generation_markdown(
            run, task, cases, scenarios, acs, obligations, units, out_dir=plan_path.parent).encode("utf-8")
    require(packets, "生成计划没有任务")
    import hashlib
    for name, content in {**frozen, **packets}.items():
        expected = hashlib.sha256(content).hexdigest()
        require(name not in inputs or inputs[name] == expected, "changed frozen generation input: " + name)
        inputs[name] = expected
    prepared = {**plan, "inputArtifacts": inputs}
    tasks_by_id, _ = validate_plan(prepared)
    state_path = plan_path.parent / "state.json"
    with locked(plan_path.parent / ".prepare.lock"):
        require(digest(load_json(plan_path)) == original_hash, "generation plan changed during preparation")
        state = load_json(state_path)
        if state is not None:
            require(state.get("planHash") == original_hash, "stale generation state")
        if state is None or digest(prepared) != original_hash:
            require(state is None or (not state.get("running") and not state.get("failed") and
                    all(attempt == 1 for attempt in state.get("attempts", {}).values())),
                    "cannot refreeze a started generation plan")
            require(not any((plan_path.parent / tid).exists() and
                    any((plan_path.parent / tid).rglob("*")) for tid in tasks_by_id),
                    "cannot refreeze a started generation plan")
        for name, expected in inputs.items():
            path = safe_path(plan_path.parent, name)
            if name in frozen or name in packets:
                path.parent.mkdir(parents=True, exist_ok=True)
                publish_bytes(path, (frozen | packets)[name])
            require(file_hash(path) == expected, "changed frozen generation input: " + name)
        save(plan_path, prepared)
        state = state or {"schemaVersion": 1, "attempts": {tid: 1 for tid in tasks_by_id}, "running": [], "failed": []}
        state["planHash"] = digest(prepared)
        save(state_path, state)
    return {"kind": "generation", "plan": str(plan_path), "state": str(state_path),
            "planHash": digest(prepared),
            "files": [{"path": str(plan_path.parent / name), "bytes": len(content)}
                      for name, content in packets.items()]}


def build(run, plan_path):
    plan = load_json(plan_path)
    if not isinstance(plan, dict):
        raise ValueError("计划不是 JSON 对象")
    if plan.get("slices"):
        return review_plan(run, plan, plan_path)
    tasks = plan.get("tasks") or []
    if tasks and all(isinstance(task, dict) and "caseIds" in task for task in tasks):
        return generation_plan(run, plan, plan_path)
    if tasks and any("objectIds" in task for task in tasks if isinstance(task, dict)):
        raise ValueError("探索任务用 generation.py packet，不用 slice_inputs")
    raise ValueError("认不出计划：评审计划要有 slices，生成计划的任务要有 caseIds")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--plan", type=Path, required=True)
    args = parser.parse_args()
    try:
        report = build(args.run.resolve(), args.plan.resolve())
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        print(json.dumps({"status": "BLOCKED", "reason": str(exc)}, ensure_ascii=False))
        return 2
    report["status"] = "PASSED"
    report["closed"] = list(CASE_FILES)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
