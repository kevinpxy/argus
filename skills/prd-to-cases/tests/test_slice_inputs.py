import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/slice_inputs.py"


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


class SliceInputsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        cases = self.root / "cases"
        write(cases / "cases.json", [
            {"caseId": "C1", "title": "甲驳回", "scenarioIds": ["S1"],
             "steps": [{"id": "S1", "action": "甲驳回"}],
             "assertions": [{"expected": "从 B0 开始"}]},
            {"caseId": "C2", "title": "乙通过", "scenarioIds": ["S2"],
             "steps": [{"id": "S2", "action": "乙通过"}],
             "assertions": [{"expected": "待办消失"}]},
        ])
        write(cases / "scenarios.json", [
            {"scenarioId": "S1", "acIds": ["AC-1"], "title": "驳回"},
            {"scenarioId": "S2", "acIds": ["AC-2"], "title": "通过"},
        ])
        write(cases / "acs.json", [
            {"acId": "AC-1", "text": "驳回后从 B0 重新审批"},
            {"acId": "AC-2", "text": "任一人通过即可"},
        ])
        write(cases / "impact-analysis.json", {
            "obligations": [
                {"obligationId": "OB-1", "acIds": ["AC-1"], "text": "路径变更",
                 "expected": "从 B0 开始", "anchors": {"start": "B0"}, "evidenceRef": "prd.md:1-2"},
                {"obligationId": "OB-2", "acIds": ["AC-2"], "text": "通过", "expected": "节点完成"},
            ],
            "sourceUnits": [
                {"unitId": "U1", "obligationIds": ["OB-1"], "sourceExcerpt": "从 B0 开始",
                 "evidenceRef": "prd.md:1-2"},
                {"unitId": "U2", "obligationIds": ["OB-2"], "sourceExcerpt": "通过即可",
                 "evidenceRef": "prd.md:3-3"},
            ],
            "checks": [{"checkId": "C", "reason": "整份影响分析不该进任务包"}],
        })

    def tearDown(self):
        self.tmp.cleanup()

    def test_review_packet_keeps_only_the_assigned_case(self):
        plan = self.root / "cases/presentation/1/plan.json"
        write(plan, {"slices": [
            {"name": "01", "kind": "cases", "caseIds": ["C1"],
             "output": "cases/presentation/1/slices/01/content.json", "checkCommand": "echo ok"},
            {"name": "notes", "kind": "notes", "caseIds": [],
             "output": "cases/presentation/1/slices/notes/content.json"},
        ]})
        result = subprocess.run([sys.executable, str(SCRIPT), str(self.root), "--plan", str(plan)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout)
        text = (self.root / "cases/presentation/1/slices/01/input.md").read_text(encoding="utf-8")
        self.assertIn("甲驳回", text)
        self.assertNotIn("乙通过", text)
        self.assertNotIn("整份影响分析不该进任务包", text)
        self.assertIn("B0", text)
        self.assertIn("prd.md:1-2", text)
        notes = (self.root / "cases/presentation/1/slices/notes/input.md").read_text(encoding="utf-8")
        self.assertNotIn("整份影响分析不该进任务包", notes)

    def prepared_generation(self, dimension_key="variables"):
        sys.path.insert(0, str(SCRIPT.parent))
        import slice_inputs
        write(self.root / "cases/decision-table.json", {
            "schemaVersion": 1,
            dimension_key: [{"name": "入口", "values": ["默认"]}],
            "rows": [{"when": {"入口": "默认"}, "disposition": "covered", "scenarios": ["S1"]}],
        })
        plan = self.root / "cases/generation/plan.json"
        write(plan, {"schemaVersion": 1, "runId": "run", "phase": "cases", "inputHash": "a" * 64,
                     "baselineHash": "b" * 64, "scenarioIds": ["S1"], "tasks": [{"taskId": "G1",
                     "caseIds": ["C1"], "scenarioIds": ["S1"], "acIds": ["AC-1"],
                     "dependsOn": [], "outputFiles": ["cases.json"]}]})
        report = slice_inputs.build(self.root, plan)
        return plan, report

    def test_generation_packet_accepts_current_decision_dimensions(self):
        plan, report = self.prepared_generation("dimensions")
        self.assertEqual(report["planHash"], json.loads((plan.parent / "state.json").read_text())["planHash"])
        self.assertTrue((plan.parent / "inputs/G1.md").is_file())

    def test_generation_packet_freezes_plan_state_without_code_evidence_gate(self):
        plan_path, report = self.prepared_generation()
        import generation, slice_inputs
        plan = json.loads(plan_path.read_text()); state_path = plan_path.parent / "state.json"
        state = json.loads(state_path.read_text())
        self.assertEqual(state["planHash"], generation.digest(plan))
        self.assertEqual(report["planHash"], state["planHash"])
        self.assertIn("frozen/decision-table.json", plan["inputArtifacts"])
        text = (plan_path.parent / "inputs/G1.md").read_text()
        self.assertIn("expected≤10", text)
        self.assertEqual(slice_inputs.build(self.root, plan_path)["planHash"], report["planHash"])
        worker = plan_path.parent / "G1/1"; worker.mkdir(parents=True)
        case = {"schemaVersion": 1, "caseId": "C1", "scenarioIds": ["S1"], "title": "提交申请",
                "suite": "ui", "priority": "P0", "fixtures": [], "reviewStatus": "draft",
                "steps": [{"id": "s1", "action": "提交申请", "evidenceRefs": ["prd.md:1-2"]}],
                "assertions": [{"stepId": "s1", "expected": "申请已提交", "evidenceRefs": ["prd.md:1-2"]}]}
        write(worker / "cases.json", [case])
        generation.seal(plan, state, plan_path.parent, "G1", [])
        self.assertEqual(generation.evaluate(plan, state, plan_path.parent)["status"], "PASSED")
        self.assertTrue((worker / "result.json").is_file())

    def test_packet_retry_rejects_changed_files_and_stale_state(self):
        plan_path, _ = self.prepared_generation()
        import slice_inputs
        packet = plan_path.parent / "inputs/G1.md"
        packet.write_text(packet.read_text() + "modified")
        before = plan_path.read_bytes()
        with self.assertRaisesRegex(ValueError, "publication conflicts"):
            slice_inputs.build(self.root, plan_path)
        self.assertEqual(plan_path.read_bytes(), before)
        packet.unlink()
        state_path = plan_path.parent / "state.json"
        state = json.loads(state_path.read_text()); state["planHash"] = "f" * 64; write(state_path, state)
        with self.assertRaisesRegex(ValueError, "stale generation state"):
            slice_inputs.build(self.root, plan_path)
        self.assertEqual(plan_path.read_bytes(), before)
        self.assertFalse(packet.exists())

    def test_generation_task_over_four_cases_is_refused(self):
        plan = self.root / "cases/generation/plan.json"
        write(plan, {"tasks": [{
            "taskId": "G1", "caseIds": [f"C{i}" for i in range(5)],
            "scenarioIds": ["S1"], "dependsOn": [], "outputFiles": ["cases.json"],
        }]})
        result = subprocess.run([sys.executable, str(SCRIPT), str(self.root), "--plan", str(plan)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("超过 4 条", result.stdout)
        self.assertFalse((self.root / "cases/generation/inputs/G1.md").exists())

    def test_presentation_skeleton_marks_empty_review_group_as_placeholder(self):
        sys.path.insert(0, str(SCRIPT.parent))
        import slice_inputs
        cases = [{
            "caseId": "C1",
            "steps": [{"id": "S1", "action": "打开设置"}],
            "assertions": [{"stepId": "S1", "expected": "开关关闭"}],
            "review": {
                "caseId": "C1", "group": "", "title": "开关默认关闭",
                "fixtures": ["新建模型"], "steps": ["打开设置"], "expected": ["开关关闭"],
                "stepSources": [["S1"]], "expectedSources": [[0]],
            },
        }]
        md = slice_inputs.business_markdown("分片 01", "check_cmd", cases, [], [], [], [])
        skeleton_section = md.split("## 输出映射骨架")[1]
        self.assertIn('"group": "填写业务分组"', skeleton_section)
        self.assertNotIn('"group": ""', skeleton_section)

    def test_generation_refuses_missing_obligations_or_decision_table(self):
        import slice_inputs
        plan = self.root / "cases/generation/plan.json"
        write(plan, {"schemaVersion": 1, "runId": "run", "inputHash": "a" * 64, "baselineHash": "b" * 64,
                     "scenarioIds": ["S1"], "tasks": [{"taskId": "G1", "caseIds": ["C1"],
                     "scenarioIds": ["S1"], "acIds": ["AC-1"], "dependsOn": [], "outputFiles": ["cases.json"]}]})
        # 1. Missing decision-table.json
        with self.assertRaisesRegex(ValueError, "decision-table.json"):
            slice_inputs.build(self.root, plan)
        # 2. Empty obligations
        write(self.root / "cases/decision-table.json", {"schemaVersion": 1, "variables": [{"name": "x", "values": ["1"]}], "rows": [{"when": {"x": "1"}, "disposition": "covered", "scenarios": ["S1"]}]})
        write(self.root / "cases/impact-analysis.json", {"obligations": [], "sourceUnits": [], "checks": []})
        with self.assertRaisesRegex(ValueError, "obligations"):
            slice_inputs.build(self.root, plan)

    def test_notes_markdown_includes_open_handoffs(self):
        import slice_inputs
        write(self.root / "cases/impact-analysis.json", {
            "obligations": [],
            "handoffs": [{"handoffId": "H1", "receiver": "", "path": "CRM状态展示", "question": "CRM驳回状态是否同步展示？"}],
        })
        md = slice_inputs.notes_markdown(self.root, "")
        self.assertIn("未闭合跨模块探索交接", md)
        self.assertIn("H1", md)

    def test_generation_packet_injects_matching_formal_findings(self):
        import slice_inputs
        write(self.root / "cases/formal/findings.json", {
            "schemaVersion": 1,
            "findings": [
                {"findingId": "FV-1", "checkId": "refund-race", "acIds": ["AC-1"],
                 "scenarioIds": ["S1"], "violatedRule": "NoDoubleRefund",
                 "summary": "重试与回调交错导致重复退款"},
                {"findingId": "FV-2", "checkId": "other", "acIds": ["AC-99"],
                 "scenarioIds": ["S99"], "summary": "无关发现"},
            ],
        })
        plan_path, _ = self.prepared_generation()
        plan = json.loads(plan_path.read_text())
        self.assertIn("frozen/formal-findings.json", plan["inputArtifacts"])
        text = (plan_path.parent / "inputs/G1.md").read_text(encoding="utf-8")
        self.assertIn("形式化验证反例与交错约束", text)
        self.assertIn("FV-1", text)
        self.assertIn("NoDoubleRefund", text)
        self.assertNotIn("FV-2", text)

    def test_generation_packet_compacts_source_units(self):
        write(self.root / "cases/impact-analysis.json", {
            "obligations": [
                {"obligationId": "OB-1", "acIds": ["AC-1"], "text": "路径变更", "expected": "从 B0 开始"},
            ],
            "sourceUnits": [
                {"schemaVersion": 1, "unitId": "U1", "sourceIds": ["PRD"], "obligationIds": ["OB-1"],
                 "disposition": "covered", "sourceExcerpt": "从 B0 开始", "evidenceRef": "prd.md:1-2",
                 "reviewRef": "cases/source-collection/PRD/results/001.json",
                 "originalLocator": {"page": 1, "line": 1}},
                {"schemaVersion": 1, "unitId": "U-NA", "obligationIds": [], "disposition": "not_applicable",
                 "sourceExcerpt": "目录标题噪音", "evidenceRef": "prd.md:99-99"},
            ],
        })
        plan_path, _ = self.prepared_generation()
        text = (plan_path.parent / "inputs/G1.md").read_text(encoding="utf-8")
        self.assertIn("从 B0 开始", text)
        self.assertIn("prd.md:1-2", text)
        self.assertNotIn("reviewRef", text)
        self.assertNotIn("originalLocator", text)
        self.assertNotIn("目录标题噪音", text)

    def test_generation_packet_inlines_tsv_contract_and_excludes_merged_cases(self):
        write(self.root / "cases/cases.json", [{
            "schemaVersion": 1, "caseId": "C1", "scenarioIds": ["S1"], "title": "旧合并用例标题不应混入输入包",
            "suite": "ui", "priority": "P0", "fixtures": [], "reviewStatus": "draft",
            "steps": [{"id": "s1", "action": "旧动作", "evidenceRefs": ["prd.md:1"]}],
            "assertions": [{"stepId": "s1", "expected": "旧预期", "evidenceRefs": ["prd.md:1"]}],
        }])
        plan_path, _ = self.prepared_generation()
        text = (plan_path.parent / "inputs/G1.md").read_text(encoding="utf-8")
        self.assertNotIn("旧合并用例标题不应混入输入包", text)
        self.assertIn("一次写对执行契约（禁止读取 scripts/*.py 源码）", text)
        self.assertIn("caseId\tscenarioId\ttitle\tpriority\tsuite\tspec\tfixtures\tstepId\tkind\taction\texpected\texemption\tevidence\tassertionEvidence", text)
        self.assertIn("emit_cases.py", text)
        self.assertIn("--seal G1", text)


if __name__ == "__main__":
    unittest.main()
