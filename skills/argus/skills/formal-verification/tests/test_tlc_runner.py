import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import tlc_runner  # noqa: E402


SAMPLE_TLC_COUNTEREXAMPLE = """\
@!@!@STARTMSG 2190:0 @!@!@
Computing initial states...
Finished computing initial states: 1 distinct state generated.
@!@!@ENDMSG 2190 @!@!@
@!@!@STARTMSG 2110:1 @!@!@
Invariant NoDoubleRefund is violated.
@!@!@ENDMSG 2110 @!@!@
@!@!@STARTMSG 2217:4 @!@!@
1: <Initial predicate>
/\\ status = "PENDING"
/\\ refunded = 0
@!@!@ENDMSG 2217 @!@!@
@!@!@STARTMSG 2217:4 @!@!@
2: <RetryRefund line 15, col 5 to line 18, col 30 of module RefundRace>
/\\ status = "REFUNDING"
/\\ refunded = 1
@!@!@ENDMSG 2217 @!@!@
@!@!@STARTMSG 2217:4 @!@!@
3: <CallbackSuccess line 20, col 5 to line 23, col 30 of module RefundRace>
/\\ status = "REFUNDED"
/\\ refunded = 2
@!@!@ENDMSG 2217 @!@!@
@!@!@STARTMSG 2199:0 @!@!@
14 states generated, 8 distinct states found, 0 states left on queue.
@!@!@ENDMSG 2199 @!@!@
"""


class TlcRunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.run_dir = self.root / "run"
        self.run_dir.mkdir()
        (self.run_dir / "manifest.json").write_text(
            json.dumps({"schemaVersion": 1, "runId": "r1", "gates": {}}),
            encoding="utf-8",
        )
        self.spec = self.root / "RefundRace.tla"
        self.cfg = self.root / "RefundRace.cfg"
        self.spec.write_text("---- MODULE RefundRace ----\n====\n", encoding="utf-8")
        self.cfg.write_text("INIT Init\nNEXT Next\nINVARIANT NoDoubleRefund\n", encoding="utf-8")

    def test_parse_tlc_tool_output_extracts_trace_and_counts(self):
        parsed = tlc_runner.parse_tlc_tool_output(SAMPLE_TLC_COUNTEREXAMPLE)
        self.assertEqual(parsed["statesDistinct"], 8)
        self.assertEqual(parsed["statesGenerated"], 14)
        self.assertEqual(parsed["violatedRule"], {"kind": "invariant", "name": "NoDoubleRefund"})
        self.assertEqual(len(parsed["trace"]), 3)
        self.assertEqual(parsed["trace"][0]["action"], "Initial predicate")
        self.assertIn("RetryRefund", parsed["trace"][1]["action"])
        self.assertIn("refunded = 2", parsed["trace"][2]["state"])

    def test_missing_toolchain_marks_unverified_and_writes_note(self):
        unavailable = {
            "status": "NOT_INSTALLED",
            "reason": "未找到 tla2tools.jar",
            "java": {"status": "READY", "path": "/usr/bin/java"},
            "tla2tools": {"status": "NOT_INSTALLED", "verified": False},
        }
        with patch.object(tlc_runner, "probe_toolchain", return_value=unavailable):
            code, rep = tlc_runner.run_check(
                self.run_dir, self.spec, self.cfg, check_id="refund-race", ac_ids=["AC-1"]
            )
        self.assertEqual(code, 2)
        self.assertEqual(rep["status"], "UNVERIFIED")
        manifest = json.loads((self.run_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["gates"]["formalVerification"]["status"], "BLOCKED")
        self.assertIn("未验证", manifest["gates"]["formalVerification"]["reason"])
        notes = json.loads((self.run_dir / "cases/notes.json").read_text(encoding="utf-8"))["notes"]
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["category"], "形式化未验证")
        self.assertIn("formal/results.json", notes[0]["sourceRefs"])

    def test_counterexample_sync_cases_binds_real_cases_and_passes_gate(self):
        ready_probe = {
            "status": "READY",
            "java": {"status": "READY", "path": "/usr/bin/java"},
            "tla2tools": {"status": "FOUND", "path": "/tmp/tla2tools.jar", "tlcVersion": "2.19"},
        }
        mocked_tlc = {
            "status": "COUNTEREXAMPLE",
            "stage": "TLC",
            "sanyExitCode": 0,
            "tlcExitCode": 12,
            "durationMs": 42,
            "command": "java -cp tla2tools.jar tlc2.TLC RefundRace",
            "rawOutput": SAMPLE_TLC_COUNTEREXAMPLE,
            "parsed": tlc_runner.parse_tlc_tool_output(SAMPLE_TLC_COUNTEREXAMPLE),
        }
        with patch.object(tlc_runner, "probe_toolchain", return_value=ready_probe), \
             patch.object(tlc_runner, "_invoke_tlc_single", return_value=mocked_tlc):
            code, rep = tlc_runner.run_check(
                self.run_dir,
                self.spec,
                self.cfg,
                check_id="refund-race",
                ac_ids=["AC-3"],
                scenario_ids=["SCN-FV-1"],
            )
        self.assertEqual(code, 1)
        self.assertEqual(rep["status"], "COUNTEREXAMPLE")
        ce_md = (self.run_dir / "formal/refund-race/counterexample.md").read_text(encoding="utf-8")
        self.assertIn("反例操作轨迹", ce_md)
        self.assertIn("RetryRefund", ce_md)
        self.assertFalse((self.run_dir / "formal/refund-race/chart.mmd").exists())
        findings = json.loads((self.run_dir / "cases/formal/findings.json").read_text(encoding="utf-8"))
        self.assertEqual(findings["findings"][0]["findingId"], "FV-refund-race")
        self.assertEqual(findings["findings"][0]["disposition"], "pending_case")

        # emit-scenarios creates SCN-FV-1
        tlc_runner.sync_cases(self.run_dir, emit_scenarios=True)
        scenarios = json.loads((self.run_dir / "cases/scenarios.json").read_text(encoding="utf-8"))
        self.assertEqual([s["scenarioId"] for s in scenarios], ["SCN-FV-1"])

        # Reject binding to nonexistent caseId
        with self.assertRaisesRegex(ValueError, "不存在"):
            tlc_runner.sync_cases(self.run_dir, mark_covered=["FV-refund-race=CASE-404"])

        # Bind to real case in cases.json
        (self.run_dir / "cases/cases.json").write_text(
            json.dumps([
                {
                    "caseId": "CASE-FV-1",
                    "scenarioIds": ["SCN-FV-1"],
                    "steps": [{"id": "s1", "action": "触发重试后并发回调"}],
                    "assertions": [{"stepId": "s1", "expected": "仅退款一次"}],
                }
            ]),
            encoding="utf-8",
        )
        sync_code, sync_rep = tlc_runner.sync_cases(self.run_dir, auto_match=True)
        self.assertEqual(sync_code, 0)
        self.assertEqual(sync_rep["status"], "PASSED")
        manifest = json.loads((self.run_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["gates"]["formalVerification"]["status"], "PASSED")

    def test_install_verifies_sha256_and_runs_smoke(self):
        fake_jar = self.root / "fake.jar"
        fake_jar.write_bytes(b"fake-tla-jar-content")
        good_sha = hashlib.sha256(b"fake-tla-jar-content").hexdigest()
        state_dir = self.root / "state"
        with patch.object(tlc_runner, "_find_java", return_value={"status": "READY", "path": "/usr/bin/java", "major": 17}):
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                tlc_runner.install_tlc(state_dir, fake_jar.as_uri(), "0" * 64)
            with patch.object(tlc_runner, "_run_smoke_check", return_value=(True, "ok")), \
                 patch.object(tlc_runner, "probe_toolchain", return_value={"tla2tools": {"tlcVersion": "2.19"}}):
                res = tlc_runner.install_tlc(state_dir, fake_jar.as_uri(), good_sha)
        self.assertEqual(res["status"], "READY")
        self.assertTrue(res["smokePassed"])
        self.assertTrue((state_dir / "tools/tla2tools.jar").is_file())


if __name__ == "__main__":
    unittest.main()
