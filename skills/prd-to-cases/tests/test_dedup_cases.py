import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from dedup_cases import candidates_for, check, check_run, digest
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "argus/scripts"))
import phase_gate


def sample(case_id, scenario, step_ref, assertion_ref):
    return {"caseId": case_id, "title": "再次提交后从起点审批",
            "scenarioIds": [scenario], "fixtures": [],
            "steps": [{"id": "S1", "action": "再次提交申请", "evidenceRefs": [step_ref]}],
            "assertions": [{"stepId": "S1", "expected": "从 A 节点审批",
                            "evidenceRefs": [assertion_ref]}]}


class DedupCasesTest(unittest.TestCase):
    def test_scan_and_seal_cli(self):
        a, b = sample("A", "SC1", "e1", "e2"), sample("B", "SC2", "e3", "e4")
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            cases_path, report_path = run / "cases.json", run / "dedup-report.json"
            cases_path.write_text(json.dumps([a, b]))
            command = [sys.executable, str(SCRIPTS / "dedup_cases.py"), str(cases_path),
                       "--out", str(report_path)]
            self.assertEqual(subprocess.run(command, capture_output=True).returncode, 0)
            report = json.loads(report_path.read_text())
            report["candidates"][0].update(reviewerDisposition="merge", canonicalId="A",
                                            reviewReason="同一审批路径与结果")
            report_path.write_text(json.dumps(report))
            a["scenarioIds"].append("SC2")
            a["steps"][0]["evidenceRefs"].append("e3")
            a["assertions"][0]["evidenceRefs"].append("e4")
            cases_path.write_text(json.dumps([a]))
            sealed = subprocess.run(command + ["--seal"], capture_output=True, text=True)
            self.assertEqual(sealed.returncode, 0, sealed.stdout)
            self.assertEqual(check([a], json.loads(report_path.read_text())), ([], {"B": "A"}))

    def test_exact_duplicates_with_empty_fixtures_must_merge(self):
        a, b = sample("A", "SC1", "step-a", "assert-a"), sample("B", "SC2", "step-b", "assert-b")
        source = [a, b]
        candidates = candidates_for(source)
        self.assertEqual([row["caseIds"] for row in candidates], [["A", "B"]])
        self.assertTrue(candidates[0]["exact"])
        report = {"schemaVersion": 2, "sourceCases": source, "sourceHash": digest(source),
                  "candidates": candidates}
        candidates[0].update(reviewerDisposition="keep", reviewReason="same steps")
        self.assertTrue(any("必须合并" in gap for gap in check(source, report, sealed=False)[0]))

        candidates[0].update(reviewerDisposition="merge", canonicalId="A", reviewReason="相同路径与结果")
        merged = sample("A", "SC1", "step-a", "assert-a")
        merged["scenarioIds"].append("SC2")
        merged["steps"][0]["evidenceRefs"].append("step-b")
        merged["assertions"][0]["evidenceRefs"].append("assert-b")
        report.update(status="SEALED", finalHash=digest([merged]), mergedInto={"B": "A"})
        self.assertEqual(check([merged], report), ([], {"B": "A"}))
        merged["assertions"][0]["evidenceRefs"].remove("assert-b")
        self.assertTrue(any("证据引用丢失" in gap for gap in check([merged], report)[0]))

    def test_paraphrased_same_title_is_a_candidate_but_different_result_can_be_kept(self):
        a = sample("A", "SC1", "e1", "e2")
        b = sample("B", "SC2", "e3", "e4")
        b["steps"][0]["action"] = "发起人修改后再次提交该申请"
        b["assertions"][0]["expected"] = "申请被驳回，不生成待办"
        candidates = candidates_for([a, b])
        self.assertEqual(len(candidates), 1)
        candidates[0].update(reviewerDisposition="keep", reviewReason="审批结果不同")
        report = {"schemaVersion": 2, "sourceCases": [a, b],
                  "sourceHash": digest([a, b]), "candidates": candidates,
                  "status": "SEALED", "finalHash": digest([a, b]), "mergedInto": {}}
        self.assertEqual(check([a, b], report), ([], {}))

    def test_stale_or_unreviewed_report_blocks(self):
        cases = [sample("A", "SC1", "e1", "e2"), sample("B", "SC2", "e3", "e4")]
        report = {"schemaVersion": 2, "sourceCases": cases, "sourceHash": digest(cases),
                  "candidates": candidates_for(cases)}
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            (run / "cases").mkdir()
            (run / "cases/cases.json").write_text(json.dumps(cases))
            (run / "cases/dedup-report.json").write_text(json.dumps(report))
            self.assertTrue(any("缺少合并或保留" in gap for gap in check_run(run)[0]))
            report["candidates"][0].update(reviewerDisposition="merge", canonicalId="A",
                                            reviewReason="相同路径")
            report.update(status="SEALED", finalHash=digest(cases))
            (run / "cases/dedup-report.json").write_text(json.dumps(report))
            self.assertTrue(any("最终用例 ID" in gap for gap in check_run(run)[0]))

    def test_dispatch_accepts_only_a_sealed_merge_mapping(self):
        source = [sample("A", "SC1", "e1", "e2"), sample("B", "SC2", "e3", "e4")]
        merged = sample("A", "SC1", "e1", "e2")
        merged["scenarioIds"].append("SC2")
        merged["steps"][0]["evidenceRefs"].append("e3")
        merged["assertions"][0]["evidenceRefs"].append("e4")
        candidate = candidates_for(source)[0]
        candidate.update(reviewerDisposition="merge", canonicalId="A", reviewReason="同一路径与结果")
        report = {"schemaVersion": 2, "sourceCases": source, "sourceHash": digest(source),
                  "candidates": [candidate], "status": "SEALED", "finalHash": digest([merged]),
                  "mergedInto": {"B": "A"}}
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            generation = run / "cases/generation"
            generation.mkdir(parents=True)
            (run / "manifest.json").write_text(json.dumps({"runId": "r", "generation": {
                "mergedFrom": ["shard"], "planRef": "cases/generation/plan.json",
                "stateRef": "cases/generation/state.json"}}))
            (run / "cases/exploration.md").write_text("checked")
            (generation / "plan.json").write_text(json.dumps({"runId": "r", "tasks": [
                {"caseIds": ["A", "B"]}]}))
            (generation / "state.json").write_text("{}")
            (run / "cases/cases.json").write_text(json.dumps([merged]))
            (run / "cases/dedup-report.json").write_text(json.dumps(report))
            with patch.object(phase_gate.Gate, "_exploration_windows"), \
                 patch.object(phase_gate.Gate, "_impact_completeness"), \
                 patch.object(phase_gate, "evaluate", return_value={"status": "PASSED"}):
                gate = phase_gate.Gate(run)
                gate.dispatch()
                self.assertEqual(gate.gaps, [])
                (run / "cases/dedup-report.json").unlink()
                gate = phase_gate.Gate(run)
                gate.dispatch()
                self.assertTrue(any("合并用例缺少计划分配" in gap for gap in gate.gaps))


if __name__ == "__main__":
    unittest.main()
