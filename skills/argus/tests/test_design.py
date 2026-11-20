import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import sys

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import phase_gate
from timing import SOURCE


class DesignCompletionTest(unittest.TestCase):
    def test_design_rejects_wrong_queue_and_changed_source(self):
        import scheduler
        from contextlib import ExitStack
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            run = Path(tmp).resolve()
            manifest = {"runId": "r", "gates": {"formalVerification": {
                "status": "N/A", "evidenceRef": "formal.md"}}, "timing": {}}
            (run / "formal.md").write_text("not applicable")
            for stage, ref in (("exploration", "cases/exploration/plan.json"),
                               ("generation", "cases/generation/plan.json"),
                               ("presentation", "cases/presentation/1/plan.json")):
                source = ({"tasks": [{"taskId": "one", "attempt": 1, "objectIds": ["O1"]}]}
                          if stage == "exploration" else
                          {"tasks": [{"taskId": "one", "outputFiles": ["cases.json"]}]}
                          if stage == "generation" else
                          {"slices": [{"name": "one", "output": "one.json"}]})
                source_path = run / ref
                source_path.parent.mkdir(parents=True)
                source_path.write_text(json.dumps(source))
                plan = scheduler.design_plan(source, "r", 1)
                plan.update(timingRun=str(run), timingStage=stage)
                plan_path, state_path = run / f"{stage}.json", run / f"{stage}.state.json"
                plan_path.write_text(json.dumps(plan))
                state_path.write_text(json.dumps({"planHash": scheduler.digest(plan), "tasks": {
                    "one": {"status": "completed", "startedAt": 100.1234567,
                            "finishedAt": 104.1234567, "attempt": 1}}, "history": []}))
                if stage != "exploration":
                    artifact = (source_path.parent / "one/1/cases.json"
                                if stage == "generation" else run / "one.json")
                    artifact.parent.mkdir(parents=True, exist_ok=True)
                    artifact.write_text("{}")
                from datetime import datetime, timezone
                manifest["timing"][stage] = {
                    "source": SOURCE,
                    "startedAt": datetime.fromtimestamp(100.1234567, timezone.utc).isoformat(),
                    "endedAt": datetime.fromtimestamp(104.1234567, timezone.utc).isoformat(),
                    "queueStateRef": str(state_path), "queuePlanRef": str(plan_path)}
            for stage in ("input", "evidence"):
                manifest["timing"][stage] = {"source": SOURCE,
                                              "startedAt": "2026-01-01T00:00:00+00:00",
                                              "endedAt": "2026-01-01T00:00:01+00:00"}
            (run / "manifest.json").write_text(json.dumps(manifest))
            stack.enter_context(patch("verify_all.draft_gaps", return_value=[]))
            stack.enter_context(patch("verify_all.case_gates", return_value={}))
            for method in ("dispatch", "_assertion_quality", "_pending_items", "presentation_delivery"):
                stack.enter_context(patch.object(phase_gate.Gate, method, return_value=None))
            gate = phase_gate.Gate(run)
            gate.design()
            self.assertEqual(gate.gaps, [])
            import os
            os.utime(run / "one.json", (99, 99))
            gate = phase_gate.Gate(run)
            gate.design()
            self.assertTrue(any("presentation 分片产物缺失或早于领取" in gap for gap in gate.gaps))
            os.utime(run / "one.json", None)
            # 计时缺失或记为 unknown 只代表耗时未知，不阻断用例交付。
            for stage in ("input", "exploration", "generation", "evidence", "presentation"):
                with self.subTest(missing_timing=stage):
                    saved = manifest["timing"][stage]
                    for slot in ({k: v for k, v in saved.items() if k not in ("source", "startedAt", "endedAt")},
                                 {"status": "unknown", "reason": "未测"}):
                        manifest["timing"][stage] = slot
                        (run / "manifest.json").write_text(json.dumps(manifest))
                        gate = phase_gate.Gate(run)
                        gate.design()
                        self.assertEqual(gate.gaps, [])
                    manifest["timing"][stage] = saved
            # 去掉全部时间戳后，分片队列回执的完整性仍须核对。
            for slot in manifest["timing"].values():
                for key in ("source", "startedAt", "endedAt"):
                    slot.pop(key, None)
            (run / "manifest.json").write_text(json.dumps(manifest))
            state_path = run / "generation.state.json"
            state = json.loads(state_path.read_text())
            state["tasks"]["other"] = state["tasks"].pop("one")
            state_path.write_text(json.dumps(state))
            gate = phase_gate.Gate(run)
            gate.design()
            self.assertTrue(any("任务集合" in gap for gap in gate.gaps))
            source_path = run / "cases/presentation/1/plan.json"
            source_path.write_text(json.dumps({"slices": [{"name": "changed", "output": "two.json"}]}))
            gate = phase_gate.Gate(run)
            gate.design()
            self.assertTrue(any("当前分片计划" in gap for gap in gate.gaps))

    def test_completion_preserves_fields_and_blocks_missing_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp).resolve()
            manifest = run / "manifest.json"
            original = {"state": "design_in_progress", "runId": "r"}
            manifest.write_text(json.dumps(original))
            with patch.object(phase_gate.Gate, "design", lambda gate: gate.gaps.append("missing evidence")):
                self.assertTrue(phase_gate.complete_design(run).gaps)
            self.assertEqual(json.loads(manifest.read_text()), original)
            with patch.object(phase_gate.Gate, "design", lambda gate: None):
                self.assertFalse(phase_gate.complete_design(run).gaps)
            saved = json.loads(manifest.read_text())
            self.assertEqual(saved["state"], "design_completed")
            self.assertEqual(saved["runId"], "r")
            self.assertEqual(saved["gates"]["design"]["status"], "PASSED")

    def test_on_demand_formal_gate_skips_when_unused_and_enforces_real_evidence_when_used(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp).resolve()
            (run / "manifest.json").write_text(json.dumps({"runId": "r1", "gates": {}}))
            gate = phase_gate.Gate(run)
            gate._formal_verification()
            self.assertEqual(gate.gaps, [])

            # Fake PASSED without formal/results.json is blocked
            (run / "manifest.json").write_text(json.dumps({
                "runId": "r1",
                "gates": {"formalVerification": {"status": "PASSED", "evidenceRef": "formal/results.json"}},
            }))
            gate = phase_gate.Gate(run)
            gate._formal_verification()
            self.assertTrue(any("formal/results.json" in g for g in gate.gaps), gate.gaps)

            # Real formal/results.json + pending counterexample is blocked until synced to real cases
            (run / "formal").mkdir()
            (run / "formal/results.json").write_text(json.dumps({
                "schemaVersion": 1,
                "checks": [{"checkId": "c1", "status": "COUNTEREXAMPLE", "tlcExitCode": 12,
                            "specHash": "abc", "statesDistinct": 6}],
            }))
            (run / "cases/formal").mkdir(parents=True)
            (run / "cases/formal/findings.json").write_text(json.dumps({
                "schemaVersion": 1,
                "findings": [{"findingId": "FV-c1", "checkId": "c1", "status": "COUNTEREXAMPLE",
                              "disposition": "pending_case", "coveredByCaseIds": []}],
            }))
            gate = phase_gate.Gate(run)
            gate._formal_verification()
            self.assertTrue(any("FV-c1" in g for g in gate.gaps), gate.gaps)

            # Once synced to a real case in cases.json, gate passes
            (run / "cases/cases.json").write_text(json.dumps([{"caseId": "C-FV-1"}]))
            (run / "cases/formal/findings.json").write_text(json.dumps({
                "schemaVersion": 1,
                "findings": [{"findingId": "FV-c1", "checkId": "c1", "status": "COUNTEREXAMPLE",
                              "disposition": "new_case_added", "coveredByCaseIds": ["C-FV-1"]}],
            }))
            gate = phase_gate.Gate(run)
            gate._formal_verification()
            self.assertEqual(gate.gaps, [])

    def test_fast_path_init_plan_emit_from_cases_and_design_complete(self):
        import subprocess
        prd_scripts = Path(__file__).resolve().parents[2] / "prd-to-cases/scripts"
        argus_scripts = Path(__file__).resolve().parents[1] / "scripts"
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / "run-fast"
            cases_dir = run / "cases"
            (cases_dir / "sources").mkdir(parents=True)
            prd = cases_dir / "sources/prd.md"
            prd.write_text("# 审批配置 V1.0\n\n| 版本 | 日期 | 说明 |\n| --- | --- | --- |\n| V1.0 | 2026-11-19 | 初始版本 |\n\n1. 开关默认关闭。\n2. 驳回后可选择继续审批。\n", encoding="utf-8")
            import hashlib
            prd_hash = hashlib.sha256(prd.read_bytes()).hexdigest()
            (run / "manifest.json").write_text(json.dumps({
                "schemaVersion": 1, "runId": "run-fast", "projectId": "p",
                "state": "design_in_progress", "explorationMode": "none",
                "explorationNoneReason": "纯新增配置项，PRD 已含完整 AC，无存量链路",
                "scope": {"feature": "审批配置"},
                "versions": {"repoBaseline": {"branch": "main", "sha": "a" * 40}, "runConfigHash": "b" * 64},
                "timing": {
                    "input": {
                        "startedAt": "2026-11-19T10:00:00+00:00",
                        "endedAt": "2026-11-19T10:00:10+00:00",
                        "wallMs": 10000.0,
                        "source": "timing.py",
                    }
                },
            }, ensure_ascii=False), encoding="utf-8")
            (cases_dir / "acs.json").write_text(json.dumps([
                {"acId": "AC-1", "text": "开关默认关闭", "sourceId": "PRD", "sourceHash": prd_hash, "sourceRef": "run://cases/sources/prd.md:7-7"},
                {"acId": "AC-2", "text": "驳回后可继续审批", "sourceId": "PRD", "sourceHash": prd_hash, "sourceRef": "run://cases/sources/prd.md:8-8"},
            ], ensure_ascii=False), encoding="utf-8")
            (cases_dir / "scenarios.json").write_text(json.dumps([
                {"scenarioId": "S1", "acIds": ["AC-1"], "title": "开关默认关闭"},
                {"scenarioId": "S2", "acIds": ["AC-2"], "title": "驳回后继续审批"},
            ], ensure_ascii=False), encoding="utf-8")
            (cases_dir / "impact-analysis.json").write_text(json.dumps({
                "schemaVersion": 1, "explorationMode": "none",
                "sources": [{"sourceId": "PRD", "sourceHash": prd_hash, "sourceRef": "run://cases/sources/prd.md"}],
                "obligations": [
                    {"obligationId": "OB-1", "acIds": ["AC-1"], "text": "开关默认关闭", "expected": "默认关闭", "evidenceRef": "run://cases/sources/prd.md:7-7"},
                    {"obligationId": "OB-2", "acIds": ["AC-2"], "text": "驳回后继续审批", "expected": "从驳回节点继续", "evidenceRef": "run://cases/sources/prd.md:8-8"},
                ],
                "sourceUnits": [
                    {"unitId": "U1", "obligationIds": ["OB-1"], "sourceExcerpt": "开关默认关闭。", "evidenceRef": "run://cases/sources/prd.md:7-7", "disposition": "covered"},
                    {"unitId": "U2", "obligationIds": ["OB-2"], "sourceExcerpt": "驳回后可选择继续审批。", "evidenceRef": "run://cases/sources/prd.md:8-8", "disposition": "covered"},
                ],
            }, ensure_ascii=False), encoding="utf-8")
            (cases_dir / "decision-table.json").write_text(json.dumps({
                "schemaVersion": 1,
                "dimensions": [{"name": "能力开关", "values": ["关闭", "开启"]}],
                "rows": [
                    {"values": {"能力开关": "关闭"}, "status": "covered", "scenarios": ["S1"], "expected": "开关默认关闭"},
                    {"values": {"能力开关": "开启"}, "status": "covered", "scenarios": ["S2"], "expected": "驳回后从当前节点继续审批"},
                ],
            }, ensure_ascii=False), encoding="utf-8")
            (cases_dir / "notes.json").write_text(json.dumps({"notes": []}, ensure_ascii=False), encoding="utf-8")

            spec_path = run / "group-spec.json"
            spec_path.write_text(json.dumps({"tasks": [
                {"taskId": "gen-01", "group": "配置与流转", "scenarioIds": ["S1", "S2"], "caseIds": ["CASE-01", "CASE-02"]},
            ]}, ensure_ascii=False), encoding="utf-8")

            # 1. init-plan + queue
            r = subprocess.run([sys.executable, str(prd_scripts / "generation.py"), "init-plan",
                                "--run", str(run), "--spec", str(spec_path), "--init-queue"],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            init_info = json.loads(r.stdout)

            # 2. scheduler claim -> emit_cases --group -> seal -> scheduler finish
            leases = run / ".leases.json"
            qplan, qstate = init_info["queuePlan"], init_info["queueState"]
            r_claim = subprocess.run([sys.executable, str(argus_scripts / "scheduler.py"), qplan, qstate, "claim",
                                      "--leases", str(leases), "--worker", "w1"], capture_output=True, text=True)
            self.assertEqual(r_claim.returncode, 0, r_claim.stdout + r_claim.stderr)
            claim = json.loads(r_claim.stdout)

            tsv = cases_dir / "generation/gen-01.rows.tsv"
            tsv.write_text(
                "caseId\tscenarioId\ttitle\tpriority\tsuite\tspec\tfixtures\tstepId\tkind\taction\texpected\texemption\tevidence\tassertionEvidence\n"
                "CASE-01\tS1\t模型设置默认关闭继续审批开关\tP0\tui\t\t配置人已登录\tS1-1\taction\t打开模型更多设置页面\t继续审批开关展示为关闭状态\t\trun://cases/sources/prd.md:7-7\trun://cases/sources/prd.md:7-7\n"
                "CASE-02\tS2\t驳回后再次提交从当前节点继续\tP0\tui\t\t模型已开启开关且单据被驳回\tS2-1\taction\t申请人修改后再次提交审批\t单据直接回到原驳回节点继续审批\t\trun://cases/sources/prd.md:8-8\trun://cases/sources/prd.md:8-8\n",
                encoding="utf-8",
            )
            out_cases = cases_dir / "generation/gen-01/1/cases.json"
            r_emit = subprocess.run([sys.executable, str(prd_scripts / "emit_cases.py"), "--tsv", str(tsv),
                                     "--ac-ids", "AC-1,AC-2", "--group", "配置与流转", "--out", str(out_cases)],
                                    capture_output=True, text=True)
            self.assertEqual(r_emit.returncode, 0, r_emit.stdout + r_emit.stderr)
            (cases_dir / "generation/gen-01/1/notes.md").write_text("无待确认事项\n", encoding="utf-8")

            r_seal = subprocess.run([sys.executable, str(prd_scripts / "generation.py"),
                                     init_info["plan"], init_info["state"], "--root", str(cases_dir / "generation"),
                                     "--seal", "gen-01", "--gaps", "[]"], capture_output=True, text=True)
            self.assertEqual(r_seal.returncode, 0, r_seal.stdout + r_seal.stderr)
            r_fin = subprocess.run([sys.executable, str(argus_scripts / "scheduler.py"), qplan, qstate, "finish",
                                    "--leases", str(leases), "--task", "gen-01", "--token", claim["token"],
                                    "--outcome", "completed", "--stopped",
                                    "--evidence", str(cases_dir / "generation/gen-01/1/result.json")],
                                   capture_output=True, text=True)
            self.assertEqual(r_fin.returncode, 0, r_fin.stdout + r_fin.stderr)

            r_merge = subprocess.run([sys.executable, str(prd_scripts / "generation.py"),
                                      init_info["plan"], init_info["state"], "--root", str(cases_dir / "generation"),
                                      "--merge", str(cases_dir / "cases.json")], capture_output=True, text=True)
            self.assertEqual(r_merge.returncode, 0, r_merge.stdout + r_merge.stderr)

            manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
            manifest["generation"] = {"planRef": "cases/generation/plan.json", "stateRef": "cases/generation/state.json",
                                      "planHash": init_info["planHash"], "mergedFrom": ["gen-01"]}
            (run / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

            # 3. expand decision table -> render_review_table --from-cases -> publish_review
            r_exp = subprocess.run([sys.executable, str(prd_scripts / "decision_table.py"), "expand", str(run)],
                                   capture_output=True, text=True)
            self.assertEqual(r_exp.returncode, 0, r_exp.stdout + r_exp.stderr)
            r_ren = subprocess.run([sys.executable, str(prd_scripts / "render_review_table.py"), str(run), "--from-cases"],
                                   capture_output=True, text=True)
            self.assertEqual(r_ren.returncode, 0, r_ren.stdout + r_ren.stderr)
            r_pub = subprocess.run([sys.executable, str(prd_scripts / "publish_review.py"), str(run),
                                    "--feature", "审批配置", "--source-id", "PRD"], capture_output=True, text=True)
            self.assertEqual(r_pub.returncode, 0, r_pub.stdout + r_pub.stderr)

            # 4. phase_gate --phase design --complete MUST PASS without spawning any presentation subagents!
            r_gate = subprocess.run([sys.executable, str(argus_scripts / "phase_gate.py"), str(run),
                                     "--phase", "design", "--complete"], capture_output=True, text=True)
            self.assertEqual(r_gate.returncode, 0, r_gate.stdout + r_gate.stderr)
            self.assertIn("PASSED", r_gate.stdout)
            self.assertIn("explorationMode=none，未做源码探索", r_gate.stdout)
            receipt = json.loads((run / "evidence/design-gate-receipt.json").read_text(encoding="utf-8"))
            self.assertEqual(set(receipt["skillHashes"]), {"argus", "prd-to-cases"})
            self.assertEqual(json.loads((run / "manifest.json").read_text(encoding="utf-8"))["gates"]["design"]["skillHashes"],
                             receipt["skillHashes"])

            # explorationMode=none 不写理由时 design 门禁阻断
            manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
            manifest.pop("explorationNoneReason")
            (run / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
            gate = phase_gate.Gate(run)
            gate.design()
            self.assertTrue(any("explorationNoneReason" in g for g in gate.gaps), gate.gaps)
            (run / "manifest.json").write_text(json.dumps(dict(manifest, explorationNoneReason="纯新增"), ensure_ascii=False), encoding="utf-8")

            # 5. Tampering content.json breaks from_cases integrity check
            content_path = cases_dir / "presentation/1/content.json"
            tampered = json.loads(content_path.read_text(encoding="utf-8"))
            tampered["cases"][0]["title"] = "被私自篡改的标题"
            content_path.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
            gate = phase_gate.Gate(run)
            gate.presentation()
            self.assertTrue(any("from_cases 展示文案与生成阶段 case.review 不一致" in g for g in gate.gaps), gate.gaps)

    def test_coverage_closed_ignores_history_baseline_from_older_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "proj"
            prev_run = project_dir / "runs/prev-run"
            curr_run = project_dir / "runs/curr-run"
            (prev_run / "deliverables").mkdir(parents=True)
            prev_xlsx = prev_run / "deliverables/功能用例(V0.1).xlsx"
            from openpyxl import Workbook
            wb = Workbook()
            ws = wb.active
            ws.title = "用例主表"
            ws.append(["场景名称", "用例标题", "前置条件", "操作步骤", "预期结果", "测试结果"])
            ws.append(["开关", "历史版本标题", "已登录", "打开设置", "显示关闭", "未测试"])
            wb.save(prev_xlsx)

            (curr_run / "cases").mkdir(parents=True)
            (curr_run / "manifest.json").write_text(json.dumps({
                "runId": "curr-run",
                "cases": {"historyBaseline": "runs/prev-run/deliverables/功能用例(V0.1).xlsx"},
            }, ensure_ascii=False), encoding="utf-8")
            (curr_run / "cases/acs.json").write_text(json.dumps([{"acId": "AC-1"}]), encoding="utf-8")
            (curr_run / "cases/scenarios.json").write_text(json.dumps([{"scenarioId": "S1", "acIds": ["AC-1"]}]), encoding="utf-8")
            (curr_run / "cases/cases.json").write_text(json.dumps([{
                "caseId": "C1", "scenarioIds": ["S1"], "title": "默认关闭", "priority": "P0",
                "steps": [{"id": "s1", "action": "打开设置"}], "assertions": [{"stepId": "s1", "expected": "显示关闭"}],
            }], ensure_ascii=False), encoding="utf-8")
            (curr_run / "cases/sources").mkdir()
            (curr_run / "cases/sources/prd.md").write_text("开关默认关闭\n", encoding="utf-8")
            (curr_run / "cases/impact-analysis.json").write_text(json.dumps({
                "sourceUnits": [{"unitId": "U1", "disposition": "covered", "obligationIds": ["OB-1"],
                                 "evidenceRef": "cases/sources/prd.md:1"}],
                "obligations": [{"obligationId": "OB-1", "acIds": ["AC-1"]}],
            }), encoding="utf-8")
            (curr_run / "cases/coverage-matrix.json").write_text(json.dumps({
                "dimensions": [{"name": "开关", "values": ["关闭", "开启"]}],
                "cells": [
                    {"values": {"开关": "关闭"}, "status": "covered", "caseIds": ["C1"]},
                    {"values": {"开关": "开启"}, "status": "not_applicable", "reason": "本测试仅验证关闭"},
                ],
            }, ensure_ascii=False), encoding="utf-8")

            gate = phase_gate.Gate(curr_run)
            gate._coverage_closed(for_review=True)
            self.assertEqual(gate.gaps, [])
