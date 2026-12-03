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


def write_case_review(run, evidence_text="1. 无严重遗漏，已核对 PRD。\n", write_baseline=True, **overrides):
    ev_ref = overrides.pop("evidenceRef", "cases/review/round-1/review.md")
    ev_path = run / ev_ref
    if evidence_text is not None:
        ev_path.parent.mkdir(parents=True, exist_ok=True)
        ev_path.write_text(evidence_text, encoding="utf-8")
    cases_hash = phase_gate.file_hash(run / "cases/cases.json")
    baseline_target = phase_gate.run_layout.path(run, "caseReviewBaseline")
    if write_baseline:
        baseline_target.parent.mkdir(parents=True, exist_ok=True)
        baseline_target.write_text(json.dumps({
            "schemaVersion": 1,
            "runId": (phase_gate.read_json(run / "manifest.json") or {}).get("runId"),
            "role": "case_review",
            "casesRef": "cases/cases.json",
            "casesHashBeforeReview": cases_hash,
            "recordedAt": "2026-11-25T00:00:00+00:00",
        }, ensure_ascii=False, indent=2), encoding="utf-8")
    elif baseline_target.exists():
        baseline_target.unlink()
    receipt = {
        "schemaVersion": 1,
        "role": "case_review",
        "agentId": "/root/case_review",
        "isolated": True,
        "forkTurns": "none",
        "baselineRef": phase_gate.run_layout.rel(run, "caseReviewBaseline"),
        "casesHashBeforeReview": cases_hash,
        "casesHashAfterReview": cases_hash,
        "evidenceRef": ev_ref,
        "evidenceHash": phase_gate.file_hash(ev_path) if ev_path.is_file() else "0" * 64,
        "status": "completed",
        "disposition": "已处理评审意见并复核通过",
    }
    receipt.update(overrides)
    target = phase_gate.run_layout.path(run, "caseReviewReceipt")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")


def write_cases(run, doc=DOC, render=True, fmt="xlsx", reviewed=True):
    path = run / "cases/cases.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    if reviewed:
        write_case_review(run)
    if render:
        assert cases_tool(["render", str(path), "--out", str(run / "cases"), "--format", fmt]) == 0


def confirm_db_checks(run, required=()):
    """模拟人员在查库确认页保存：已批准用例逐条写结论，回执绑定用例与清单哈希。"""
    import lifecycle
    cases = lifecycle.approved_cases(run, json.loads((run / "manifest.json").read_text(encoding="utf-8")))
    checks = {c["caseId"]: {"level": "required", "reason": "结论依赖库表"} if c["caseId"] in required
              else {"level": "na", "reason": "纯界面交互"} for c in cases}
    (run / "cases/db-checks.json").write_text(json.dumps({"schemaVersion": 1, "checks": checks}), encoding="utf-8")
    (run / "cases/db-review.json").write_text(json.dumps({
        "schemaVersion": 1, "actorType": "human", "removed": {}, "added": {},
        "casesHash": phase_gate.digest(cases),
        "checksHash": phase_gate.file_hash(run / "cases/db-checks.json")}), encoding="utf-8")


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

    def test_vague_wording_rule_does_not_block_already_reviewed_cases(self):
        doc = json.loads(json.dumps(DOC))
        doc["cases"][0]["expected"] = ["页面样式符合设计稿"]
        write_cases(self.run, doc)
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
        doc["codeSurvey"] = {"skipped": phase_gate.DISPLAY_REGRESSION_SKIP}
        write_cases(self.run, doc)
        self.assertEqual(self.design_gaps(), [])
        doc["codeSurvey"] = {"skipped": f"{phase_gate.DISPLAY_REGRESSION_SKIP}（无源码核对）"}
        write_cases(self.run, doc)
        self.assertEqual(self.design_gaps(), [])

    def test_bypass_script_blocks(self):
        write_cases(self.run)
        (self.run / "scripts").mkdir()
        (self.run / "scripts/build_cases.py").write_text("# bypass\n")
        self.assertTrue(any("build_cases.py" in g for g in self.design_gaps()))

    def test_case_review_receipt_is_required_isolated_and_tamper_checked(self):
        write_cases(self.run, reviewed=False)
        self.assertTrue(any("case-review-receipt.json" in g for g in self.design_gaps()))

        for name, overrides, expected in (
            ("missing_baseline", {"write_baseline": False}, "case-review-baseline.json"),
            ("not_isolated", {"isolated": False}, "isolated=true"),
            ("fork_all", {"forkTurns": "all"}, "forkTurns=none"),
            ("self_agent", {"agentId": "self"}, "agentId"),
            ("bad_before_hash", {"casesHashBeforeReview": "short"}, "casesHashBeforeReview"),
            ("mismatched_before_hash", {"casesHashBeforeReview": "a" * 64}, "case-review-baseline.json 不一致"),
            ("stale_after_hash", {"casesHashAfterReview": "0" * 64}, "casesHashAfterReview"),
            ("tampered_evidence", {"evidenceHash": "f" * 64}, "evidenceHash"),
            ("escaped_evidence", {"evidenceRef": "../outside.md", "evidence_text": None}, "evidenceRef 非法"),
            ("empty_disposition", {"disposition": "  "}, "disposition"),
        ):
            with self.subTest(name=name):
                write_case_review(self.run, **overrides)
                self.assertTrue(any(expected in g for g in self.design_gaps()), self.design_gaps())
                self.assertIsInstance(phase_gate.compute_design_proof(self.run, {"runId": "r1"})[1], str)

        write_case_review(self.run, evidence_text="   \n")
        self.assertTrue(any("评审意见文件为空" in g for g in self.design_gaps()))

        write_case_review(self.run)
        self.assertEqual(self.design_gaps(), [])

    def test_dispatch_and_lifecycle_case_review_end_to_end(self):
        import subprocess
        (self.run / "argus-model.json").write_text(json.dumps({
            "schemaVersion": 1, "runId": "r1",
            "config": {"defaultEffort": "session", "caseFormat": "xmind",
                       "roles": {"case_review": {"mode": "delegate", "model": "inherit-parent"}}},
        }), encoding="utf-8")
        write_cases(self.run, render=False, reviewed=False)
        before_hash = phase_gate.file_hash(self.run / "cases/cases.json")

        disp = subprocess.run(
            [sys.executable, str(SCRIPTS / "dispatch.py"), str(self.run / "argus-model.json"), "case_review"],
            capture_output=True, text=True, check=True,
        )
        card = json.loads(disp.stdout)
        self.assertEqual(card["casesHashBeforeReview"], before_hash)

        ev = self.run / "evidence/case-review-round-1.json"
        ev.parent.mkdir(parents=True, exist_ok=True)
        ev.write_text(json.dumps({"findings": [
            {"id": "F1", "type": "含糊", "cases": ["C-FV-1"], "issue": "标题未写结论", "suggestion": "细化标题"},
            {"id": "F2", "type": "遗漏", "cases": [], "issue": "缺退款失败分支", "suggestion": "新增用例"},
        ]}, ensure_ascii=False))
        dispositions = self.run / "evidence/case-review-dispositions.json"

        def record(entries):
            dispositions.write_text(json.dumps({"dispositions": entries}, ensure_ascii=False), encoding="utf-8")
            return subprocess.run(
                [sys.executable, str(SCRIPTS / "lifecycle.py"), str(self.run), "case-review",
                 "--agent-id", "/root/case_review", "--evidence", str(ev), "--dispositions", str(dispositions)],
                capture_output=True, text=True,
            )

        rejected = {"finding": "F2", "action": "rejected", "reason": "PRD 2.1 明确失败分支本期不做"}
        for entries, reason in (
            ([rejected], "F1"),
            ([{"finding": "F1", "action": "fixed", "cases": ["C-FV-1"]}, rejected], "C-FV-1"),
            ([{"finding": "F1", "action": "rejected", "reason": " "}, rejected], "reason"),
            ([{"finding": "F1", "action": "question", "topic": "不存在"}, rejected], "topic"),
        ):
            with self.subTest(reason=reason):
                result = record(entries)
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertIn(reason, json.loads(result.stdout)["reason"])

        revised = json.loads(json.dumps(DOC))
        revised["cases"][0]["title"] = "正向-重试与回调并发仅退一次"
        (self.run / "cases/cases.json").write_text(json.dumps(revised, ensure_ascii=False), encoding="utf-8")
        after_hash = phase_gate.file_hash(self.run / "cases/cases.json")
        self.assertNotEqual(before_hash, after_hash)

        rec = record([{"finding": "F1", "action": "fixed", "cases": ["C-FV-1"]}, rejected])
        self.assertEqual(rec.returncode, 0, rec.stdout)
        summary = json.loads(rec.stdout)
        self.assertEqual(summary["status"], "PASSED")
        self.assertEqual(summary["casesHashBeforeReview"], before_hash)
        self.assertEqual(summary["casesHashAfterReview"], after_hash)
        self.assertEqual(summary["evidenceRef"], "evidence/case-review-round-1.json")

        assert cases_tool(["render", str(self.run / "cases/cases.json"), "--out", str(self.run / "cases"), "--format", "xmind"]) == 0
        gate = phase_gate.complete_design(self.run)
        self.assertEqual(gate.gaps, [])
        saved = phase_gate.read_json(self.run / "manifest.json")
        self.assertEqual(phase_gate.verify_design_proof(self.run, saved), [])
        (phase_gate.run_layout.path(self.run, "caseReviewBaseline")).write_text("tampered", encoding="utf-8")
        self.assertTrue(any("gateProof" in g for g in phase_gate.verify_design_proof(self.run, saved)))

    def test_sibling_run_copied_cases_block_unless_reused_from_declared(self):
        with tempfile.TemporaryDirectory() as parent:
            runs = Path(parent).resolve()
            older = runs / "run-old"
            newer = runs / "run-new"
            older.mkdir()
            newer.mkdir()
            (older / "manifest.json").write_text(json.dumps({"runId": "run-old", "gates": {}}))
            (newer / "manifest.json").write_text(json.dumps({"runId": "run-new", "gates": {}}))
            write_cases(older)
            write_cases(newer)

            gate = phase_gate.Gate(newer)
            gate.design()
            self.assertTrue(any("与历史 run run-old 高度雷同" in g for g in gate.gaps), gate.gaps)

            (newer / "manifest.json").write_text(json.dumps({
                "runId": "run-new", "source": {"reusedFrom": "run-old"}, "gates": {},
            }))
            gate = phase_gate.Gate(newer)
            gate.design()
            self.assertEqual(gate.gaps, [])

            oldest = runs / "run-oldest"
            oldest.mkdir()
            (oldest / "manifest.json").write_text(json.dumps({"runId": "run-oldest", "gates": {}}))
            write_cases(oldest)
            (older / "manifest.json").write_text(json.dumps({
                "runId": "run-old", "source": {"reusedFrom": "run-oldest"}, "gates": {},
            }))
            gate = phase_gate.Gate(newer)
            gate.design()
            self.assertEqual(gate.gaps, [], gate.gaps)

            distinct = {
                "feature": "发货", "version": "V1.0", "source": "ship.md",
                "rules": [{"id": "R1", "ref": "1.1", "text": "已支付订单允许发货"}],
                "cases": [{"id": "TC-001", "group": "发货", "title": "正向-已支付订单发货成功",
                           "priority": "P0", "rules": ["R1"], "preconditions": ["订单已支付"],
                           "steps": ["点击发货"], "expected": ["状态变为已发货"]}],
                "codeSurvey": {"skipped": "独立新功能，未改动既有行为"},
            }
            (newer / "manifest.json").write_text(json.dumps({"runId": "run-new", "gates": {}}))
            write_cases(newer, doc=distinct)
            gate = phase_gate.Gate(newer)
            gate.design()
            self.assertEqual(gate.gaps, [])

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
