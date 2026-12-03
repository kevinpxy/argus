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

    def test_mobile_execution_rejects_lost_check_and_changed_outcome(self):
        test = {"caseId": "C1", "nodeId": "test_a", "outcome": "failed"}
        raw = {"schemaVersion": 1, "runs": [{"startedAt": "t", "tests": [test]}]}
        items = [{"caseId": "C1", "status": "passed", "attempts": [{"resultHash": phase_gate.digest(test)}]}]
        required = {"C1": [{"index": 0, "kind": "exact_text"}]}
        self.assertEqual(phase_gate.appium_result_gaps(raw, items, required), [
            "C1: 真机执行的断言与脚本计划不一致", "C1: 汇总状态与真机 attempt 结果不一致"])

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
        failed = {**record, "outcome": "failed", "scriptHash": "a"}
        repaired = {**record, "scriptHash": "b"}
        write(self.run / "evidence/appium-results.json", {"schemaVersion": 1, "runs": [
            {"startedAt": "t", "tests": [failed]}, {"startedAt": "t2", "tests": [repaired]}]})
        attempts = [{"status": "failed", "resultHash": phase_gate.digest(failed)},
                    {"status": "passed", "resultHash": phase_gate.digest(repaired)}]
        write(self.run / "results.json", [{"caseId": "C1", "status": "passed", "attempts": attempts}])
        self.assertEqual(gaps(self.run, "execution"), ["执行事实缺口：C1: 无 diagnosisRef"])
        write(self.run / "evidence/diagnosis/C1-1.md", {})
        write(self.run / "results.json", [{"caseId": "C1", "status": "passed", "attempts": attempts,
                                           "diagnosisRef": "evidence/diagnosis/C1-1.md"}])
        self.assertEqual(gaps(self.run, "execution"), [])
        write(self.run / "results.json", [{"caseId": "C1", "status": "passed",
                                           "attempts": [{"resultHash": phase_gate.digest(record)}]}])
        write(self.run / "evidence/appium-results.json", {"schemaVersion": 1, "runs": [{"startedAt": "t", "tests": [record]}]})
        self.manifest(["web", "mobile"], execution={"retries": 0})
        web_gaps = gaps(self.run, "execution")
        self.assertEqual(len(web_gaps), 1)
        self.assertIn("缺少 web runner 原始输出", web_gaps[0])


class WebFailureEvidenceGateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run = Path(self.tmp.name)
        write(self.run / "run-config.json", {"runId": "r1"})
        write(self.run / "manifest.json", {"runId": "r1", "platforms": ["web"], "execution": {"retries": 0}})
        write(self.run / "raw/playwright-results.json", {"suites": []})
        (self.run / "evidence/TC-1").mkdir(parents=True)
        self.diagnosis = self.run / "evidence/TC-1/diagnosis-1.md"
        self.diagnosis.write_text("定位器超时")
        write(self.run / "results.json", [{"caseId": "TC-1", "status": "failed",
                                           "diagnosisRef": "evidence/TC-1/diagnosis-1.md"}])

    def web_gaps(self):
        return [g for g in gaps(self.run, "execution") if "Web 失败证据" in g]

    def test_failed_web_case_needs_screenshot_or_trace_in_its_evidence_folder(self):
        self.assertEqual(len(self.web_gaps()), 1)
        (self.run / "evidence/TC-1/1").mkdir()
        (self.run / "evidence/TC-1/1/trace.zip").write_bytes(b"zip")
        self.assertEqual(self.web_gaps(), [])

    def test_diagnosis_marking_evidence_missing_is_accepted(self):
        self.diagnosis.write_text("截图含凭据未留存：evidence_missing")
        self.assertEqual(self.web_gaps(), [])

    def test_old_layout_run_is_not_rechecked(self):
        (self.run / "run-config.json").rename(self.run / "argus-model.json")
        self.assertEqual(self.web_gaps(), [])


class InteractionReviewGateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run = Path(self.tmp.name)
        self.tests = [{"caseId": "C1", "nodeId": "test_a", "outcome": "passed", "uiDriverUsed": True},
                      {"caseId": "C2", "nodeId": "test_b", "outcome": "skipped", "uiDriverUsed": True},
                      {"caseId": "API", "nodeId": "test_api", "outcome": "passed", "uiDriverUsed": False},
                      {"caseId": "legacy", "nodeId": "test_old", "outcome": "passed"}]
        self.raw = {"schemaVersion": 1, "runs": [{"startedAt": "t", "tests": self.tests}]}
        self.media = []
        for test in self.tests[:2]:
            test["evidenceDir"] = f"evidence/cases/{test['caseId']}/t"
            ref = test["evidenceDir"] + "/video.mp4"
            path = self.run / ref
            path.parent.mkdir(parents=True)
            path.write_bytes(b"existing video")
            test["evidence"] = {"video": ref}
            self.media.append(ref)
        write(self.run / "evidence/appium-results.json", self.raw)
        self.review = {"reviewer": "host-agent", "scope": "客户搜索页/展开筛选", "status": "normal",
                       "attemptHashes": [phase_gate.digest(t) for t in self.tests[:2]],
                       "actions": ["展开筛选并输入客户名称"], "observations": ["输入和筛选操作完成"],
                       "evidenceRefs": self.media[:], "limitations": [], "findings": []}

    def review_gaps(self, **kwargs):
        write(self.run / "evidence/interaction-review.json", {"schemaVersion": 1, "reviews": [self.review]})
        return phase_gate.interaction_review_gaps(self.run, self.raw, **kwargs)

    def test_execution_requires_new_ui_attempt_reviews_independent_of_assertions_or_outcome(self):
        write(self.run / "manifest.json", {"runId": "r1", "platforms": ["mobile"], "execution": {"retries": 0}})
        write(self.run / "results.json", [{"caseId": t["caseId"], "status": t["outcome"],
                                          "attempts": [{"resultHash": phase_gate.digest(t)}]} for t in self.tests])
        self.assertIn("宿主主动观察", " ".join(gaps(self.run, "execution")))
        self.assertEqual(self.review_gaps(), [])
        self.assertEqual(gaps(self.run, "execution"), [])

    def test_legacy_and_api_attempts_do_not_require_replay(self):
        self.raw["runs"][0]["tests"] = self.tests[2:]
        self.assertEqual(phase_gate.interaction_review_gaps(self.run, self.raw), [])
        self.tests[2]["uiDriverUsed"] = "false"
        self.assertIn("uiDriverUsed", " ".join(phase_gate.appium_raw_gaps(self.raw)))

    def test_review_is_bound_to_digest_and_covers_every_attempt_once(self):
        self.assertEqual(self.review_gaps(), [])
        self.tests[0]["durationMs"] = 8
        self.assertIn("原始记录不符", " ".join(self.review_gaps()))
        self.assertIn("缺少 1 个 UI attempt", " ".join(self.review_gaps()))
        self.review["attemptHashes"] = [phase_gate.digest(t) for t in self.tests[:2]] * 2
        self.assertIn("重复观察", " ".join(self.review_gaps()))

    def test_observations_need_actions_safe_existing_evidence_and_explicit_limits(self):
        for field, value in (("reviewer", ""), ("scope", ""), ("actions", []), ("observations", []),
                             ("evidenceRefs", ["../outside.png"]), ("evidenceRefs", ["evidence/missing.png"])):
            with self.subTest(field=field, value=value):
                original = self.review[field]
                self.review[field] = value
                self.assertTrue(self.review_gaps())
                self.review[field] = original
        self.review.update(status="unreviewable", evidenceRefs=[])
        self.assertIn("limitations", " ".join(self.review_gaps()))
        self.review["limitations"] = ["录屏不可用，无法观察输入后的页面"]
        self.assertEqual(self.review_gaps(), [])
        self.assertIn("观察限制", " ".join(self.review_gaps(report_text="通过")))
        self.assertEqual(self.review_gaps(report_text=self.review["limitations"][0]), [])

    def test_normal_reviews_need_nonempty_visual_evidence_for_each_attempt(self):
        self.review["evidenceRefs"] = ["evidence/appium-results.json"]
        self.assertEqual(sum("非空画面证据" in gap for gap in self.review_gaps()), 2)
        self.review["evidenceRefs"] = self.media[:1]
        self.assertEqual(sum("非空画面证据" in gap for gap in self.review_gaps()), 1)
        self.review["evidenceRefs"] = self.media[:]
        (self.run / self.media[0]).write_bytes(b"")
        self.assertEqual(sum("非空画面证据" in gap for gap in self.review_gaps()), 1)
        screenshot = self.run / self.tests[0]["evidenceDir"] / "host.png"
        screenshot.write_bytes(b"host screenshot")
        self.review["evidenceRefs"][0] = str(screenshot.relative_to(self.run))
        self.assertEqual(self.review_gaps(), [])

    def test_online_delivery_matches_confirmed_finding_to_its_readback_row(self):
        fingerprint = "c" * 64
        self.review.update(status="findings", findings=[{
            "status": "confirmed", "observation": "取消修改仍保存内容",
            "evidenceRefs": self.media[:1], "bugFingerprint": fingerprint}])
        self.assertEqual(self.review_gaps(), [])
        write(self.run / "manifest.json", {"runId": "r1"})
        write(self.run / "results.json", [{"caseId": t["caseId"], "status": t["outcome"],
                                          "attempts": [{"resultHash": phase_gate.digest(t)}]} for t in self.tests])
        write(self.run / "argus-model.json", {"runId": "r1", "config": {"delivery": {"mode": "online"}}})
        for stored in ("d" * 64, fingerprint):
            receipt = {"schemaVersion": 1, "runId": "r1", "status": "ONLINE_COMPLETED", "bugCount": 1}
            for table, row in (("bugTable", {"recordId": "bug1", "fingerprint": stored, "values": {"标题": "取消"}}),
                               ("runTable", {"recordId": "run1", "runId": "r1", "values": {"测试bug数": 1}})):
                ref = f"evidence/{table}.json"
                write(self.run / ref, {"runId": "r1", "rows": [row]})
                receipt[table] = {"url": "https://example.test/table", "readbackRef": ref,
                                  "readbackHash": phase_gate.file_hash(self.run / ref)}
            write(self.run / "publish.json", receipt)
            result = gaps(self.run, "delivery")
            if stored == fingerprint:
                self.assertEqual(result, [])
            else:
                self.assertIn("未纳入本 run 缺陷交付", " ".join(result))

    def test_confirmed_findings_reach_delivery_and_pending_remains_visible(self):
        confirmed = {"status": "confirmed", "observation": "操作后内容丢失",
                     "evidenceRefs": self.media[:1], "bugFingerprint": "b" * 64}
        pending = {"status": "pending", "observation": "第二个状态需要人工确认",
                   "evidenceRefs": self.media[1:]}
        self.review.update(status="findings", findings=[confirmed, pending])
        self.assertEqual(self.review_gaps(), [])
        self.assertIn("未纳入本 run 缺陷交付", " ".join(self.review_gaps(bug_fingerprints=set())))
        self.assertEqual(self.review_gaps(bug_fingerprints={confirmed["bugFingerprint"]}), [])
        self.assertIn("待确认观察", " ".join(self.review_gaps(report_text="通过")))
        self.assertEqual(self.review_gaps(report_text=pending["observation"]), [])
        del confirmed["bugFingerprint"]
        self.assertIn("bugFingerprint", " ".join(self.review_gaps()))


class FailedCaseReportTest(unittest.TestCase):
    def test_each_failed_case_needs_attribution_line_in_report(self):
        items = [{"caseId": "TC-033", "status": "failed"}, {"caseId": "TC-035", "status": "failed"},
                 {"caseId": "TC-001", "status": "passed"}]
        text = "| TC-033 | 失败 | 产品缺陷 BUG-004 |\n| TC-035 | 失败 | 见上 |\nTC-001 通过"
        self.assertEqual(phase_gate.failed_case_report_gaps(items, text),
                         ["report.md 未写明失败用例归因：TC-035"])
        text += "\n| TC-035 | 失败 | 待复现：接口 200 但画面仍为失败页 |"
        self.assertEqual(phase_gate.failed_case_report_gaps(items, text), [])


if __name__ == "__main__":
    unittest.main()
