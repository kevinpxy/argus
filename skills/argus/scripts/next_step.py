#!/usr/bin/env python3
"""Deterministic stage guide for an Argus run directory.

Inspects existing artifacts in <runDir> and prints the exact current stage,
completed stages, missing prerequisites, and the single next command/reference
to follow so the agent never has to guess or improvise shortcuts.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
PRD_SCRIPTS = Path(__file__).resolve().parents[2] / "prd-to-cases/scripts"
if str(PRD_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(PRD_SCRIPTS))
from phase_gate import exploration_none_reason, read_json, resolve_exploration_mode, verify_design_proof


def _non_empty_json_list(path: Path) -> bool:
    data = read_json(path)
    return isinstance(data, list) and len(data) > 0


def _has_obligations(path: Path) -> bool:
    data = read_json(path)
    return isinstance(data, dict) and bool(data.get("obligations"))


def _has_decision_table(path: Path) -> bool:
    data = read_json(path)
    return (
        isinstance(data, dict)
        and bool(data.get("dimensions") or data.get("variables"))
        and bool(data.get("rows") or data.get("defaults"))
    )


def _draft_gate_gaps(run_dir: Path) -> list[str]:
    """Check pre-generation decision-table / scenario / AC completeness gates."""
    from coverage_check import (collected_unit_gaps, explicit_ac_merge_gaps, explicit_prd_acs, rule_line_gaps,
                                scenario_granularity_gaps)
    import decision_table
    from verify_all import missing_scenario_ac_gaps

    gaps: list[str] = []
    scenarios = read_json(run_dir / "cases/scenarios.json")
    acs = read_json(run_dir / "cases/acs.json")
    impact = read_json(run_dir / "cases/impact-analysis.json")
    table = read_json(run_dir / decision_table.TABLE)
    manifest = read_json(run_dir / "manifest.json")
    if resolve_exploration_mode(run_dir, manifest) == "none" and not exploration_none_reason(run_dir, manifest):
        gaps.append("explorationMode=none 须在 manifest.explorationNoneReason 写明为何无需源码探索；有源码仓库时改用 light")
    if isinstance(impact, dict):
        gaps.extend(collected_unit_gaps(run_dir / "cases", impact.get("sourceUnits") or []))
        if isinstance(acs, list):
            gaps.extend(rule_line_gaps(run_dir, impact, [a.get("acId") for a in acs if isinstance(a, dict)])[0])
    if isinstance(scenarios, list):
        gaps.extend(scenario_granularity_gaps(scenarios))
        gaps.extend(explicit_ac_merge_gaps(scenarios, explicit_prd_acs(run_dir)))
        gaps.extend(missing_scenario_ac_gaps(acs, scenarios))
    if isinstance(table, dict) and table.get("dimensions"):
        try:
            gaps.extend(
                decision_table.blocking(
                    decision_table.load(run_dir, decision_table.TABLE),
                    run_dir,
                    include_cases=False,
                )
            )
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            gaps.append(str(exc))
    return gaps


def _generation_plan_ref(run_dir: Path, manifest: dict | None) -> str:
    gen = (manifest.get("generation") or {}) if isinstance(manifest, dict) else {}
    return gen.get("planRef") or gen.get("planPath") or "cases/generation/plan.json"


def _generation_done(run_dir: Path, manifest: dict | None = None) -> bool:
    plan_ref = _generation_plan_ref(run_dir, manifest)
    plan_path = run_dir / plan_ref
    plan = read_json(plan_path)
    if not isinstance(plan, dict) or not (plan.get("tasks") or []):
        return False
    state = read_json(plan_path.parent / "state.json") or {}
    attempts = state.get("attempts") or {}
    unavailable = set(state.get("running") or []) | set(state.get("failed") or [])
    for task in plan["tasks"]:
        tid = task.get("taskId")
        attempt = attempts.get(tid)
        if (not tid or tid in unavailable or type(attempt) is not int or attempt < 1
                or not (plan_path.parent / tid / str(attempt) / "result.json").is_file()):
            return False
    return _non_empty_json_list(run_dir / "cases/cases.json")


# 各步骤的计时方式：auto 由脚本自动打点，host 须宿主在真实开始/结束时 stamp。
AUTO_TIMED = {
    "source_selection": ("input", "source_inputs.py 在 prepare/check 时自动打点"),
    "acs_extraction": ("input", "source_inputs.py 在 prepare/check 时自动打点"),
    "prepare_generation": ("generation", "scheduler claim/finish 自动记录每个队列区间"),
    "generation": ("generation", "scheduler claim/finish 自动记录每个队列区间"),
    "presentation": ("presentation", "render_review_table.py 与 scheduler 自动记录"),
    "design_gate": ("designTotal", "phase_gate.py --complete 通过时自动结束"),
}
HOST_TIMED = {"exploration": "exploration"}


def timing_hint(run_dir: Path, stage: str):
    if stage in AUTO_TIMED:
        name, note = AUTO_TIMED[stage]
        return {"stage": name, "mode": "auto", "note": note}
    if stage in HOST_TIMED:
        name = HOST_TIMED[stage]
        base = f"python3 <argus>/scripts/timing.py {run_dir} stamp --stage {name}"
        return {"stage": name, "mode": "host", "start": f"{base} --event start",
                "end": f"{base} --event end", "note": "真实开始前 start，探索全部回收后 end；队列区间由 scheduler 自动补入"}
    return None


def start_design_total(run_dir: Path) -> None:
    """Best effort: open the design-delivery wall clock on the first guided call."""
    manifest = read_json(run_dir / "manifest.json")
    if not isinstance(manifest, dict) or manifest.get("state") == "design_completed":
        return
    try:
        import timing
        timing.stamp(run_dir / "manifest.json", "designTotal", "start")
    except (OSError, ValueError, json.JSONDecodeError):
        pass


def inspect_run(run_dir: Path) -> dict:
    manifest = read_json(run_dir / "manifest.json")
    completed: list[str] = []
    warnings: list[str] = []

    if (run_dir / "scripts/build_cases.py").is_file():
        warnings.append("检测到禁用的绕过脚本 scripts/build_cases.py，请删除并按标准分片流程执行")
    warnings.extend(verify_design_proof(run_dir, manifest))

    def step(stage: str, command: str, doc: str, missing: list[str]) -> dict:
        return {
            "status": "BLOCKED" if warnings else ("COMPLETED" if stage == "design_completed" else "NEXT"),
            "runDir": str(run_dir),
            "completed": completed,
            "currentStage": stage,
            "missing": missing,
            "nextCommand": command,
            "readDoc": doc,
            "warnings": warnings,
            "timing": timing_hint(run_dir, stage),
        }

    if not isinstance(manifest, dict):
        return step(
            "init",
            "python3 <setup-argus>/scripts/... (创建 runDir 与 manifest.json，并冻结 main@SHA)",
            "skills/setup-argus/SKILL.md",
            ["manifest.json"],
        )
    completed.append("init")

    if not (run_dir / "cases/source-selection.json").is_file():
        return step(
            "source_selection",
            f"python3 <prd-to-cases>/scripts/source_inputs.py select {run_dir} ...",
            "skills/prd-to-cases/references/source-inputs.md",
            ["cases/source-selection.json"],
        )
    completed.append("source_selection")

    if not _non_empty_json_list(run_dir / "cases/acs.json"):
        return step(
            "acs_extraction",
            "按来源分片提取义务后生成 cases/acs.json（必须先于探索任务包）",
            "skills/prd-to-cases/references/impact-analysis.md",
            ["cases/acs.json"],
        )
    completed.append("acs_extraction")

    mode = resolve_exploration_mode(run_dir, manifest)
    has_subtypes = (run_dir / "cases/exploration/subtypes.json").is_file() or (run_dir / "cases/exploration/subtype-findings.json").is_file()
    if mode == "light" and (not (run_dir / "cases/exploration.md").is_file() or not has_subtypes):
        missing = []
        if not (run_dir / "cases/exploration.md").is_file():
            missing.append("cases/exploration.md")
        if not has_subtypes:
            missing.append("cases/exploration/subtypes.json")
        return step(
            "exploration",
            f"轻量定向摸底（1~2 分钟回答三问：① PRD 提及的既有规则现状；② PRD 存量对象/动作/状态在源码中的枚举或子类型写入 {run_dir}/cases/exploration/subtypes.json——写出 {run_dir}/cases/exploration.md 后立即运行 python3 <prd-to-cases>/scripts/subtype_probe.py {run_dir} --scan 与 --verify，凡基线存在控制流/状态分支且影响本轮前置/流转/待办的枚举必须标 differsIn=flow_or_state 并附非定义 usageSites，不得自标 same_flow 跳过，也不得把「不改该机制本身」或「条件保留旧规则」篡改为 out_of_scope；③ 跨模块消费者 handoffs），纯新增无源码可在 manifest.json 设 explorationMode=none 跳过",
            "skills/prd-to-cases/references/impact-exploration.md",
            missing,
        )
    if mode == "deep" and (
        not (run_dir / "cases/exploration.md").is_file()
        or not (run_dir / "cases/exploration/evidence-check.json").is_file()
    ):
        missing = []
        if not (run_dir / "cases/exploration.md").is_file():
            missing.append("cases/exploration.md")
        if not (run_dir / "cases/exploration/evidence-check.json").is_file():
            missing.append("cases/exploration/evidence-check.json")
        return step(
            "exploration",
            f"深度六维探索：python3 <prd-to-cases>/scripts/generation.py packet ... && python3 <prd-to-cases>/scripts/verify_evidence.py {run_dir}/cases/exploration/merged.json --baseline {run_dir}/baseline --run {run_dir}",
            "skills/prd-to-cases/references/impact-exploration.md",
            missing,
        )
    completed.append("exploration")

    if not _has_obligations(run_dir / "cases/impact-analysis.json"):
        cmd = (
            f"python3 <prd-to-cases>/scripts/assemble_baseline.py impact --run {run_dir} --prd <相对路径> --source-id <ID> --candidates cases/exploration/merged.json"
            if mode == "deep"
            else f"汇总来源义务与跨模块 handoffs 写入 {run_dir}/cases/impact-analysis.json（含 explorationMode={mode} 与非空 obligations）"
        )
        return step(
            "impact_analysis",
            cmd,
            "skills/prd-to-cases/references/impact-analysis.md",
            ["cases/impact-analysis.json (需包含非空 obligations)"],
        )
    completed.append("impact_analysis")

    if not _has_decision_table(run_dir / "cases/decision-table.json") or not _non_empty_json_list(run_dir / "cases/scenarios.json"):
        missing = []
        if not _has_decision_table(run_dir / "cases/decision-table.json"):
            missing.append("cases/decision-table.json")
        if not _non_empty_json_list(run_dir / "cases/scenarios.json"):
            missing.append("cases/scenarios.json")
        return step(
            "decision_and_scenarios",
            f"构建 {run_dir}/cases/decision-table.json 与 cases/scenarios.json（将 flow_or_state 枚举按 valueMap / equivalenceClasses 细化落入对应决策表维度，仅在特定前提触发的枚举须声明 activeWhen 并在非触发分支用 sameOutcome 收敛，禁止全局硬乘克隆与重复标题、禁止多对一折叠；操作主体轴标 family=subject 且勿混入配置/共享发起角色），并运行 python3 <prd-to-cases>/scripts/decision_table.py check {run_dir} && python3 <prd-to-cases>/scripts/verify_all.py {run_dir} --draft",
            "skills/prd-to-cases/references/impact-exploration.md",
            missing,
        )
    draft_gaps = _draft_gate_gaps(run_dir)
    if draft_gaps:
        warnings.extend(draft_gaps[:8])
        return step(
            "decision_and_scenarios",
            "按缺口返工后重跑校验，直到 PASSED 才能 init-plan："
            "采集单元未进入 sourceUnits 时，按 source-collection/*/units.json 恢复原 unitId（同一规则被断行才用 mergedUnitIds，单个不超过 5 个）；"
            "场景合并多条显式 AC 时，拆成一条 AC 一个场景（无法独立触发才写各自的 mergeReason，不少于 8 字且不复用）；"
            "规则行未覆盖或无义务时，在 impact-analysis 为该行补来源单元并挂真实 obligationId（不是 AC 编号），义务再挂 AC。"
            "不得只补理由凑过门禁。"
            f"校验：python3 <prd-to-cases>/scripts/decision_table.py check {run_dir} && python3 <prd-to-cases>/scripts/verify_all.py {run_dir} --draft",
            "skills/prd-to-cases/references/impact-exploration.md",
            draft_gaps,
        )
    completed.append("decision_and_scenarios")

    plan_ref = _generation_plan_ref(run_dir, manifest)
    plan_path = run_dir / plan_ref
    if not plan_path.is_file() or not (plan_path.parent / "state.json").is_file():
        return step(
            "prepare_generation",
            f"python3 <prd-to-cases>/scripts/generation.py init-plan --run {run_dir} --init-queue [--spec <分组.json>]（自动冻结输入、校验并生成 plan.json/state.json/queue，禁止手写临时拼装脚本）",
            "skills/prd-to-cases/references/parallel-generation.md",
            [plan_ref, str((plan_path.parent / "state.json").relative_to(run_dir))],
        )
    completed.append("prepare_generation")

    if not _generation_done(run_dir, manifest):
        return step(
            "generation",
            f"派发前运行 python3 <prd-to-cases>/scripts/generation.py {plan_path} {plan_path.parent / 'state.json'} --root {plan_path.parent} 核对就绪任务；用 scheduler.py claim/finish 派发并在 emit_cases.py 中填写 --group 或 TSV group 列；完成后运行 --seal 并合并 cases/cases.json（若确需改基线，用 generation.py refreeze 复用未变分片，禁止原地改基线）",
            "skills/prd-to-cases/references/parallel-generation.md",
            [f"{plan_path.parent.relative_to(run_dir)}/<taskId>/<attempt>/result.json 或 cases/cases.json"],
        )
    completed.append("generation")

    from verify_all import pre_presentation_gaps

    cases_gaps = pre_presentation_gaps(run_dir)
    if cases_gaps:
        warnings.extend(cases_gaps[:8])
        return step(
            "cases_gate",
            f"python3 <prd-to-cases>/scripts/decision_table.py expand {run_dir} && python3 <prd-to-cases>/scripts/verify_all.py {run_dir} --cases",
            "skills/prd-to-cases/references/parallel-generation.md",
            cases_gaps,
        )
    completed.append("cases_gate")

    round_id = str((manifest.get("presentation") or {}).get("round", "1"))
    if not (run_dir / f"cases/presentation/{round_id}/receipt.json").is_file() or not (run_dir / "cases/cases.xlsx").is_file():
        return step(
            "presentation",
            f"优先确定性直出：python3 <prd-to-cases>/scripts/render_review_table.py {run_dir} --from-cases && python3 <prd-to-cases>/scripts/verify_all.py {run_dir} --feature <feature>（若存在超密度/缺分组用例，再按 --plan-slices 仅重派失败分片）",
            "skills/prd-to-cases/references/review-table.md",
            [f"cases/presentation/{round_id}/receipt.json", "cases/cases.xlsx"],
        )
    completed.append("presentation")

    proof_gaps = verify_design_proof(run_dir, manifest)
    if manifest.get("state") != "design_completed" or proof_gaps:
        return step(
            "design_gate",
            f"python3 <argus>/scripts/phase_gate.py {run_dir} --phase design --complete",
            "skills/argus/references/gates.md",
            proof_gaps or ["manifest.state != design_completed"],
        )
    completed.append("design_completed")

    return step(
        "design_completed",
        "设计阶段已完成且门禁签名有效，可向用户交付评审表并等待人工评审",
        "skills/argus/references/contracts.md",
        [],
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="检查 Argus run 当前阶段并给出唯一推荐下一步")
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    run_dir = args.run_dir.expanduser().resolve()
    if not run_dir.is_dir():
        print(f"run 目录不存在：{run_dir}", file=sys.stderr)
        return 1
    start_design_total(run_dir)
    report = inspect_run(run_dir)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"[{report['status']}] stage={report['currentStage']}")
        print(f"  completed: {', '.join(report['completed']) or 'none'}")
        if report["missing"]:
            print(f"  missing: {', '.join(report['missing'])}")
        for warn in report["warnings"]:
            print(f"  WARNING: {warn}")
        print(f"  next: {report['nextCommand']}")
        print(f"  doc:  {report['readDoc']}")
        hint = report["timing"]
        if hint:
            print(f"  timing[{hint['stage']}]: {hint['note']}")
            for event in ("start", "end"):
                if event in hint:
                    print(f"    {event}: {hint[event]}")
    return 2 if report["warnings"] else 0


if __name__ == "__main__":
    sys.exit(main())
