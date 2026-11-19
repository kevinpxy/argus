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
            for stage in ("input", "exploration", "generation", "evidence", "presentation"):
                with self.subTest(missing_probe=stage):
                    manifest["timing"][stage].pop("source")
                    (run / "manifest.json").write_text(json.dumps(manifest))
                    gate = phase_gate.Gate(run)
                    gate.design()
                    self.assertTrue(any(gap.startswith(f"{stage} 无计时探针记录") for gap in gate.gaps))
                    manifest["timing"][stage]["source"] = SOURCE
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
