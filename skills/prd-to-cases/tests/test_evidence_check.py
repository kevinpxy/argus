import importlib.util
import json
import tempfile
import sys
import unittest
from pathlib import Path

MODULE = Path(__file__).resolve().parents[1] / "scripts/evidence_check.py"
sys.path.insert(0, str(MODULE.parent))
spec = importlib.util.spec_from_file_location("evidence_check", MODULE)
evidence_check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evidence_check)


class EvidenceCheckTest(unittest.TestCase):
    def test_missing_artifacts_is_compatible_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = evidence_check.check(Path(tmp))
        self.assertEqual(result["status"], "PASSED")
        self.assertTrue(result["warnings"])

    def test_required_missing_artifacts_are_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = evidence_check.check(Path(tmp), required=True)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertTrue(result["gaps"])

    def test_empty_required_evidence_artifacts_are_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); cases = root / "cases"; cases.mkdir()
            (cases / "evidence-scope.json").write_text(json.dumps({"scenarios": [{"scenarioId": "S", "requiredEvidence": ["frontend", "backend", "path"], "notApplicable": []}]}), encoding="utf-8")
            for name in evidence_check.ARTIFACTS:
                (cases / name).write_text("[]\n", encoding="utf-8")
            result = evidence_check.check(root, required=True)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(len([gap for gap in result["gaps"] if "不能为空" in gap]), 3)

    def test_scope_allows_api_only_with_explicit_frontend_exemption(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); cases = root / "cases"; cases.mkdir()
            (cases / "evidence-scope.json").write_text(json.dumps({"scenarios": [{"scenarioId": "S-API", "requiredEvidence": ["backend", "path"], "notApplicable": [{"type": "frontend", "reason": "无页面入口，直接验证 API"}]}]}), encoding="utf-8")
            (cases / "frontend-evidence.json").write_text(json.dumps([{"status": "not_applicable", "reason": "无页面入口"}]), encoding="utf-8")
            (cases / "backend-evidence.json").write_text(json.dumps([{"api": "POST /x", "controllerRef": "c:1", "requestType": "Req", "serviceRef": "s:1", "stateChange": "x", "observableRef": "o:1", "status": "confirmed"}]), encoding="utf-8")
            (cases / "path-matrix.json").write_text(json.dumps([{"capability": "x", "variant": "normal", "frontendRefs": [], "backendRefs": ["c:1"], "status": "backend_only"}]), encoding="utf-8")
            (cases / "cases.json").write_text(json.dumps([{"caseId": "C1", "scenarioIds": ["S-API"], "steps": [{"evidenceRefs": ["c:1"]}], "assertions": [{"evidenceRefs": ["c:1"]}]}]), encoding="utf-8")
            result = evidence_check.check(root, required=True)
        self.assertEqual(result["status"], "PASSED", result)

    def test_valid_evidence_is_linked_by_path_matrix(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); cases = root / "cases"; cases.mkdir()
            (cases / "frontend-evidence.json").write_text(json.dumps([{"businessObject": "订单", "pageRef": "p:1", "action": "提交", "handlerRef": "h:1", "apiRef": "a:1", "observableRef": "o:1", "status": "confirmed"}]), encoding="utf-8")
            (cases / "backend-evidence.json").write_text(json.dumps([{"api": "POST /x", "controllerRef": "c:1", "requestType": "Req", "serviceRef": "s:1", "stateChange": "x", "observableRef": "o:2", "status": "confirmed"}]), encoding="utf-8")
            (cases / "path-matrix.json").write_text(json.dumps([{"capability": "提交", "variant": "normal", "frontendRefs": ["a:1"], "backendRefs": ["c:1"], "status": "confirmed"}]), encoding="utf-8")
            result = evidence_check.check(root)
        self.assertEqual(result["status"], "PASSED", result)

    def test_matrix_cannot_reference_unknown_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            cases = Path(tmp) / "cases"; cases.mkdir()
            for name, value in (("frontend-evidence.json", [{"businessObject": "订单", "pageRef": "p:1", "action": "提交", "handlerRef": "h:1", "apiRef": "a:1", "observableRef": "o:1", "status": "confirmed"}]), ("backend-evidence.json", [{"api": "POST /x", "controllerRef": "c:1", "requestType": "Req", "serviceRef": "s:1", "stateChange": "x", "observableRef": "o:2", "status": "confirmed"}]), ("path-matrix.json", [{"capability": "提交", "variant": "x", "frontendRefs": ["missing:1"], "backendRefs": ["c:1"], "status": "confirmed"}])):
                (cases / name).write_text(json.dumps(value), encoding="utf-8")
            result = evidence_check.check(Path(tmp))
        self.assertEqual(result["status"], "BLOCKED")
        self.assertTrue(any("未关联证据" in gap for gap in result["gaps"]))

    def test_each_step_and_assertion_needs_registered_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); cases = root / "cases"; cases.mkdir()
            (cases / "evidence-scope.json").write_text(json.dumps({"scenarios": [{"scenarioId": "S", "requiredEvidence": ["backend"], "notApplicable": [{"type": "frontend", "reason": "API only"}, {"type": "path", "reason": "API only"}]}]}))
            (cases / "backend-evidence.json").write_text(json.dumps([{"status": "confirmed", "controllerRef": "c:1"}]))
            case = {"caseId": "C", "scenarioIds": ["S"], "steps": [{"evidenceRefs": ["c:1"]}, {}], "assertions": [{"evidenceRefs": ["unknown:1"]}]}
            result = evidence_check.validate_cases(root, [case])
            self.assertEqual(result["status"], "BLOCKED")
            self.assertTrue(any("steps[1]" in gap for gap in result["gaps"]))
            self.assertTrue(any("unknown:1" in gap for gap in result["gaps"]))
            case["steps"][1] = {"status": "not_applicable", "reason": "Close local test client"}
            case["assertions"][0]["evidenceRefs"] = ["c:1"]
            self.assertEqual(evidence_check.validate_cases(root, [case])["status"], "PASSED")
            case["steps"][1].pop("reason")
            self.assertEqual(evidence_check.validate_cases(root, [case])["status"], "BLOCKED")


if __name__ == "__main__":
    unittest.main()
