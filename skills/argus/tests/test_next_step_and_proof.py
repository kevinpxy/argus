import json
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

ARGUS_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(ARGUS_SCRIPTS))

import next_step
import phase_gate
from test_design import DOC, write_cases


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
        }
        write(self.run_dir / "manifest.json", manifest)
        write_cases(self.run_dir)
        gate = phase_gate.complete_design(self.run_dir)
        self.assertEqual(gate.gaps, [])
        saved = json.loads((self.run_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["state"], "design_completed")
        self.assertTrue(saved["gates"]["design"]["gateProof"])
        self.assertTrue((self.run_dir / "evidence/design-gate-receipt.json").is_file())
        self.assertEqual(phase_gate.verify_design_proof(self.run_dir, saved), [])

        # Editing the reviewed workbook or review report invalidates the proof
        (self.run_dir / "cases/review/round-1/review.md").write_text("tampered", encoding="utf-8")
        gaps = phase_gate.verify_design_proof(self.run_dir, saved)
        self.assertTrue(gaps)
        self.assertIn("gateProof", gaps[0])

        write_cases(self.run_dir)
        phase_gate.complete_design(self.run_dir)
        saved = json.loads((self.run_dir / "manifest.json").read_text(encoding="utf-8"))
        (self.run_dir / "cases/退款用例(V1.0).xlsx").write_bytes(b"edited")
        gaps = phase_gate.verify_design_proof(self.run_dir, saved)
        self.assertTrue(gaps)
        self.assertIn("gateProof", gaps[0])

    def test_next_step_guides_stages_and_blocks_bypass(self):
        self.assertEqual(next_step.inspect_run(self.run_dir)["currentStage"], "init")
        write(self.run_dir / "manifest.json", {"runId": "r1", "projectId": "p1"})
        report = next_step.inspect_run(self.run_dir)
        self.assertEqual(report["currentStage"], "cases")
        self.assertEqual(report["status"], "NEXT")
        self.assertIn("cases_tool.py lint", report["nextCommand"])

        write_cases(self.run_dir, render=False, reviewed=False)
        report = next_step.inspect_run(self.run_dir)
        self.assertEqual(report["currentStage"], "case_review")
        self.assertIn("dispatch.py", report["nextCommand"])
        self.assertIn("forkTurns=none", report["nextCommand"])

        write(self.run_dir / phase_gate.CASE_REVIEW_BASELINE, {
            "schemaVersion": 1, "runId": "r1", "role": "case_review",
            "casesRef": "cases/cases.json",
            "casesHashBeforeReview": phase_gate.file_hash(self.run_dir / "cases/cases.json"),
        })
        report = next_step.inspect_run(self.run_dir)
        self.assertEqual(report["currentStage"], "case_review")
        self.assertIn("lifecycle.py", report["nextCommand"])
        self.assertIn("case-review", report["nextCommand"])

        write_cases(self.run_dir, render=False)
        report = next_step.inspect_run(self.run_dir)
        self.assertEqual(report["currentStage"], "render")
        self.assertIn("cases_tool.py render", report["nextCommand"])

        write_cases(self.run_dir)
        report = next_step.inspect_run(self.run_dir)
        self.assertEqual(report["currentStage"], "design_gate")
        self.assertEqual(report["completed"], ["init", "cases", "case_review", "render"])

        phase_gate.complete_design(self.run_dir)
        report = next_step.inspect_run(self.run_dir)
        self.assertEqual((report["status"], report["currentStage"]), ("NEXT", "review"))
        self.assertIn("design_completed", report["completed"])

        write(self.run_dir / "scripts/build_cases.py", "# bypass\n")
        blocked = next_step.inspect_run(self.run_dir)
        self.assertEqual(blocked["status"], "BLOCKED")
        self.assertTrue(blocked["warnings"])

    def test_next_step_walks_post_design_stages_by_gate(self):
        write(self.run_dir / "manifest.json", {"runId": "r1", "projectId": "p1"})
        write_cases(self.run_dir)
        phase_gate.complete_design(self.run_dir)
        manifest = json.loads((self.run_dir / "manifest.json").read_text(encoding="utf-8"))
        manifest["state"] = "awaiting_case_review"
        write(self.run_dir / "manifest.json", manifest)
        self.assertEqual(next_step.inspect_run(self.run_dir)["currentStage"], "review", "评审期间不回退到设计")

        stages = ["review", "target", "scripts", "execution", "report", "completed"]
        passing = set()
        for expected in stages:
            with ExitStack() as stack:
                for phase in passing:
                    stack.enter_context(patch.object(phase_gate.Gate, phase, lambda self: None))
                report = next_step.inspect_run(self.run_dir)
            self.assertEqual(report["currentStage"], expected)
            if expected != "completed":
                self.assertIn(f"--phase {expected}", report["nextCommand"])
                self.assertTrue(report["missing"])
            passing |= {"review"} if expected == "review" else {"scripts", "cases"} if expected == "scripts" else {expected}
        self.assertEqual(report["status"], "COMPLETED")

    def test_next_step_blocks_on_lint_errors(self):
        write(self.run_dir / "manifest.json", {"runId": "r1"})
        broken = json.loads(json.dumps(DOC))
        broken["cases"][0]["rules"] = ["R404"]
        write_cases(self.run_dir, broken, render=False)
        report = next_step.inspect_run(self.run_dir)
        self.assertEqual((report["status"], report["currentStage"]), ("BLOCKED", "cases"))
        self.assertTrue(any("R404" in w for w in report["warnings"]))

    def test_cli_starts_design_total_once_and_leaves_other_fields(self):
        write(self.run_dir / "manifest.json", {"runId": "r1", "projectId": "p1"})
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
        write(self.run_dir / "manifest.json", {"runId": "r1", "projectId": "p1", "state": "in_progress"})
        write_cases(self.run_dir)
        timing.stamp(self.run_dir / "manifest.json", "designTotal", "start")
        phase_gate.complete_design(self.run_dir)
        saved = json.loads((self.run_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["state"], "design_completed")
        self.assertIn("endedAt", saved["timing"]["designTotal"])
        self.assertGreaterEqual(saved["timing"]["designTotal"]["wallMs"], 0)
        self.assertEqual(phase_gate.verify_design_proof(self.run_dir, saved), [])

    def test_next_step_reports_how_each_stage_is_timed(self):
        write(self.run_dir / "manifest.json", {"runId": "r1", "projectId": "p1"})
        hint = next_step.inspect_run(self.run_dir)["timing"]
        self.assertEqual((hint["stage"], hint["mode"]), ("generation", "host"))
        self.assertIn("--stage generation --event start", hint["start"])
        write_cases(self.run_dir)
        auto = next_step.inspect_run(self.run_dir)["timing"]
        self.assertEqual((auto["stage"], auto["mode"]), ("designTotal", "auto"))

    def report_gaps(self):
        gate = phase_gate.Gate(self.run_dir)
        gate.report()
        return gate.gaps

    def test_report_gate_needs_report_content_not_timing(self):
        write(self.run_dir / "manifest.json", {"runId": "r1"})
        self.assertTrue(any("report.md" in g for g in self.report_gaps()))
        write(self.run_dir / "report.md", "计划 执行 通过 门禁 耗时：unknown")
        self.assertEqual(self.report_gaps(), [], "未计时不阻断报告")

if __name__ == "__main__":
    unittest.main()
