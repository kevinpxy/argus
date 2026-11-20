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
from case_contract import CASES, load_cases, rendered_markdown_matches, review_artifacts
from phase_gate import read_json, verify_design_proof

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
        warnings.append("检测到禁用的绕过脚本 scripts/build_cases.py，请删除并按 prd-to-cases 写 cases.json")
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
            "python3 <setup-argus>/scripts/host_config.py ensure-run --host <宿主> --stage <阶段> (返回 runId 与快照后写 manifest.json)",
            "skills/setup-argus/SKILL.md#2-调用-ensure-run",
            ["manifest.json"],
        )
    completed.append("init")

    cases_path = run_dir / CASES
    try:
        doc = load_cases(run_dir)
    except (OSError, ValueError) as exc:
        if cases_path.is_file():
            warnings.append(str(exc))
        return step(
            "cases",
            f"按 prd-to-cases 写 {cases_path}，再运行 {CASES_TOOL} lint {cases_path} 修到通过",
            "skills/prd-to-cases/SKILL.md",
            [CASES],
        )
    completed.append("cases")

    xlsx = review_artifacts(doc)[2]
    if not rendered_markdown_matches(run_dir, doc) or not (run_dir / xlsx).is_file():
        return step(
            "render",
            f"{CASES_TOOL} render {cases_path} --out {run_dir / 'cases'}",
            "skills/prd-to-cases/SKILL.md",
            ["cases/cases.md", xlsx],
        )
    completed.append("render")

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
