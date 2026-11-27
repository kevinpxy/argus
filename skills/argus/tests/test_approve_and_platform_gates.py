import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import exploration
import lifecycle
import phase_gate
from test_design import write_cases


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def gaps(run, phase):
    gate = phase_gate.Gate(run)
    try:
        getattr(gate, phase)()
    except ValueError as exc:
        gate.gaps.append(str(exc))
    return gate.gaps


class ApproveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run = Path(self.tmp.name).resolve()
        write(self.run / "argus-model.json", {"runId": "r1", "config": {"execution": {"requireHumanCaseReview": True}}})
        write(self.run / "manifest.json", {
            "runId": "r1", "projectId": "p1", "requiredMatrix": ["web"],
            "runConfigHash": lifecycle.file_hash(self.run / "argus-model.json"),
            "source": {"prdHash": "a" * 64, "revision": "main@abc123"}})
        write_cases(self.run)
        self.assertEqual(phase_gate.complete_design(self.run).gaps, [])
        write(self.run / "cases/review/1/raw.json", {"role": "user", "text": "用例评审通过，可以测试"})

    def approve(self, recorded_at="2026-11-20T10:00:00+08:00"):
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "lifecycle.py"), str(self.run), "approve",
             "--raw", "cases/review/1/raw.json", "--actor", "reviewer-a",
             "--recorded-at", recorded_at, "--source-ref", "host-message:42"],
            capture_output=True, text=True)

    def manifest(self):
        return json.loads((self.run / "manifest.json").read_text(encoding="utf-8"))

    def test_approve_records_evidence_that_review_gate_accepts(self):
        self.assertEqual(gaps(self.run, "review")[0], "审批契约错误：human review gate is not PASSED")
        result = self.approve()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(gaps(self.run, "review"), [])
        manifest = self.manifest()
        self.assertEqual(manifest["timing"]["review"]["approvedAt"], "2026-11-20T10:00:00+08:00")
        self.assertEqual(manifest["gates"]["humanCaseReview"]["reviewer"], "reviewer-a")

    def test_approved_artifact_edit_blocks_review_gate(self):
        self.assertEqual(self.approve().returncode, 0)
        (self.run / "cases/退款用例(V1.0).xlsx").write_bytes(b"edited")
        self.assertTrue(gaps(self.run, "review"))

    def test_approve_blocks_without_source_or_timezone(self):
        self.assertIn("timezone", self.approve("2026-11-20T10:00:00").stdout)
        manifest = self.manifest()
        del manifest["source"]
        write(self.run / "manifest.json", manifest)
        self.assertIn("manifest.source", self.approve().stdout)

    def test_full_map_check_gates_ui_cases(self):
        self.assertEqual(self.approve().returncode, 0)
        cases = lifecycle.approved_cases(self.run, self.manifest())
        write(self.run / "cases/execution-cases.json", [{**c, "automationRef": "t.spec.ts::x"} for c in cases])
        write(self.run / "cases/discovered.txt", [])
        self.assertIn("exploration-plan.json", " ".join(gaps(self.run, "cases")))

        request = {"runId": "r1", "requiredMatrix": ["web"], "matrixPlatforms": {"web": "web"}, "requirements": [
            {"caseId": c["caseId"], "matrixId": "web", "platform": "web", "page": "order", "state": "paid",
             "scope": "role", "element": "refund", "refs": [{"kind": kind, "index": i}]}
            for c in cases for kind in ("steps", "assertions") for i in range(len(c[kind]))]}
        plan = exploration.plan(cases, request)
        write(self.run / "evidence/exploration-plan.json", plan)
        write(self.run / "evidence/page-map.json", {"runId": "r1", "entries": []})
        self.assertIn("全量地图 check 未通过", " ".join(gaps(self.run, "cases")))

        task = plan["tasks"][0]
        entry = {k: task[k] for k in ("platform", "page", "state", "scope")}
        entry.update(runId="r1", taskId=task["id"], element="refund", targetHash="t", buildHash="b",
                     environmentHash="e", stateFingerprint="f", locator={"value": "refund"}, strategy="id",
                     evidenceRef="evidence/probe.json", confidence="unknown")
        entry["current"] = {**entry, "observationId": "o1"}
        entry["probe"] = {"runId": "r1", "observedAt": "2026-11-20T10:00:00Z", "matches": 1, "usable": True,
                          "stateFingerprint": "f", "locatorHash": exploration.digest(entry["locator"]),
                          "observationId": "o1"}
        write(self.run / "evidence/page-map.json", {"runId": "r1", "entries": [entry]})
        self.assertEqual(gaps(self.run, "cases"), [])

    def test_approve_allows_deferred_matrix_until_phase_4(self):
        manifest = self.manifest()
        del manifest["requiredMatrix"]
        write(self.run / "manifest.json", manifest)
        result = self.approve()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(gaps(self.run, "review"), [])
        manifest = self.manifest()
        self.assertTrue(manifest["gates"]["humanCaseReview"].get("matrixDeferred"))
        manifest["platforms"] = ["web"]
        manifest["requiredMatrix"] = ["web"]
        write(self.run / "manifest.json", manifest)
        self.assertEqual(gaps(self.run, "review"), [])

    def test_bound_matrix_approval_cannot_bypass_via_matrix_deferred(self):
        self.assertEqual(self.approve().returncode, 0)
        manifest = self.manifest()
        manifest["gates"]["humanCaseReview"]["matrixDeferred"] = True
        manifest["requiredMatrix"] = ["mobile"]
        write(self.run / "manifest.json", manifest)
        self.assertTrue(gaps(self.run, "review"))


class PlatformGateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run = Path(self.tmp.name).resolve()

    def manifest(self, platforms, **extra):
        data = {"runId": "r1", "budgets": {"exploration": 1}, **extra}
        if platforms is not None:
            data["platforms"] = platforms
        write(self.run / "manifest.json", data)

    def test_target_requires_the_selected_platform_source(self):
        probe = {"probedAt": "2026-11-20T10:00:00+08:00", "probeEvidence": "evidence/probe.json"}
        self.manifest(["mobile"], target={"source": "mobile-private.json", **probe})
        self.assertEqual(gaps(self.run, "target"), [])
        self.manifest(None, target={"source": "mobile-private.json", **probe})
        self.assertTrue(any("web-private.json" in g for g in gaps(self.run, "target")))
        self.manifest(["web", "mobile"], target={"source": "web-private.json", "baseUrl": "https://test.example",
                                                 "hostHash": "h", **probe})
        self.assertEqual(gaps(self.run, "target"), [])
        self.manifest(["desktop"], target={})
        self.assertIn("manifest.platforms", gaps(self.run, "target")[0])

    def test_execution_requires_raw_output_per_platform(self):
        record = {"caseId": "C1", "nodeId": "tests/test_a.py::test_c1", "outcome": "passed"}
        write(self.run / "results.json", [{"caseId": "C1", "status": "passed",
                                           "attempts": [{"resultHash": phase_gate.digest(record)}]}])
        self.manifest(["mobile"], execution={"retries": 0})
        self.assertEqual(gaps(self.run, "execution"), ["缺少 evidence/appium-results.json（缺少 mobile runner 原始输出）"])
        write(self.run / "evidence/appium-results.json", {})
        self.assertEqual(gaps(self.run, "execution"), ["appium-results.json 需要 schemaVersion 1"])
        write(self.run / "evidence/appium-results.json", {"schemaVersion": 1, "runs": [{"startedAt": "t", "tests": [
            {"caseId": "C1", "nodeId": "tests/test_a.py::test_c1"}]}]})
        self.assertIn("outcome 无效", gaps(self.run, "execution")[0])
        raw = {"schemaVersion": 1, "runs": [{"startedAt": "t", "tests": [dict(record)]}]}
        write(self.run / "evidence/appium-results.json", raw)
        self.assertEqual(gaps(self.run, "execution"), [])
        raw["runs"][0]["tests"].append({**record, "caseId": "C2", "outcome": "blocked", "blockedReason": "x"})
        write(self.run / "evidence/appium-results.json", raw)
        self.assertEqual(gaps(self.run, "execution"), ["results.json 缺少原始输出中的用例：C2"])
        raw["runs"][0]["tests"][0]["outcome"] = "failed"
        raw["runs"][0]["tests"].pop()
        write(self.run / "evidence/appium-results.json", raw)
        self.assertEqual(gaps(self.run, "execution"), ["C1: attempts 与 appium-results.json 记录不一致"])
        write(self.run / "evidence/appium-results.json", {"schemaVersion": 1, "runs": [{"startedAt": "t", "tests": [record]}]})
        self.manifest(["web", "mobile"], execution={"retries": 0})
        web_gaps = gaps(self.run, "execution")
        self.assertEqual(len(web_gaps), 1)
        self.assertIn("缺少 web runner 原始输出", web_gaps[0])


if __name__ == "__main__":
    unittest.main()
