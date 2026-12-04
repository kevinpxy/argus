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
from common import run_layout
from case_contract import CASES, case_format, load_cases, review_artifact_matches, review_artifacts
from case_reuse import evaluate_reuse, public_reuse_report
from phase_gate import Gate, case_review_baseline_gaps, case_review_gaps, db_review_gaps, read_json, verify_design_proof

CASES_TOOL = "python3 <prd-to-cases>/scripts/cases_tool.py"

# 各步骤的计时方式：auto 由脚本自动打点，host 须宿主在真实开始/结束时 stamp。
AUTO_TIMED = {"design_gate": ("designTotal", "phase_gate.py --complete 通过时自动结束")}
HOST_TIMED = {"cases": "generation"}


def timing_hint(run_dir: Path, stage: str):
    if stage in AUTO_TIMED:
        name, note = AUTO_TIMED[stage]
        return {"stage": name, "mode": "auto", "note": note}
    if stage in HOST_TIMED:
        name = HOST_TIMED[stage]
        base = f"python3 <argus>/scripts/timing.py {run_dir} stamp --stage {name}"
        return {"stage": name, "mode": "host", "start": f"{base} --event start",
                "end": f"{base} --event end", "note": "开始读 PRD 前 start，lint 通过后 end"}
    return None


def design_passed(manifest: dict) -> bool:
    return ((manifest.get("gates") or {}).get("design") or {}).get("status") == "PASSED"


def start_design_total(run_dir: Path) -> None:
    """Best effort: open the design-delivery wall clock on the first guided call."""
    manifest = read_json(run_dir / "manifest.json")
    if not isinstance(manifest, dict) or design_passed(manifest):
        return
    try:
        import timing
        timing.stamp(run_dir / "manifest.json", "designTotal", "start")
    except (OSError, ValueError, json.JSONDecodeError):
        pass


def phase_gaps(run_dir: Path, phases: tuple[str, ...]) -> list[str]:
    gate = Gate(run_dir)
    for phase in phases:
        try:
            getattr(gate, phase)()
        except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
            gate.gaps.append(f"{phase}: {exc}")
    return gate.gaps


def inspect_run(run_dir: Path) -> dict:
    receipt_ref = run_layout.rel(run_dir, "caseReviewReceipt")
    manifest = read_json(run_dir / "manifest.json")
    completed: list[str] = []
    warnings: list[str] = []

    if (run_dir / "scripts/build_cases.py").is_file():
        warnings.append("检测到禁用的绕过脚本 scripts/build_cases.py，请删除并按 prd-to-cases 写 cases.json")
    warnings.extend(verify_design_proof(run_dir, manifest))

    def step(stage: str, command: str, doc: str, missing: list[str]) -> dict:
        return {
            "status": "BLOCKED" if warnings else ("COMPLETED" if stage == "completed" else "NEXT"),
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
            "python3 <setup-argus>/scripts/host_config.py ensure-run --host <宿主> --suite <用例方案> --stage <阶段> (READY 时自动写入 manifest.json)",
            "skills/setup-argus/SKILL.md#2-调用-ensure-run",
            ["manifest.json"],
        )
    completed.append("init")

    reuse = evaluate_reuse(run_dir, manifest) if (manifest.get("source") or {}).get("reusedFrom") else {"status": "NOT_REUSED"}
    review_passed = ((manifest.get("gates") or {}).get("humanCaseReview") or {}).get("status") == "PASSED"
    if reuse["status"] in ("REUSABLE_EXACT", "REUSABLE_SCOPE_EXPANSION") and not review_passed:
        if reuse.get("missingMatrix"):
            out = step(
                "reuse_approval",
                f"先在 manifest.requiredMatrix 声明本次平台矩阵（来源原审批限定 {reuse['parentMatrix']}），"
                f"再运行 python3 <argus>/scripts/lifecycle.py {run_dir} check-reuse",
                "skills/argus/references/case-review.md#沿用历史审批",
                reuse["gaps"],
            )
        elif reuse["status"] == "REUSABLE_SCOPE_EXPANSION":
            out = step(
                "reuse_approval",
                f"来源 run {reuse['reusedFrom']} 原审批限定矩阵 {reuse['parentMatrix']}，用例无变化；"
                f"请人员确认新增平台范围 {reuse['addedMatrix']} 并保存回复到 cases/review/1/raw.json，"
                f"再运行 python3 <argus>/scripts/lifecycle.py {run_dir} reuse-approval "
                f"--raw cases/review/1/raw.json --actor <人员> --recorded-at <带时区时间> "
                f"--source-ref <消息引用> --confirm-scope-expansion",
                "skills/argus/references/case-review.md#沿用历史审批",
                [f"待确认新增平台范围：{reuse['addedMatrix']}"],
            )
        else:
            out = step(
                "reuse_approval",
                f"用例与来源 run {reuse['reusedFrom']} 已批准快照一致，保存本次执行请求原文到 cases/review/1/raw.json 后"
                f"运行 python3 <argus>/scripts/lifecycle.py {run_dir} reuse-approval "
                f"--raw cases/review/1/raw.json --actor <人员> --recorded-at <带时区时间> --source-ref <消息引用>",
                "skills/argus/references/case-review.md#沿用历史审批",
                [f"待关联来源审批：{reuse['reusedFrom']}"],
            )
        out["reuse"] = public_reuse_report(reuse)
        return out

    cases_path = run_dir / CASES
    try:
        doc = load_cases(run_dir)
    except (OSError, ValueError) as exc:
        if cases_path.is_file():
            warnings.append(str(exc))
        out = step(
            "cases",
            f"按 prd-to-cases 写 {cases_path}，再运行 {CASES_TOOL} lint {cases_path} 修到通过",
            "skills/prd-to-cases/SKILL.md",
            [CASES],
        )
        if reuse["status"] != "NOT_REUSED":
            out["reuse"] = public_reuse_report(reuse)
        return out
    completed.append("cases")

    review_gaps = case_review_gaps(run_dir, manifest)
    if review_gaps:
        _, baseline_gaps = case_review_baseline_gaps(run_dir, manifest)
        if reuse["status"] == "DELTA_REVIEW_REQUIRED":
            diff = reuse["diff"]
            changed = "、".join(diff["changedCaseIds"]) or "非用例字段"
            rules = "、".join(diff["affectedRuleIds"]) or "无"
            prefix = f"来源 run {reuse['reusedFrom']} 已有有效审批，本次变更 {len(diff['changedCaseIds'])} 条用例（{changed}），受影响规则 {rules}；"
            if baseline_gaps:
                cmd = (
                    prefix
                    + f"运行 python3 <argus>/scripts/dispatch.py {run_layout.path(run_dir, 'config')} case_review"
                    "（生成差异清单 case-review-diff.json 并锁存基线），仅对变更用例及受影响规则做独立评审"
                )
            else:
                cmd = (
                    prefix
                    + f"完成差异评审并修订 cases.json 后，运行 python3 <argus>/scripts/lifecycle.py {run_dir} case-review "
                    f"--agent-id <子代理ID> --evidence <评审意见路径> --dispositions <处置台账路径> 生成 {receipt_ref}"
                )
        else:
            if baseline_gaps:
                cmd = (
                    f"运行 python3 <argus>/scripts/dispatch.py {run_layout.path(run_dir, 'config')} case_review"
                    "（自动锁存评审前用例哈希并输出派发卡），再按派发卡（forkTurns=none）派全新只读 case_review 子 Agent 独立评审"
                )
            else:
                cmd = (
                    f"完成独立评审并修订 cases.json 后，运行 python3 <argus>/scripts/lifecycle.py {run_dir} case-review "
                    f"--agent-id <子代理ID> --evidence <评审意见路径> --dispositions <处置台账路径> 生成 {receipt_ref}"
                )
        missing = list(review_gaps)
        if reuse["status"] == "INVALID_SOURCE":
            missing = [f"来源审批不可沿用：{g}" for g in reuse.get("gaps") or []] + missing
        out = step(
            "case_review",
            cmd,
            "skills/argus/references/agents.md#独立评审",
            missing,
        )
        if reuse["status"] != "NOT_REUSED":
            out["reuse"] = public_reuse_report(reuse)
        return out
    completed.append("case_review")

    review = review_artifacts(run_dir, doc)[1]
    if not review_artifact_matches(run_dir, doc):
        return step(
            "render",
            f"{CASES_TOOL} render {cases_path} --out {run_dir / 'cases'} --format {case_format(run_dir)}",
            "skills/prd-to-cases/SKILL.md",
            [review],
        )
    completed.append("render")

    proof_gaps = verify_design_proof(run_dir, manifest)
    if not design_passed(manifest) or proof_gaps:
        return step(
            "design_gate",
            f"python3 <argus>/scripts/phase_gate.py {run_dir} --phase design --complete",
            "skills/argus/references/gates.md",
            proof_gaps or ["manifest.gates.design.status != PASSED"],
        )
    completed.append("design_completed")

    gate = f"python3 <argus>/scripts/phase_gate.py {run_dir} --phase"
    for stage, checks, command, doc in (
        ("review", ("review",),
         f"仅交付用例时本 run 到此结束；要继续验证就交付评审表并等待人员明确通过，"
         f"通过后运行 python3 <argus>/scripts/lifecycle.py {run_dir} approve --raw <原始回复> --actor <人员> "
         f"--recorded-at <带时区时间> --source-ref <消息引用>，再运行 {gate} review",
         "skills/argus/references/case-review.md"),
        ("target", ("target",),
         f"首次访问被测目标前探测目标，把 target、budgets 写入 manifest，然后运行 {gate} target",
         "skills/argus/references/gates.md#目标冻结第-4-阶段首次访问目标前"),
        ("scripts", ("scripts", "cases"),
         f"冻结执行计划、探索页面、生成并发布脚本、写 discovery，然后运行 {gate} scripts 和 {gate} cases",
         "skills/argus/SKILL.md#4-探索页面并生成脚本"),
        ("execution", ("execution",),
         f"按平台执行已发布脚本，失败先出诊断包，然后运行 {gate} execution",
         "skills/argus/SKILL.md#5-执行"),
        ("delivery", ("delivery",),
         f"将确认的产品缺陷（零缺陷也提交空列表）和本 run 测试汇总交 bug-reporter，按所选交付方式写入并读回 Bug 列表与测试汇总表，"
         f"保存发布回执，再运行 {gate} delivery；发布失败仅恢复发布",
         "skills/bug-reporter/SKILL.md"),
        ("report", ("report",),
         f"从已读回的交付与执行事实更新执行结果表并写 report.md，然后运行 {gate} report",
         "skills/argus/references/report.md"),
    ):
        gaps = phase_gaps(run_dir, checks)
        if gaps:
            return step(stage, command, doc, gaps)
        completed.append(stage)
        if stage == "review":
            from lifecycle import approved_cases
            gaps = db_review_gaps(run_dir, approved_cases(run_dir, manifest))
            if gaps:
                return step(
                    "db_review",
                    f"按规则判断已批准用例是否查库、data 前置从哪端造，写 cases/db-checks.json，再运行 python3 <argus>/scripts/db_review.py "
                    f"{run_dir}；输出 NEEDS_CONFIRMATION 时把 question 交人员，按回复改清单后运行 confirm 记录",
                    "skills/argus/references/mysql.md#1-判断是否查库",
                    gaps,
                )
            completed.append("db_review")

    return step("completed", "全部阶段门禁已通过，按 SKILL.md 第 8 节清理并交付", "skills/argus/SKILL.md#8-报告与清理", [])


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
