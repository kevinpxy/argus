#!/usr/bin/env python3
"""Argus 阶段门禁检查：核对过程证据是否存在且自洽。

用法：
    python3 phase_gate.py <runDir> --phase target|dispatch|cases|execution|report

退出码：0 = PASSED，2 = BLOCKED，1 = 参数或文件读取错误。
只读检查，不写任何文件；不改动 run 快照。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "prd-to-cases/scripts"))
from generation import digest, evaluate, file_hash, safe_path
from case_contract import validate_steps

LOCAL_HOSTS = re.compile(r"https?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0)(?::\d+)?")
URL_HOST = re.compile(r"https?://([^/\s\"'`)]+)")
DELIVERY_NAME = re.compile(r'.+用例(?:\(V\d+(?:\.\d+)+\))?\.xlsx')
STAGES = ("input", "targetProbe", "exploration", "generation", "planGate", "caseReview", "execution", "diagnosis", "publish")
EXPLORATION_MODES = ("none", "light", "deep")
DESIGN_PROOF_ARTIFACTS = (
    "cases/acs.json",
    "cases/scenarios.json",
    "cases/cases.json",
    "cases/impact-analysis.json",
    "cases/decision-table.json",
    "cases/coverage-matrix.json",
    "cases/exploration/subtypes.json",
    "cases/exploration/evidence-check.json",
    "cases/generation/plan.json",
    "cases/generation/state.json",
    "formal/results.json",
    "cases/formal/findings.json",
)


def compute_design_proof(run_dir: Path, manifest: dict) -> tuple[dict[str, str], str]:
    round_id = str((manifest.get("presentation") or {}).get("round", "1"))
    refs = list(DESIGN_PROOF_ARTIFACTS) + [f"cases/presentation/{round_id}/receipt.json"]
    gen = (manifest.get("generation") or {}) if isinstance(manifest, dict) else {}
    for key in ("planRef", "planPath", "stateRef"):
        ref = gen.get(key)
        if isinstance(ref, str) and ref.strip() and ref not in refs:
            refs.append(ref)
    hashes = {}
    for ref in refs:
        path = safe_path(run_dir, ref)
        if path.is_file():
            hashes[ref] = file_hash(path)
    payload = {
        "schema": "argus-design-v1",
        "runId": manifest.get("runId"),
        "projectId": manifest.get("projectId"),
        "artifactHashes": hashes,
    }
    return hashes, digest(payload)


def verify_design_proof(run_dir: Path, manifest: dict | None) -> list[str]:
    if not isinstance(manifest, dict):
        return []
    design_gate = (manifest.get("gates") or {}).get("design") or {}
    if manifest.get("state") != "design_completed" and design_gate.get("status") != "PASSED":
        return []
    proof = design_gate.get("gateProof")
    receipt_ref = design_gate.get("receiptRef") or "evidence/design-gate-receipt.json"
    if not isinstance(proof, str) or not proof.strip():
        return ["design_completed 缺少有效的 phase_gate 签名（禁止手改 manifest.json 绕过门禁）"]
    receipt = read_json(safe_path(run_dir, receipt_ref))
    if not isinstance(receipt, dict) or receipt.get("status") != "PASSED":
        return [f"缺少有效的设计门禁回执 {receipt_ref}"]
    if receipt.get("gateProof") != proof:
        return ["设计门禁回执与 manifest.gates.design.gateProof 不一致"]
    _, expected_proof = compute_design_proof(run_dir, manifest)
    if proof != expected_proof:
        return ["设计产物已被修改或伪造，gateProof 校验失败（请重新运行 phase_gate.py --phase design --complete）"]
    return []


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path} JSON 解析失败：{exc}")


def resolve_exploration_mode(run_dir: Path, manifest: dict | None = None) -> str:
    """判定本 run 的代码探索模式：none（纯 PRD）、light（轻量摸底，默认）、deep（深度六维）。"""
    for source in (manifest, read_json(run_dir / "cases/impact-analysis.json")):
        if isinstance(source, dict):
            mode = source.get("explorationMode")
            if mode in EXPLORATION_MODES:
                return mode
    if (run_dir / "cases/exploration/plan.json").is_file() or (run_dir / "cases/exploration/evidence-check.json").is_file():
        return "deep"
    return "light"


def exploration_none_reason(run_dir: Path, manifest: dict | None) -> str:
    for source in (manifest, read_json(run_dir / "cases/impact-analysis.json")):
        if isinstance(source, dict) and str(source.get("explorationNoneReason") or "").strip():
            return str(source["explorationNoneReason"]).strip()
    return ""


NONE_NOTICE = "注意：explorationMode=none，未做源码探索；存量子类型与派生组合未纳入覆盖，用例数只反映 PRD 显式规则"


def skill_hashes() -> dict[str, str]:
    """记录生成本轮用例时 argus 与 prd-to-cases 的技能版本，便于跨 run 比对产出差异。"""
    skills = Path(__file__).resolve().parents[2]
    result = {}
    for name in ("argus", "prd-to-cases"):
        root = skills / name
        files = [root / "SKILL.md"] + sorted((root / "references").rglob("*.md")) + sorted((root / "scripts").glob("*.py"))
        h = hashlib.sha256()
        for path in files:
            if path.is_file():
                h.update(path.relative_to(root).as_posix().encode() + b"\0" + path.read_bytes())
        result[name] = h.hexdigest()
    return result


def stringify(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


class Gate:
    def __init__(self, run_dir: Path):
        self.run_dir = run_dir
        self.gaps: list[str] = []
        self.manifest = read_json(run_dir / "manifest.json")

    def need(self, condition: bool, message: str) -> bool:
        if not condition:
            self.gaps.append(message)
        return condition

    def need_file(self, rel: str, why: str) -> bool:
        return self.need((self.run_dir / rel).is_file(), f"缺少 {rel}（{why}）")

    # --- 门禁一：目标冻结 ---
    def target(self) -> None:
        if not self.need(self.manifest is not None, "缺少 manifest.json（阶段 1 未冻结运行身份）"):
            return
        target = self.manifest.get("target") or {}
        self.need(bool(target.get("baseUrl")), "manifest.target.baseUrl 为空（目标未冻结）")
        self.need(
            target.get("source") == "web-private.json",
            f"manifest.target.source 必须为 web-private.json，实际 {target.get('source')!r}",
        )
        self.need(bool(target.get("hostHash")), "manifest.target.hostHash 缺失（未记录目标主机指纹）")
        self.need(bool(target.get("probedAt")), "manifest.target.probedAt 缺失（未记录目标探测时间）")
        self.need(bool(target.get("probeEvidence")), "manifest.target.probeEvidence 缺失（无可核验的存活探测）")
        self.need(bool(self.manifest.get("budgets")), "manifest.budgets 缺失（探索/诊断/修复预算未记录）")
        self._scan_local_targets()

    def _scan_local_targets(self) -> None:
        harness = self.run_dir / "harness"
        if not harness.is_dir():
            return
        offenders = []
        for path in sorted(harness.rglob("*")):
            if path.suffix not in {".js", ".mjs", ".cjs", ".ts", ".json"} or not path.is_file():
                continue
            if any(part in {"node_modules", "test-results", "playwright-report"} for part in path.parts):
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            hits = sorted(set(LOCAL_HOSTS.findall(text)))
            if hits:
                offenders.append(f"{path.relative_to(self.run_dir)} -> {', '.join(hits)}")
        if offenders:
            self.gaps.append("harness 指向本地自建环境（禁止，目标须来自 web-private.json）：" + "; ".join(offenders[:5]))

    def design(self) -> None:
        """Design completion excludes approval and execution-only artifacts."""
        from verify_all import case_gates, draft_gaps
        from notes_check import pending_combinations

        self.gaps.extend(draft_gaps(self.run_dir, None))
        self.gaps.extend(f"验收预期待确认：{item['sourceRef']}"
                         for item in pending_combinations(self.run_dir))
        self.dispatch()
        self._assertion_quality()
        self._pending_items()
        for name, result in case_gates(self.run_dir, None).items():
            self.gaps.extend(f"{name}: {gap}" for gap in result["gaps"])
        self.presentation_delivery()
        self._formal_verification()
        mode = resolve_exploration_mode(self.run_dir, self.manifest)
        raw_mode = (self.manifest or {}).get("explorationMode")
        if raw_mode is not None:
            self.need(raw_mode in EXPLORATION_MODES, f"manifest.explorationMode 非法：{raw_mode!r}（仅支持 none/light/deep）")
        if mode == "none":
            self.need(bool(exploration_none_reason(self.run_dir, self.manifest)),
                      "explorationMode=none 须在 manifest.explorationNoneReason 写明为何无需源码探索（未探索时派生组合与存量子类型不在覆盖范围内）")
        # 计时只用于耗时分析，缺失即「耗时未知」，不决定用例能否交付；耗时由报告门禁核对。
        # 分片留有领取队列回执时，仍核对任务齐全、产物属于本轮且全部完成。
        round_id = str(((self.manifest or {}).get("presentation") or {}).get("round", "1"))
        pres_receipt = read_json(self.run_dir / f"cases/presentation/{round_id}/receipt.json") or {}
        pres_from_cases = isinstance(pres_receipt, dict) and pres_receipt.get("mode") == "from_cases"
        if pres_from_cases:
            queued_stages = ("exploration", "generation") if mode == "deep" else ("generation",)
        else:
            queued_stages = ("exploration", "generation", "presentation") if mode == "deep" else ("generation", "presentation")
        for stage in queued_stages:
            slot = (self.manifest or {}).get("timing", {}).get(stage) or {}
            queue_ref = slot.get("queueStateRef")
            queue_plan_ref = slot.get("queuePlanRef")
            if not (queue_ref and queue_plan_ref):
                continue
            try:
                queue_path = Path(queue_ref).resolve()
                plan_path = Path(queue_plan_ref).resolve()
                if not self.need(queue_path.is_relative_to(self.run_dir) and plan_path.is_relative_to(self.run_dir),
                                 f"{stage} 队列证据必须在本 run"):
                    continue
                queue = read_json(queue_path) or {}
                plan = read_json(plan_path) or {}
                self.need(queue.get("planHash") == digest(plan), f"{stage} 队列计划不一致")
                self.need(plan.get("runId") == self.manifest.get("runId")
                          and plan.get("timingStage") == stage,
                          f"{stage} 队列不属于本 run/阶段")
                round_id = str((self.manifest.get("presentation") or {}).get("round", "1"))
                gen_info = (self.manifest.get("generation") or {}) if isinstance(self.manifest, dict) else {}
                gen_plan_ref = gen_info.get("planRef") or gen_info.get("planPath") or "cases/generation/plan.json"
                source_ref = ("cases/exploration/plan.json" if stage == "exploration" else
                              gen_plan_ref if stage == "generation" else
                              f"cases/presentation/{round_id}/plan.json")
                source = read_json(safe_path(self.run_dir, source_ref)) or {}
                from scheduler import design_plan
                expected_plan = design_plan(source, self.manifest.get("runId"),
                                            plan.get("generationConcurrency"))
                self.need(plan.get("inputHash") == digest(source)
                          and plan.get("tasks") == expected_plan["tasks"],
                          f"{stage} 队列与当前分片计划不一致")

                task_rows = queue.get("tasks") or {}
                self.need(set(task_rows) == {task["taskId"] for task in expected_plan["tasks"]},
                          f"{stage} 队列回执任务集合不一致")
                if stage in ('generation', 'presentation'):
                    # shortcut: mtime rejects stale outputs, not rewritten ones; use host execution receipts for provenance.
                    output_root = safe_path(self.run_dir, source_ref).parent
                    for task in expected_plan['tasks']:
                        row = task_rows.get(task['taskId'], {})
                        if row.get('status') != 'completed':
                            continue
                        for output in task['outputs']:
                            if stage == 'generation':
                                tid, name = output.split('/', 1)
                                path = safe_path(output_root, f"{tid}/{row.get('attempt')}/{name}")
                            else:
                                path = safe_path(self.run_dir, output)
                            self.need(path.is_file() and path.stat().st_mtime >= row['startedAt'],
                                      f"{stage} 分片产物缺失或早于领取：{task['taskId']} / {output}")
                rows = list(task_rows.values())
                self.need(bool(rows) and all(row.get("status") == "completed" for row in rows),
                          f"{stage} 队列尚未全部完成")
                if slot.get("boundary") in ("claimed", "reclaimed"):
                    origin = slot.get("claim" if slot["boundary"] == "claimed" else "reclaim") or {}
                    known = {task["taskId"] for task in expected_plan["tasks"]}
                    self.need(origin.get("task") in known and type(origin.get("attempt")) is int
                              and bool(origin.get("worker")),
                              f"{stage} 阶段边界未由实际任务领取打开/收尾")
            except (KeyError, ValueError, TypeError):
                self.gaps.append(f"{stage} 队列回执无法解析")

    # --- 门禁二：并行调度 ---
    def dispatch(self) -> None:
        if not self.need(self.manifest is not None, "缺少 manifest.json"):
            return
        self.need(not (self.run_dir / "scripts/build_cases.py").is_file(),
                  "禁止在 runDir 自建 scripts/build_cases.py 绕过分片与门禁")
        generation = self.manifest.get("generation") or {}
        self.need(bool(generation), "manifest.generation 缺失（未记录生成计划与结果）")
        mode = resolve_exploration_mode(self.run_dir, self.manifest)
        if mode != "none":
            self.need_file("cases/exploration.md", "影响探索方式、判定依据与结论未记录")
        if mode == "deep":
            self._exploration_windows()
        self._impact_completeness()
        plan_path = generation.get("planRef") or generation.get("planPath") or "cases/generation/plan.json"
        state_path = generation.get("stateRef") or "cases/generation/state.json"
        plan = read_json(safe_path(self.run_dir, plan_path))
        if not self.need(plan is not None, f"缺少生成计划 {plan_path}"):
            return
        tasks = plan.get("tasks") or []
        self.need(bool(tasks), f"{plan_path} 没有任务（未派发子 Agent）")
        self.need_file(state_path, "调度状态未落盘")
        generation_root = (self.run_dir / plan_path).parent
        try:
            safe_path(self.run_dir, plan_path)
            state = read_json(safe_path(self.run_dir, state_path))
            self.need(plan.get("runId") == self.manifest.get("runId"), "生成计划 runId 不匹配")
            result = evaluate(plan, state, generation_root)
            self.need(result["status"] == "PASSED", "生成契约未通过：" + result["status"])
        except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
            self.need(False, "生成契约错误：" + str(exc))
        merged = generation.get("mergedFrom") or []
        if merged:
            cases = read_json(self.run_dir / "cases/cases.json") or []
            case_ids = {item.get("caseId") for item in cases} if isinstance(cases, list) else set()
            planned = {cid for task in tasks for cid in (task.get("caseIds") or [])}
            if planned and case_ids:
                lost = sorted(planned - case_ids)
                self.need(not lost, "合并用例缺少计划分配的 caseIds：" + ", ".join(lost[:8]))

    # --- 门禁三：页面地图与用例可执行性 ---
    def cases(self) -> None:
        self._impact_completeness()
        cases = read_json(self.run_dir / "cases/cases.json")
        if not self.need(isinstance(cases, list) and bool(cases), "缺少 cases/cases.json 或为空"):
            return
        bad = []
        for item in cases:
            case_id = item.get("caseId") or "<no-id>"
            if item.get("reviewStatus") != "approved":
                bad.append(f"{case_id}: reviewStatus={item.get('reviewStatus')!r}（需 approved，人工评审批准后转）")
            if not item.get("automationRef"):
                bad.append(f"{case_id}: automationRef")
            try:
                validate_steps(item.get("steps"), item.get("assertions"))
            except ValueError as exc:
                bad.append(f"{case_id}: {exc}")
        self.need(not bad, "用例字段不完整：" + ", ".join(bad[:10]))
        if any(item.get("suite") == "ui" for item in cases):
            self.need_file("evidence/page-map.json", "UI 用例缺少本 run 页面地图")
        self.need_file("cases/discovered.txt", "缺少 runner discovery 结果")
        self._coverage_closed()
        self._assertion_quality()
        self._pending_items()

    def _coverage_closed(self, *, for_review=False) -> None:
        """覆盖闭合：形态轴、组合定论、越界签署、覆盖率阈值统一交给 coverage_check。"""
        from coverage_check import check

        cases_dir = self.run_dir / "cases"

        def optional(name):
            try:
                return read_json(cases_dir / name)
            except ValueError:
                return None

        acs = optional("acs.json")
        scenarios = optional("scenarios.json")
        generated = isinstance(acs, list) and bool(acs) and isinstance(scenarios, list) and bool(scenarios)
        if not (cases_dir / "coverage-matrix.json").is_file() and not generated:
            return  # 没做需求到用例生成的空壳运行不涉及覆盖闭合
        required = [f"cases/{name}.json" for name in
                    ("acs", "scenarios", "cases", "impact-analysis", "coverage-matrix")]
        missing = [ref for ref in required if not (self.run_dir / ref).is_file()]
        if missing:
            self.gaps.append("覆盖率自检缺少输入：" + ", ".join(missing))
            return
        result = check(self.run_dir, for_review=for_review)
        for gap in result["gaps"]:
            self.gaps.append("用例覆盖未闭合：" + gap)


    def _exploration_windows(self) -> None:
        """按对象复杂度提供可解析来源窗口，不按固定数量或跨度验收。"""
        from merge_impact_candidates import window_errors
        plan = read_json(self.run_dir / "cases/exploration/plan.json")
        if not self.need(isinstance(plan, dict), "缺少 cases/exploration/plan.json（索引窗口未落盘）"):
            return
        for gap in window_errors(plan):
            self.gaps.append("探索计划缺索引窗口：" + gap)

    def _impact_gaps_registered(self, content) -> None:
        """六维没查的格子可以不填，但每一条都得在待确认事项里露面。"""
        register = read_json(self.run_dir / 'cases/exploration/impact-gaps.json') or {}
        refs = {ref for note in content.get('notes') or [] if isinstance(note, dict)
                for ref in note.get('sourceRefs') or []}
        for row in register.get('gaps') or []:
            if isinstance(row, dict) and row.get('gapId'):
                self.need(f"impact-gaps.json:{row['gapId']}" in refs,
                          f"六维未核查项必须写进待确认事项：{row['gapId']}")

    def _impact_completeness(self) -> None:
        """按探索模式核对影响分析：none/light 不强制六维全矩阵与深度证据校验，deep 完整核验。"""
        from merge_impact_candidates import BASE_DIMENSIONS, matrix_errors, matrix_gaps
        mode = resolve_exploration_mode(self.run_dir, self.manifest)
        try:
            impact = read_json(self.run_dir / "cases/impact-analysis.json")
        except ValueError as exc:
            self.gaps.append("cases/impact-analysis.json 无法解析：" + str(exc))
            impact = None
        if not isinstance(impact, dict):
            self.gaps.append("缺少 cases/impact-analysis.json（影响分析未冻结）")
            return
        if mode == "light":
            from subtype_probe import verify_subtypes
            subtypes_path = next(
                (self.run_dir / rel for rel in ("cases/exploration/subtypes.json", "cases/exploration/subtype-findings.json")
                 if (self.run_dir / rel).is_file()),
                None,
            )
            if not self.need(subtypes_path is not None, "缺少 cases/exploration/subtypes.json（light 探索必须落盘存量代码枚举/子类型清单以便与决策表对账）"):
                return
            try:
                subtypes_doc = read_json(subtypes_path)
            except ValueError as exc:
                self.gaps.append(str(exc))
                return
            rows = (subtypes_doc.get("subtypes") if isinstance(subtypes_doc, dict) else None) or []
            for err in verify_subtypes(self.run_dir, rows):
                self.gaps.append("存量枚举核验：" + err)
        if mode != "deep":
            return
        objects = [row.get("objectId") for row in impact.get("objects") or [] if isinstance(row, dict)]
        checks = [row for row in impact.get("checks") or [] if isinstance(row, dict)]
        dimensions = impact.get("dimensions") or list(BASE_DIMENSIONS)
        self.need(isinstance(dimensions, list)
                  and tuple(dimensions[:len(BASE_DIMENSIONS)]) == BASE_DIMENSIONS
                  and len(set(dimensions)) == len(dimensions),
                  "影响分析的维度不能少于或替换基线六维，只能追加")
        for gap in matrix_errors(objects, checks, dimensions):
            self.gaps.append("影响分析未结论：" + gap)
        blanks = matrix_gaps(objects, checks, dimensions)
        if blanks:
            register = read_json(self.run_dir / "cases/exploration/impact-gaps.json")
            listed = {row.get("gapId") for row in (register or {}).get("gaps") or []
                      if isinstance(row, dict)} if isinstance(register, dict) else set()
            self.need(listed == {row["gapId"] for row in blanks},
                      "cases/exploration/impact-gaps.json 与实际六维空格不一致，先重跑 assemble_baseline.py impact")
        evidence = read_json(self.run_dir / "cases/exploration/evidence-check.json")
        if not self.need(isinstance(evidence, dict), "缺少 cases/exploration/evidence-check.json（先运行 verify_evidence.py）"):
            return
        self.need(evidence.get("status") == "PASSED",
                  f"探索证据未通过真实性校验：{evidence.get('failed')} 条无效证据")
        failures = [item for item in evidence.get("failures") or [] if isinstance(item, dict)]
        for item in failures[:10]:
            self.gaps.append(f"证据真实性：{item.get('id')} {item.get('reason')}（{item.get('evidenceRef')}）")

    def _assertion_quality(self) -> None:
        """断言写不出可观察结果就是用例不准，设计评审和出表前各拦一次。"""
        from assertion_check import check

        if not self._generated_cases():
            return
        for gap in check(self.run_dir)["gaps"]:
            self.gaps.append("断言质量：" + gap)

    def _pending_items(self) -> None:
        """形式化阻塞即使没有用例，也必须登记在待确认事项中。"""
        from notes_check import check, formal_blocked

        if not formal_blocked(self.manifest) and not self._generated_cases():
            return
        for gap in check(self.run_dir)["gaps"]:
            self.gaps.append("待确认事项未收口：" + gap)

    def _formal_verification(self) -> None:
        """按需形式化门禁：未启用直接放行；启用时必须有真实 TLC 运行记录且反例已落到用例。"""
        formal = (self.manifest or {}).get("gates", {}).get("formalVerification") or {}
        has_results = (self.run_dir / "formal/results.json").is_file()
        has_findings = (self.run_dir / "cases/formal/findings.json").is_file()
        if not formal and not has_results and not has_findings:
            return
        status = formal.get("status")
        refs = formal.get("evidenceRef") or []
        refs = [refs] if isinstance(refs, str) else list(refs)
        if status == "N/A" and not has_results and not has_findings:
            for ref in refs:
                self.need_file(ref, "形式化证据不存在")
            return
        self.need(status == "PASSED", "形式化验证未完成或未通过（若 TLC 未运行请保持 BLOCKED 并在待确认事项标明「未验证」）")
        for ref in refs:
            self.need_file(ref, "形式化证据不存在")
        results = read_json(self.run_dir / "formal/results.json")
        if not self.need(isinstance(results, dict) and bool(results.get("checks")),
                         "缺少 formal/results.json 或 checks 为空（禁止无真实 TLC 运行的空壳 PASSED）"):
            return
        for chk in results["checks"]:
            cid = chk.get("checkId") or "<unknown>"
            if chk.get("status") in ("UNVERIFIED", "ERROR"):
                self.gaps.append(f"形式化检查 {cid} 处于 {chk.get('status')}（未验证），不能标为 PASSED")
            self.need(isinstance(chk.get("tlcExitCode"), int) and bool(chk.get("specHash")),
                      f"形式化检查 {cid} 缺少真实 TLC 退出码或 specHash")
            self.need(isinstance(chk.get("statesDistinct"), int) and chk["statesDistinct"] >= 1,
                      f"形式化检查 {cid} 缺少有效去重状态数")
        findings_doc = read_json(self.run_dir / "cases/formal/findings.json") or {}
        findings = findings_doc.get("findings") or []
        if findings:
            cases = self._generated_cases()
            known_case_ids = {c.get("caseId") for c in cases if isinstance(c, dict)}
            for item in findings:
                if item.get("status") != "COUNTEREXAMPLE":
                    continue
                fid = item.get("findingId") or "<unknown>"
                disp = item.get("disposition")
                covered = item.get("coveredByCaseIds") or []
                self.need(disp in ("new_case_added", "reused_existing") and bool(covered),
                          f"TLC 反例 {fid} 尚未合入测试用例或标记复用（请运行 tlc_runner.py sync-cases）")
                missing = [cid for cid in covered if cid not in known_case_ids]
                self.need(not missing, f"TLC 反例 {fid} 关联的用例不存在于 cases.json：{missing}")

    def _generated_cases(self) -> list:
        """空壳运行不查断言与待确认，与覆盖门禁的空壳回退一致。"""
        cases = read_json(self.run_dir / "cases/cases.json")
        return cases if isinstance(cases, list) and cases else []

    def presentation(self) -> None:
        """评审表发布前验证固定提示词、输入输出哈希及业务文案检查。"""
        from render_review_table import load_run, presentation_issues
        from notes_check import formal_blocked, formal_note_visible, missing_combination_refs
        from decision_table import TABLE

        if not self.need(isinstance(self.manifest, dict), '缺少 manifest.json'):
            return
        self._impact_completeness()
        self._coverage_closed(for_review=True)
        self._assertion_quality()
        self._pending_items()
        round_id = str((self.manifest.get('presentation') or {}).get('round', '1'))
        if not re.fullmatch(r'[A-Za-z0-9_-]+', round_id):
            raise ValueError('展示轮次无效')
        base = f'cases/presentation/{round_id}'
        receipt = read_json(safe_path(self.run_dir, f'{base}/receipt.json'))
        if not self.need(isinstance(receipt, dict), '缺少展示任务 receipt.json'):
            return
        for key in ('agentId', 'model', 'effort', 'isolation'):
            self.need(isinstance(receipt.get(key), str) and bool(receipt[key].strip()), f'展示回执缺少 {key}')
        from render_review_table import SLICE_CAP, artifact_refs, prompt_text, slice_case_ids
        cases = read_json(self.run_dir / 'cases/cases.json')
        expected = slice_case_ids(cases) if isinstance(cases, list) and cases else []
        plan = read_json(safe_path(self.run_dir, f'{base}/plan.json')) or {}
        notes_planned = any(row.get('kind') == 'notes' for row in plan.get('slices') or [] if isinstance(row, dict))
        if receipt.get('mode') == 'from_cases':
            gen_info = (self.manifest.get('generation') or {}) if isinstance(self.manifest, dict) else {}
            gen_plan_ref = gen_info.get('planRef') or gen_info.get('planPath') or 'cases/generation/plan.json'
            gen_plan = read_json(safe_path(self.run_dir, gen_plan_ref))
            self.need(isinstance(gen_plan, dict) and receipt.get('sourceGenerationPlanHash') == digest(gen_plan),
                      'from_cases 展示回执缺少或未绑定当前生成计划指纹（sourceGenerationPlanHash）')
            task_groups = {}
            if isinstance(gen_plan, dict):
                for task in gen_plan.get('tasks') or []:
                    g = task.get('group')
                    if isinstance(g, str) and g.strip():
                        for cid in task.get('caseIds') or []:
                            task_groups[cid] = g.strip()
            content_check = read_json(safe_path(self.run_dir, f'{base}/content.json'))
            if isinstance(content_check, dict) and isinstance(cases, list):
                case_by_id = {c.get('caseId'): c for c in cases if isinstance(c, dict)}
                drifted = []
                for row in content_check.get('cases') or []:
                    cid = row.get('caseId') if isinstance(row, dict) else None
                    src = case_by_id.get(cid)
                    review = (src or {}).get('review') if isinstance(src, dict) else None
                    if not isinstance(review, dict):
                        drifted.append(f'{cid}: 源用例缺少 case.review')
                        continue
                    for field in ('title', 'fixtures', 'steps', 'expected'):
                        if row.get(field) != review.get(field):
                            drifted.append(f'{cid}.{field}')
                    expected_group = (review.get('group') or '').strip() or task_groups.get(cid, '')
                    if (row.get('group') or '').strip() != expected_group or not expected_group:
                        drifted.append(f'{cid}.group')
                self.need(not drifted, 'from_cases 展示文案与生成阶段 case.review 不一致：' + ', '.join(drifted[:8]))
        elif len(expected) > 1 or 'shards' in receipt or notes_planned:
            planned_rows = plan.get('slices') or []
            notes_rows = [row for row in planned_rows if row.get('kind') == 'notes']
            case_rows = [row for row in planned_rows if row.get('kind') != 'notes']
            planned = [row.get('caseIds') for row in case_rows]
            self.need(planned == expected, '评审表分片计划与脚本容量不一致，先运行 render_review_table.py --plan-slices')
            notes_ok = len(notes_rows) <= 1 and all(row.get('caseIds') == [] for row in notes_rows)
            if any(row.get('kind') == 'cases' for row in planned_rows):
                notes_ok = notes_ok and len(notes_rows) == 1
            self.need(notes_ok, '待确认事项必须单独成片')
            shards = receipt.get('shards')
            groups, empty, valid = [], 0, isinstance(shards, list) and all(isinstance(row, dict) for row in shards)
            if valid:
                for row in shards:
                    group = row.get('caseIds')
                    if group == []:
                        empty += 1
                        continue
                    if not isinstance(group, list) or not group or len(group) > SLICE_CAP:
                        valid = False
                        break
                    groups.append(group)
                valid = valid and empty == (1 if notes_rows else 0)
            if valid:
                for group in groups:
                    original = next((chunk for chunk in expected if group[0] in chunk), [])
                    if not original or group != original[original.index(group[0]):original.index(group[0]) + len(group)]:
                        valid = False
                        break
                valid = valid and [item for group in groups for item in group] == [item for chunk in expected for item in chunk]
            if self.need(valid,
                         '评审表应按计划逐片派发，单次产出超过一片容量'):
                for row in shards:
                    agent_id = row.get('agentId') if isinstance(row.get('agentId'), str) else ''
                    self.need(row.get('status') == 'completed' and bool(agent_id.strip()),
                              '评审表分片缺少完成回执')
                    self.need(agent_id.strip().lower() != 'coordinator',
                              '评审表分片不能由 coordinator 冒充子 Agent 回执')
        prompt_hash = hashlib.sha256(prompt_text().encode('utf-8')).hexdigest()
        self.need(receipt.get('promptHash') == prompt_hash, '固定提示词哈希不一致')
        required = artifact_refs(round_id)
        hashes = receipt.get('artifactHashes') or {}
        for ref in required:
            path = safe_path(self.run_dir, ref)
            self.need(path.is_file() and hashes.get(ref) == file_hash(path), f'展示材料缺失或哈希不一致：{ref}')
        blocked = formal_blocked(self.manifest)
        mapping = {}
        if blocked or (self.run_dir / TABLE).is_file():
            mapping = read_json(safe_path(self.run_dir, f'{base}/mapping.json')) or {}
        if blocked:
            self.need(formal_note_visible(mapping),
                      '形式化路由 BLOCKED 必须在待确认事项工作表中可见')
        visible_notes = [row for row in mapping.get('notes') or [] if isinstance(row, dict)
                         and row.get('sheet') == '待确认事项'
                         and type(row.get('row')) is int and row['row'] >= 2]
        self.gaps.extend(f'组合未知项必须在待确认事项工作表中可见：{ref}'
                         for ref in missing_combination_refs(self.run_dir, visible_notes))
        content = read_json(safe_path(self.run_dir, f'{base}/content.json'))
        if content is not None:
            for issue in presentation_issues(content, load_run(self.run_dir)):
                self.gaps.append('评审文案待处理：' + issue)
            self._impact_gaps_registered(content)

    def delivery(self) -> None:
        """命名交付物必须已发布，且与内部 cases.xlsx 同字节（publish_review.py 之后才满足）。"""
        named = []
        deliverables = self.run_dir / 'deliverables'
        if deliverables.is_dir():
            named = sorted(path for path in deliverables.glob('*.xlsx')
                           if DELIVERY_NAME.fullmatch(path.name))
        if self.need(len(named) == 1,
                     'deliverables/ 应有且只有一个「功能名称用例(V版本).xlsx」：运行 prd-to-cases/scripts/publish_review.py 发布并清理旧版本'):
            internal = safe_path(self.run_dir, 'cases/cases.xlsx')
            self.need(internal.is_file() and file_hash(named[0]) == file_hash(internal),
                      '命名交付物与 cases/cases.xlsx 不一致，重新运行 publish_review.py')

    def presentation_delivery(self) -> None:
        """展示阶段的完整门禁：评审材料绑定 + 命名交付物已发布。"""
        self.presentation()
        self.delivery()

    def publish(self, task_id=None) -> None:
        """Validate immutable approval, ownership and bytes before any publication."""
        from lifecycle import publication_inputs
        try:
            plan = read_json(safe_path(self.run_dir, "cases/scripts/plan.json"))
            tasks = [task_id] if task_id else [t["taskId"] for t in plan["tasks"]]
            self.need(bool(tasks), "脚本计划为空")
            for tid in tasks:
                self.publication = publication_inputs(self.run_dir, tid)
        except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
            self.need(False, "发布契约错误：" + str(exc))

    def review(self) -> None:
        from lifecycle import approved_cases
        for gap in verify_design_proof(self.run_dir, self.manifest):
            self.gaps.append(gap)
        try:
            approved_cases(self.run_dir, self.manifest)
        except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
            self.need(False, "审批契约错误：" + str(exc))

    def scripts(self) -> None:
        """脚本必须晚于人工评审批准，且只对着批准后的用例写。"""
        if not self.need(self.manifest is not None, "缺少 manifest.json"):
            return
        for gap in verify_design_proof(self.run_dir, self.manifest):
            self.gaps.append(gap)
        self.publish()
        try:
            from lifecycle import execution_cases
            expected = execution_cases(self.run_dir)
            self.need(read_json(self.run_dir / "cases/execution-cases.json") == expected,
                      "执行用例未绑定已发布脚本，请运行 lifecycle.py bind")
        except (ValueError, KeyError, TypeError, OSError) as exc:
            self.need(False, "已发布脚本校验失败：" + str(exc))
        cases = read_json(self.run_dir / "cases/cases.json") or []
        if not self.need(isinstance(cases, list) and bool(cases), "缺少 cases/cases.json"):
            return
        not_approved = [item.get("caseId") for item in cases if item.get("reviewStatus") != "approved"]
        self.need(not not_approved, "用例未批准不得生成脚本：" + ", ".join(not_approved[:8]))
        plan_path = (self.manifest.get("scripts") or {}).get("planRef") or "cases/scripts/plan.json"
        plan = read_json(safe_path(self.run_dir, plan_path))
        if not self.need(isinstance(plan, dict) and plan.get("tasks"), f"缺少脚本计划 {plan_path}"):
            return
        from hashlib import sha256

        approved_hash = sha256(
            json.dumps(cases, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
        ).hexdigest()
        self.need(
            plan.get("approvedCasesHash") == approved_hash,
            "脚本计划的 approvedCasesHash 与当前用例不一致（用例已被修改，需重出计划）",
        )
        missing = [t.get("taskId") for t in plan["tasks"] if not (self.run_dir / "cases/scripts" / str(t.get("taskId")) / "result.json").is_file()]
        self.need(not missing, "脚本任务缺少 result.json 回执：" + ", ".join(map(str, missing[:8])))
        approved_at = (self.manifest.get("timing", {}).get("review") or {}).get("approvedAt")
        generated_after = (self.manifest.get("scripts") or {}).get("generatedAfter")
        self.need(bool(approved_at) and bool(generated_after), "缺少评审批准时间或脚本生成时间")
        if approved_at and generated_after:
            self.need(str(generated_after) >= str(approved_at), "脚本生成时间早于人工批准时间")
        discovered = read_json(self.run_dir / "cases/discovered.txt") or []
        bound = read_json(self.run_dir / "cases/execution-cases.json") or []
        refs = {c["caseId"]: c["automationRef"] for c in bound}
        self.need(all(item.get("automationRef") == refs.get(item.get("caseId"))
                      for item in discovered if isinstance(item, dict)), "runner 入口与发布脚本不一致")
        covered = {item.get("caseId") for item in discovered if isinstance(item, dict)}
        uncovered = [item.get("caseId") for item in cases if item.get("caseId") not in covered]
        extra = sorted(covered - {item.get("caseId") for item in cases})
        self.need(not uncovered, "runner 未发现已批准用例的入口：" + ", ".join(map(str, uncovered[:8])))
        self.need(not extra, "runner 发现多余用例：" + ", ".join(map(str, extra[:8])))

    # --- 门禁四：执行与重试纪律 ---
    def execution(self) -> None:
        if not self.need(self.manifest is not None, "缺少 manifest.json"):
            return
        execution = self.manifest.get("execution") or {}
        self.need(
            execution.get("retries") == 0,
            f"manifest.execution.retries 必须为 0，实际 {execution.get('retries')!r}",
        )
        self.need(bool((self.manifest.get("execution") or {}).get("webAssistant")), "manifest.execution.webAssistant 判定缺失")
        results = read_json(self.run_dir / "results.json")
        if not self.need(results is not None, "缺少 results.json（执行事实未落盘）"):
            return
        items = results if isinstance(results, list) else results.get("results") or []
        missing = []
        for item in items:
            status = item.get("status")
            case_id = item.get("caseId") or "<no-id>"
            if status in {"failed", "error", "flaky"}:
                ref = item.get("diagnosisRef")
                if not ref:
                    missing.append(f"{case_id}: 无 diagnosisRef")
                elif not (self.run_dir / ref).is_file():
                    missing.append(f"{case_id}: diagnosisRef 文件不存在 {ref}")
            for attempt in item.get("attempts") or []:
                if not attempt.get("resultHash"):
                    missing.append(f"{case_id}: attempt 缺 resultHash")
        self.need(not missing, "执行事实缺口：" + "; ".join(missing[:10]))
        self.need_file("evidence/playwright-results.json", "缺少 runner 原始输出")

    # --- 门禁五：计时与报告 ---
    def report(self) -> None:
        if not self.need(self.manifest is not None, "缺少 manifest.json"):
            return
        timing = self.manifest.get("timing") or {}
        from timing import gaps as timing_gaps
        found, completed = timing_gaps(self.run_dir, self.manifest)
        self.need(bool(completed), "没有任何实测计时（manifest.timing 为空或全部未经计时探针）")
        for message in found:
            self.need(False, message)
        report = self.run_dir / "report.md"
        if self.need(report.is_file(), "缺少 report.md"):
            text = report.read_text(encoding="utf-8", errors="ignore")
            for token in ("计划", "执行", "通过", "门禁", "耗时"):
                self.need(token in text, f"report.md 缺少「{token}」信息")


PHASES = {
    "design": "design",
    "target": "target",
    "dispatch": "dispatch",
    "cases": "cases",
    "presentation": "presentation_delivery",
    "scripts": "scripts",
    "publish": "publish",
    "review": "review",
    "execution": "execution",
    "report": "report",
}



def close_design_total(run_dir):
    """Best effort: the delivery wall clock ends when the design gate passes; timing never fails the gate."""
    try:
        from timing import stamp
        stamp(run_dir / "manifest.json", "designTotal", "end")
    except (OSError, ValueError, json.JSONDecodeError, ImportError):
        pass


def complete_design(run_dir):
    from datetime import datetime, timezone
    from scheduler import locked, save

    with locked(run_dir / ".design.lock"):
        gate = Gate(run_dir)
        gate.design()
        if not gate.gaps:
            current = read_json(run_dir / "manifest.json")
            if current != gate.manifest:
                gate.gaps.append("manifest changed during design verification")
            else:
                hashes, proof = compute_design_proof(run_dir, current)
                completed_at = datetime.now(timezone.utc).isoformat()
                receipt_rel = "evidence/design-gate-receipt.json"
                skills = skill_hashes()
                (run_dir / receipt_rel).parent.mkdir(parents=True, exist_ok=True)
                save(run_dir / receipt_rel, {
                    "schemaVersion": 1,
                    "phase": "design",
                    "status": "PASSED",
                    "runId": current.get("runId"),
                    "completedAt": completed_at,
                    "artifactHashes": hashes,
                    "gateProof": proof,
                    "skillHashes": skills,
                })
                current["state"] = "design_completed"
                current.setdefault("gates", {})["design"] = {
                    "status": "PASSED",
                    "receiptRef": receipt_rel,
                    "gateProof": proof,
                    "completedAt": completed_at,
                    "skillHashes": skills,
                }
                save(run_dir / "manifest.json", current)
                close_design_total(run_dir)
        return gate


def main() -> int:
    parser = argparse.ArgumentParser(description="Argus 阶段门禁检查")
    parser.add_argument("run_dir", nargs="?", type=Path, help="run 目录")
    parser.add_argument("--phase", required=True, choices=sorted(PHASES), help="要检查的阶段门禁")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出")
    parser.add_argument("--complete", action="store_true", help="design 通过后保存完成状态")
    args = parser.parse_args()
    if args.complete and args.phase != "design":
        parser.error("--complete requires --phase design")
    if args.run_dir is None:
        parser.error("run_dir is required")

    run_dir = args.run_dir.expanduser().resolve()
    if not run_dir.is_dir():
        print(f"run 目录不存在：{run_dir}", file=sys.stderr)
        return 1

    try:
        if args.complete:
            gate = complete_design(run_dir)
        else:
            gate = Gate(run_dir)
            getattr(gate, PHASES[args.phase])()
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
        print(json.dumps({"phase": args.phase, "status": "BLOCKED", "gaps": [str(exc)]}, ensure_ascii=False))
        return 2

    status = "PASSED" if not gate.gaps else "BLOCKED"
    notices = [NONE_NOTICE] if args.phase == "design" and resolve_exploration_mode(run_dir, gate.manifest) == "none" else []
    if args.json:
        print(json.dumps({"phase": args.phase, "status": status, "gaps": gate.gaps, "notices": notices},
                         ensure_ascii=False, indent=2))
    else:
        print(f"[{args.phase}] {status}")
        for gap in gate.gaps:
            print(f"  - {gap}")
        for notice in notices:
            print(f"  ! {notice}")
    return 0 if status == "PASSED" else 2


if __name__ == "__main__":
    sys.exit(main())
