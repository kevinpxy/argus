import csv
import hashlib
import json
import subprocess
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

        write(phase_gate.run_layout.path(self.run_dir, "caseReviewBaseline"), {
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

        stages = ["review", "target", "scripts", "execution", "delivery", "report", "completed"]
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
        self.assertTrue(any("交付" in gap for gap in self.report_gaps()))
        self.local_delivery()
        self.assertEqual(self.report_gaps(), [], "未计时不阻断报告，但必须完成所选交付")

    def test_report_gate_blocks_unstopped_mobile_services_and_runtime_temp_marker(self):
        write(self.run_dir / "report.md", "计划 执行 通过 门禁 耗时：unknown")
        self.local_delivery()
        self.assertEqual(self.report_gaps(), [])
        for rel, token in (
            ("evidence/appium/server.json", "Appium Server 未停止"),
            ("evidence/wda/IOS-UDID.json", "iOS WDA 未停止"),
            ("evidence/network/proxy.json", "mitmdump 未停止"),
            ("evidence/network/device-proxy.json", "设备网络代理未恢复"),
            ("evidence/network/current-case", "运行临时标记未清理"),
        ):
            with self.subTest(rel=rel):
                path = self.run_dir / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("{}" if rel.endswith(".json") else "")
                gaps = self.report_gaps()
                self.assertTrue(any(token in g and "cleanup.py" in g for g in gaps), gaps)
                path.unlink()
        self.assertEqual(self.report_gaps(), [])

    def local_delivery(self, mode="local", bugs=None):
        write(self.run_dir / "manifest.json", {"runId": "r1", "bugs": bugs or []})
        write(self.run_dir / "argus-model.json", {"schemaVersion": 1, "runId": "r1",
              "config": {"delivery": {"mode": mode}, "bugPublisher": {"localFormat": "csv"}}})
        receipt = {"schemaVersion": 1, "runId": "r1", "status": "LOCAL_COMPLETED", "format": "csv",
                   "deliveryBugRows": 0, "deliveryRunRows": 1, "deliveryHashes": {}}
        for key, title, headers, rows in (
            ("bugDelivery", "Bug列表", ["优先级", "模块", "标题描述", "操作步骤", "证据（截图）", "期望"], []),
            ("summaryDelivery", "测试汇总表", ["测试功能概述", "用例数", "覆盖率", "通过率", "测试bug数", "未执行或失败的用例", "执行人", "执行时间"],
             [["测试", "1", "1 / 1 (100%)", "1 / 1 (100%)", "0", "无", "tester", "2026-11-27T00:00:00+00:00"]])):
            path = self.run_dir / "delivery" / f"20261127-测试-{title}.csv"
            path.parent.mkdir(exist_ok=True)
            with path.open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(headers)
                writer.writerows(rows)
            receipt[key] = str(path)
            receipt["deliveryHashes"][path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
        write(self.run_dir / "local-publish.json", receipt)
        return receipt

    def delivery_gaps(self):
        gate = phase_gate.Gate(self.run_dir)
        gate.delivery()
        return gate.gaps

    def online_delivery(self):
        receipt = {"schemaVersion": 1, "runId": "r1", "status": "ONLINE_COMPLETED", "bugCount": 0}
        for key, rows in (("bugTable", []), ("runTable", [{"runId": "r1", "recordId": "record-1", "values": {"测试bug数": 0}}])):
            ref = f"evidence/{key}-readback.json"
            write(self.run_dir / ref, {"runId": "r1", "rows": rows})
            receipt[key] = {"url": "https://example.test/table", "readbackRef": ref,
                            "readbackHash": phase_gate.file_hash(self.run_dir / ref)}
        write(self.run_dir / "publish.json", receipt)
        return receipt

    def test_delivery_gate_checks_files_format_hash_and_current_bug_count(self):
        receipt = self.local_delivery()
        self.assertEqual(self.delivery_gaps(), [])
        Path(receipt["bugDelivery"]).write_text("tampered")
        self.assertTrue(self.delivery_gaps())
        self.local_delivery(bugs=[{"fingerprint": "confirmed-product-bug"}])
        self.assertTrue(any("缺陷数" in gap for gap in self.delivery_gaps()))
        self.local_delivery()
        snapshot = phase_gate.read_json(self.run_dir / "argus-model.json")
        snapshot["config"]["bugPublisher"]["localFormat"] = "xlsx"
        write(self.run_dir / "argus-model.json", snapshot)
        self.assertTrue(self.delivery_gaps(), "CSV 不能冒充所选 Excel")

    def test_delivery_gate_online_both_and_authorized_fallback(self):
        self.local_delivery(mode="both")
        self.assertTrue(self.delivery_gaps(), "both 只完成本地不能结束")
        self.online_delivery()
        self.assertEqual(self.delivery_gaps(), [])
        (self.run_dir / "evidence/runTable-readback.json").write_text("tampered")
        self.assertTrue(self.delivery_gaps())
        manifest = {"runId": "r1", "bugs": [], "publication": {
            "requestedDelivery": "both", "acceptedDelivery": "local", "reason": "无在线权限"}}
        write(self.run_dir / "manifest.json", manifest)
        self.assertTrue(self.delivery_gaps(), "缺少用户选择不能改成交付本地")
        manifest["publication"]["userChoice"] = "本次选择本地正式交付"
        write(self.run_dir / "manifest.json", manifest)
        self.assertEqual(self.delivery_gaps(), [])
        del manifest["publication"]["userChoice"]
        write(self.run_dir / "manifest.json", manifest)
        snapshot = phase_gate.read_json(self.run_dir / "argus-model.json")
        snapshot["config"]["delivery"]["onFailure"] = "local"
        write(self.run_dir / "argus-model.json", snapshot)
        self.assertEqual(self.delivery_gaps(), [], "保存的回退策略已授权")

    def test_first_publication_choice_uses_overlay_without_mutating_snapshot(self):
        self.local_delivery()
        snapshot = phase_gate.read_json(self.run_dir / "argus-model.json")
        snapshot["deliveryConfiguredAtFreeze"] = False
        snapshot["config"] = {"delivery": {"mode": "online", "requiresReadback": True},
                              "bugPublisher": {"provider": "none", "enabled": False}}
        write(self.run_dir / "argus-model.json", snapshot)
        write(self.run_dir / "manifest.json", {"runId": "r1", "bugs": [], "publication": {
            "delivery": {"mode": "local"}, "bugPublisher": {"localFormat": "csv"}}})
        self.assertEqual(self.delivery_gaps(), [])
        self.assertEqual(phase_gate.read_json(self.run_dir / "argus-model.json"), snapshot)

    def test_frozen_local_format_cannot_be_replaced_by_manifest(self):
        self.local_delivery()
        snapshot = phase_gate.read_json(self.run_dir / "argus-model.json")
        snapshot["config"]["bugPublisher"]["localFormat"] = "xlsx"
        write(self.run_dir / "argus-model.json", snapshot)
        write(self.run_dir / "manifest.json", {"runId": "r1", "bugs": [],
              "publication": {"localFormat": "csv"}})
        self.assertTrue(self.delivery_gaps())

    def test_online_receipt_requires_actual_record_readback(self):
        self.local_delivery(mode="online")
        self.assertTrue(self.delivery_gaps(), "本地完成不能冒充在线完成")
        receipt = self.online_delivery()
        self.assertEqual(self.delivery_gaps(), [])
        ref = self.run_dir / receipt["runTable"]["readbackRef"]
        write(ref, {"runId": "r1", "rows": [{"runId": "r1", "values": {"测试bug数": 0}}]})
        receipt["runTable"]["readbackHash"] = phase_gate.file_hash(ref)
        write(self.run_dir / "publish.json", receipt)
        self.assertTrue(self.delivery_gaps(), "没有平台记录 ID 的空壳回执不能完成")

    def test_delivery_and_report_block_when_raw_output_exists_without_results_json(self):
        self.local_delivery()
        write(self.run_dir / "report.md", "计划 执行 通过 门禁 耗时：unknown")
        write(self.run_dir / "evidence/playwright-results.json", {"suites": []})
        self.assertTrue(any("results.json" in gap for gap in self.delivery_gaps()))
        self.assertTrue(any("results.json" in gap for gap in self.report_gaps()))
        write(self.run_dir / "results.json", {"schemaVersion": 1, "results": [{"caseId": "TC-1", "status": "passed"}]})
        self.assertEqual(self.delivery_gaps(), [])
        self.assertEqual(self.report_gaps(), [])

    def test_phase_gate_cli_prints_next_step_after_execution_and_delivery_pass(self):
        write(self.run_dir / "manifest.json", {"runId": "r1", "platforms": ["web"], "execution": {"retries": 0}})
        write(self.run_dir / "evidence/playwright-results.json", {"suites": []})
        write(self.run_dir / "results.json", {"schemaVersion": 1, "results": [
            {"caseId": "TC-1", "status": "passed", "attempts": [{"resultHash": "abc"}]}]})
        exec_proc = subprocess.run(
            [sys.executable, str(ARGUS_SCRIPTS / "phase_gate.py"), str(self.run_dir), "--phase", "execution"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(exec_proc.returncode, 0, exec_proc.stdout + exec_proc.stderr)
        self.assertIn("bug-reporter", exec_proc.stdout)
        self.assertIn("--phase delivery", exec_proc.stdout)
        self.assertIn("--phase report", exec_proc.stdout)

        self.local_delivery()
        deliv_proc = subprocess.run(
            [sys.executable, str(ARGUS_SCRIPTS / "phase_gate.py"), str(self.run_dir), "--phase", "delivery", "--json"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(deliv_proc.returncode, 0, deliv_proc.stdout + deliv_proc.stderr)
        payload = json.loads(deliv_proc.stdout)
        self.assertEqual(payload["status"], "PASSED")
        self.assertIn("--phase report", payload["nextStep"])
        self.assertIn("report.md", payload["nextStep"])

if __name__ == "__main__":
    unittest.main()
