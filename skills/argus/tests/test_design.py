import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import sys

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import phase_gate
from cases_tool import main as cases_tool

DOC = {
    "feature": "退款", "version": "V1.0", "source": "prd.md",
    "rules": [{"id": "R1", "ref": "2.1", "text": "重试与回调并发时只退款一次"}],
    "cases": [{"id": "C-FV-1", "group": "并发", "title": "重试与回调并发", "priority": "P0", "rules": ["R1"],
               "preconditions": ["订单已支付"], "steps": ["触发重试", "同时回调"], "expected": ["仅退款一次"]}],
    "codeSurvey": {"skipped": "纯新功能，不改动既有行为"},
}


def write_cases(run, doc=DOC, render=True, fmt="xlsx"):
    path = run / "cases/cases.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    if render:
        assert cases_tool(["render", str(path), "--out", str(run / "cases"), "--format", fmt]) == 0


class DesignGateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run = Path(self.tmp.name).resolve()
        (self.run / "manifest.json").write_text(json.dumps({"runId": "r1", "gates": {}}))

    def design_gaps(self):
        gate = phase_gate.Gate(self.run)
        gate.design()
        return gate.gaps

    def test_rendered_lint_clean_cases_pass(self):
        write_cases(self.run)
        self.assertEqual(self.design_gaps(), [])

    def test_review_file_follows_frozen_case_format(self):
        (self.run / "argus-model.json").write_text(json.dumps({"config": {"caseFormat": "xmind"}}))
        write_cases(self.run)
        self.assertTrue(any("评审表未渲染" in g and "--format xmind" in g for g in self.design_gaps()))
        write_cases(self.run, fmt="xmind")
        (self.run / "cases/退款用例(V1.0).xlsx").unlink()
        self.assertEqual(self.design_gaps(), [])

    def test_missing_invalid_or_stale_cases_block(self):
        self.assertTrue(any("cases.json" in g for g in self.design_gaps()))
        broken = json.loads(json.dumps(DOC))
        broken["cases"][0]["expected"] = ["结果待确认"]
        write_cases(self.run, broken, render=False)
        self.assertTrue(any("lint" in g for g in self.design_gaps()))
        write_cases(self.run, DOC, render=False)
        self.assertEqual(len(self.design_gaps()), 1, "评审表未渲染")
        self.assertTrue(any("评审表未渲染" in g for g in self.design_gaps()))
        write_cases(self.run)
        edited = json.loads(json.dumps(DOC))
        edited["cases"][0]["title"] = "改过标题但没重新渲染"
        write_cases(self.run, edited, render=False)
        self.assertTrue(any("评审表与 cases.json 不一致" in g for g in self.design_gaps()))

    def test_survey_citing_missing_source_file_or_symbol_blocks(self):
        import subprocess
        repo = self.run / "repo"
        (repo / "Refund.java").parent.mkdir(parents=True, exist_ok=True)
        (repo / "Refund.java").write_text("class Refund { void refundOnce() {} }\n", encoding="utf-8")
        git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "base"], check=True)
        doc = json.loads(json.dumps(DOC))
        doc["codeSurvey"] = {"repo": str(repo), "baseline": "HEAD",
                             "findings": [{"file": "Missing.java", "symbol": "Missing", "text": "已有退款状态", "cases": ["C-FV-1"]}]}
        write_cases(self.run, doc, render=False)
        self.assertTrue(any("不存在文件 Missing.java" in g for g in self.design_gaps()))
        doc["codeSurvey"]["findings"] = [{"file": "Refund.java", "symbol": "fakeMethod", "text": "编造的方法", "cases": ["C-FV-1"]}]
        write_cases(self.run, doc, render=False)
        self.assertTrue(any("找不到符号 fakeMethod" in g for g in self.design_gaps()))

    def test_survey_claiming_no_source_when_manifest_has_git_revision_blocks(self):
        (self.run / "manifest.json").write_text(json.dumps({
            "runId": "r1",
            "source": {"prdHash": "h", "revision": "main@31afa52"},
            "gates": {},
        }))
        doc = json.loads(json.dumps(DOC))
        doc["codeSurvey"] = {"skipped": "读不到源码，跳过摸底"}
        write_cases(self.run, doc)
        self.assertTrue(any("已记录源码基线 main@31afa52" in g for g in self.design_gaps()))
        doc["codeSurvey"] = {"skipped": "经检索确认为独立新模块，未改动或复用既有行为"}
        write_cases(self.run, doc)
        self.assertEqual(self.design_gaps(), [])

    def test_bypass_script_blocks(self):
        write_cases(self.run)
        (self.run / "scripts").mkdir()
        (self.run / "scripts/build_cases.py").write_text("# bypass\n")
        self.assertTrue(any("build_cases.py" in g for g in self.design_gaps()))

    def test_completion_preserves_fields_and_blocks_missing_evidence(self):
        manifest = self.run / "manifest.json"
        original = {"state": "design_in_progress", "runId": "r"}
        manifest.write_text(json.dumps(original))
        with patch.object(phase_gate.Gate, "design", lambda gate: gate.gaps.append("missing evidence")):
            self.assertTrue(phase_gate.complete_design(self.run).gaps)
        self.assertEqual(json.loads(manifest.read_text()), original)
        with patch.object(phase_gate.Gate, "design", lambda gate: None):
            self.assertFalse(phase_gate.complete_design(self.run).gaps)
        saved = json.loads(manifest.read_text())
        self.assertEqual(saved["state"], "design_completed")
        self.assertEqual(saved["runId"], "r")
        self.assertEqual(saved["gates"]["design"]["status"], "PASSED")

    def test_on_demand_formal_gate_skips_when_unused_and_enforces_real_evidence_when_used(self):
        gate = phase_gate.Gate(self.run)
        gate._formal_verification()
        self.assertEqual(gate.gaps, [])

        (self.run / "manifest.json").write_text(json.dumps({
            "runId": "r1",
            "gates": {"formalVerification": {"status": "PASSED", "evidenceRef": "formal/results.json"}},
        }))
        gate = phase_gate.Gate(self.run)
        gate._formal_verification()
        self.assertTrue(any("formal/results.json" in g for g in gate.gaps), gate.gaps)

        (self.run / "formal").mkdir()
        (self.run / "formal/results.json").write_text(json.dumps({
            "schemaVersion": 1,
            "checks": [{"checkId": "c1", "status": "COUNTEREXAMPLE", "tlcExitCode": 12,
                        "specHash": "abc", "statesDistinct": 6}],
        }))
        findings = self.run / "cases/formal/findings.json"
        findings.parent.mkdir(parents=True)
        findings.write_text(json.dumps({
            "schemaVersion": 1,
            "findings": [{"findingId": "FV-c1", "checkId": "c1", "status": "COUNTEREXAMPLE",
                          "disposition": "pending_case", "coveredByCaseIds": []}],
        }))
        gate = phase_gate.Gate(self.run)
        gate._formal_verification()
        self.assertTrue(any("FV-c1" in g for g in gate.gaps), gate.gaps)

        write_cases(self.run, render=False)
        findings.write_text(json.dumps({
            "schemaVersion": 1,
            "findings": [{"findingId": "FV-c1", "checkId": "c1", "status": "COUNTEREXAMPLE",
                          "disposition": "new_case_added", "coveredByCaseIds": ["C-FV-1"]}],
        }))
        gate = phase_gate.Gate(self.run)
        gate._formal_verification()
        self.assertEqual(gate.gaps, [])


if __name__ == "__main__":
    unittest.main()
