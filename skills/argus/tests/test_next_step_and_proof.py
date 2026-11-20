import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ARGUS_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(ARGUS_SCRIPTS))

import next_step
import phase_gate


def write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=2) if not isinstance(data, str) else data
    path.write_text(text, encoding="utf-8")


class NextStepAndProofTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_verify_design_proof_catches_handwritten_manifest(self):
        manifest = {
            "schemaVersion": 1,
            "runId": "r1",
            "projectId": "p1",
            "state": "design_completed",
            "gates": {"design": {"status": "PASSED"}},
        }
        write(self.run_dir / "manifest.json", manifest)
        gaps = phase_gate.verify_design_proof(self.run_dir, manifest)
        self.assertTrue(gaps)
        self.assertIn("gate", gaps[0].lower())

    def test_complete_design_writes_receipt_and_passes_proof(self):
        manifest = {
            "schemaVersion": 1,
            "runId": "r1",
            "projectId": "p1",
            "state": "in_progress",
            "presentation": {"round": "1"},
        }
        write(self.run_dir / "manifest.json", manifest)
        write(self.run_dir / "cases/cases.json", [{"caseId": "C1"}])
        write(self.run_dir / "cases/presentation/1/receipt.json", {"status": "PASSED"})
        with patch.object(phase_gate.Gate, "design", return_value=None):
            gate = phase_gate.complete_design(self.run_dir)
        self.assertEqual(gate.gaps, [])
        saved = json.loads((self.run_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["state"], "design_completed")
        self.assertTrue(saved["gates"]["design"]["gateProof"])
        self.assertTrue((self.run_dir / "evidence/design-gate-receipt.json").is_file())
        self.assertEqual(phase_gate.verify_design_proof(self.run_dir, saved), [])

        # Tampering an artifact invalidates the proof
        write(self.run_dir / "cases/cases.json", [{"caseId": "C1"}, {"caseId": "C2"}])
        gaps = phase_gate.verify_design_proof(self.run_dir, saved)
        self.assertTrue(gaps)
        self.assertIn("gateProof", gaps[0])

    def test_next_step_guides_stages_and_blocks_bypass(self):
        write(self.run_dir / "manifest.json", {"runId": "r1", "projectId": "p1"})
        report = next_step.inspect_run(self.run_dir)
        self.assertEqual(report["currentStage"], "source_selection")
        self.assertEqual(report["status"], "NEXT")

        write(self.run_dir / "scripts/build_cases.py", "# bypass\n")
        blocked = next_step.inspect_run(self.run_dir)
        self.assertEqual(blocked["status"], "BLOCKED")
        self.assertTrue(blocked["warnings"])

    def test_next_step_routes_none_light_and_deep_exploration_modes(self):
        write(self.run_dir / "cases/source-selection.json", {"selected": ["PRD"]})
        write(self.run_dir / "cases/acs.json", [{"acId": "AC-1"}])

        # none mode skips exploration directly to impact_analysis
        write(self.run_dir / "manifest.json", {"runId": "r1", "projectId": "p1", "explorationMode": "none"})
        none_rep = next_step.inspect_run(self.run_dir)
        self.assertEqual(none_rep["currentStage"], "impact_analysis")

        # light mode (default) asks for exploration.md and subtypes.json
        write(self.run_dir / "manifest.json", {"runId": "r1", "projectId": "p1", "explorationMode": "light"})
        light_rep = next_step.inspect_run(self.run_dir)
        self.assertEqual(light_rep["currentStage"], "exploration")
        self.assertEqual(light_rep["missing"], ["cases/exploration.md", "cases/exploration/subtypes.json"])

        # deep mode requires both exploration.md and evidence-check.json
        write(self.run_dir / "manifest.json", {"runId": "r1", "projectId": "p1", "explorationMode": "deep"})
        deep_rep = next_step.inspect_run(self.run_dir)
        self.assertEqual(deep_rep["currentStage"], "exploration")
        self.assertIn("cases/exploration/evidence-check.json", deep_rep["missing"])

    def test_next_step_blocks_incomplete_draft_and_cases_before_presentation(self):
        write(self.run_dir / "manifest.json", {
            "runId": "r1", "projectId": "p1", "explorationMode": "none", "presentation": {"round": "1"},
            "explorationNoneReason": "纯新增配置项，PRD 已含完整 AC",
        })
        write(self.run_dir / "cases/source-selection.json", {"selected": ["PRD"]})
        write(self.run_dir / "cases/acs.json", [{"acId": "AC-1", "text": "a"}, {"acId": "AC-2", "text": "b"}])
        (self.run_dir / "cases/sources").mkdir(parents=True, exist_ok=True)
        (self.run_dir / "cases/sources/prd.md").write_text("1. 开关打开后生效。\n2. 开关关闭后不生效。\n", encoding="utf-8")
        write(self.run_dir / "cases/impact-analysis.json", {
            "sources": [],
            "sourceUnits": [
                {"unitId": "U1", "disposition": "covered", "obligationIds": ["OB-1"], "evidenceRef": "cases/sources/prd.md:1"},
                {"unitId": "U2", "disposition": "covered", "obligationIds": ["OB-2"], "evidenceRef": "cases/sources/prd.md:2"},
            ],
            "obligations": [
                {"obligationId": "OB-1", "acIds": ["AC-1"]},
                {"obligationId": "OB-2", "acIds": ["AC-2"]},
            ],
        })
        write(self.run_dir / "cases/decision-table.json", {
            "schemaVersion": 1,
            "dimensions": [{"name": "开关", "values": ["开", "关"]}],
            "rows": [
                {"values": {"开关": "开"}, "status": "covered", "scenarios": ["SCN-1"], "expected": "ok-open"},
                {"values": {"开关": "关"}, "status": "covered", "scenarios": ["SCN-2"], "expected": "ok-close"},
            ],
        })
        write(self.run_dir / "cases/scenarios.json", [
            {"scenarioId": "SCN-1", "acIds": ["AC-1"]},
            {"scenarioId": "SCN-2", "acIds": ["AC-1"]},
        ])

        draft_blocked = next_step.inspect_run(self.run_dir)
        self.assertEqual(draft_blocked["status"], "BLOCKED")
        self.assertEqual(draft_blocked["currentStage"], "decision_and_scenarios")
        self.assertTrue(any("AC-2" in item for item in draft_blocked["warnings"]))
        self.assertIn("不得只补理由凑过门禁", draft_blocked["nextCommand"])

        manifest = json.loads((self.run_dir / "manifest.json").read_text(encoding="utf-8"))
        write(self.run_dir / "manifest.json", {k: v for k, v in manifest.items() if k != "explorationNoneReason"})
        no_reason = next_step.inspect_run(self.run_dir)
        self.assertTrue(any("explorationNoneReason" in item for item in no_reason["warnings"]))
        write(self.run_dir / "manifest.json", manifest)

        # Cover all ACs and mark generation done, but leave coverage-matrix.json missing -> stops at cases_gate
        write(self.run_dir / "cases/scenarios.json", [
            {"scenarioId": "SCN-1", "acIds": ["AC-1"]},
            {"scenarioId": "SCN-2", "acIds": ["AC-2"]},
        ])
        write(self.run_dir / "cases/generation/plan.json", {"tasks": [{"taskId": "T1"}]})
        write(self.run_dir / "cases/generation/state.json", {"attempts": {"T1": 2}})
        write(self.run_dir / "cases/generation/T1/1/result.json", {"cases": [{"caseId": "C1"}]})
        self.assertFalse(next_step._generation_done(self.run_dir))
        write(self.run_dir / "cases/generation/T1/2/result.json", {"cases": [{"caseId": "C1"}]})
        write(self.run_dir / "cases/cases.json", [{
            "caseId": "C1", "scenarioIds": ["SCN-1"], "title": "提交",
            "steps": [{"id": "S1", "action": "提交"}],
            "assertions": [{"stepId": "S1", "expected": "成功", "evidenceRef": "prd.md:1"}],
        }])

        cases_blocked = next_step.inspect_run(self.run_dir)
        self.assertEqual(cases_blocked["status"], "BLOCKED")
        self.assertEqual(cases_blocked["currentStage"], "cases_gate")
        self.assertTrue(any("coverage-matrix.json" in item for item in cases_blocked["warnings"]))


    def test_cli_starts_design_total_once_and_leaves_other_fields(self):
        write(self.run_dir / "manifest.json", {"runId": "r1", "projectId": "p1", "explorationMode": "none"})
        for _ in range(2):
            with patch.object(sys, "argv", ["next_step.py", str(self.run_dir)]):
                next_step.main()
        saved = json.loads((self.run_dir / "manifest.json").read_text(encoding="utf-8"))
        slot = saved["timing"]["designTotal"]
        self.assertEqual(len(slot["segments"]), 1, "重复调用只保留第一次开始")
        self.assertNotIn("endedAt", slot)
        self.assertEqual(saved["projectId"], "p1")

    def test_inspect_run_itself_never_writes_the_manifest(self):
        write(self.run_dir / "manifest.json", {"runId": "r1"})
        before = (self.run_dir / "manifest.json").read_text(encoding="utf-8")
        next_step.inspect_run(self.run_dir)
        self.assertEqual((self.run_dir / "manifest.json").read_text(encoding="utf-8"), before)

    def test_complete_design_closes_design_total_and_keeps_proof_valid(self):
        import timing
        write(self.run_dir / "manifest.json", {"runId": "r1", "projectId": "p1", "state": "in_progress",
                                               "presentation": {"round": "1"}})
        write(self.run_dir / "cases/cases.json", [{"caseId": "C1"}])
        write(self.run_dir / "cases/presentation/1/receipt.json", {"status": "PASSED"})
        timing.stamp(self.run_dir / "manifest.json", "designTotal", "start")
        with patch.object(phase_gate.Gate, "design", return_value=None):
            phase_gate.complete_design(self.run_dir)
        saved = json.loads((self.run_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["state"], "design_completed")
        self.assertIn("endedAt", saved["timing"]["designTotal"])
        self.assertGreaterEqual(saved["timing"]["designTotal"]["wallMs"], 0)
        self.assertEqual(phase_gate.verify_design_proof(self.run_dir, saved), [])

    def test_next_step_reports_how_each_stage_is_timed(self):
        write(self.run_dir / "cases/source-selection.json", {"selected": ["PRD"]})
        write(self.run_dir / "cases/acs.json", [{"acId": "AC-1"}])
        write(self.run_dir / "manifest.json", {"runId": "r1", "projectId": "p1", "explorationMode": "light"})
        hint = next_step.inspect_run(self.run_dir)["timing"]
        self.assertEqual(hint["stage"], "exploration")
        self.assertIn("--stage exploration --event start", hint["start"])
        self.assertIn("--stage exploration --event end", hint["end"])
        write(self.run_dir / "manifest.json", {"runId": "r1", "projectId": "p1"})
        (self.run_dir / "cases/source-selection.json").unlink()
        auto = next_step.inspect_run(self.run_dir)["timing"]
        self.assertEqual(auto["stage"], "input")
        self.assertEqual(auto["mode"], "auto")

    def report_gaps(self):
        gate = phase_gate.Gate(self.run_dir)
        gate.report()
        return gate.gaps

    def test_report_gate_checks_only_stages_that_ran(self):
        import timing
        write(self.run_dir / "report.md", "计划 执行 通过 门禁 耗时")
        write(self.run_dir / "manifest.json", {"runId": "r1"})
        self.assertTrue(any("没有任何实测计时" in g for g in self.report_gaps()))
        timing.stamp(self.run_dir / "manifest.json", "execution", "start")
        timing.stamp(self.run_dir / "manifest.json", "execution", "end")
        self.assertEqual(self.report_gaps(), [], "未运行的阶段不阻断")
        manifest = json.loads((self.run_dir / "manifest.json").read_text(encoding="utf-8"))
        manifest["timing"]["publish"] = {"startedAt": "2026-01-01T00:00:00+00:00", "endedAt": "2026-01-01T00:01:00+00:00"}
        write(self.run_dir / "manifest.json", manifest)
        self.assertTrue(any("publish" in g and "无计时探针" in g for g in self.report_gaps()))


if __name__ == "__main__":
    unittest.main()
