import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/timing.py"


class TimingTest(unittest.TestCase):
    def test_evidence_command_is_measured(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            (run / 'manifest.json').write_text('{}')
            stage = 'evidence'
            result = subprocess.run([sys.executable, str(SCRIPT), str(run), 'run',
                                     '--stage', stage, '--exec', sys.executable, '-c',
                                     'from pathlib import Path; Path(' + repr(str(run / stage)) + ').write_text("executed")'],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual((run / stage).read_text(), 'executed')
            result = subprocess.run([sys.executable, str(SCRIPT), str(run), 'summary', '--json'],
                                    capture_output=True, text=True, check=True)
            rows = {row['stage']: row for row in json.loads(result.stdout)['stages']}
            self.assertEqual(rows[stage]['status'], 'measured')
            self.assertGreater(rows[stage]['observedMs'], 0)

    def test_run_records_real_command_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            (run / "manifest.json").write_text("{}")
            result = subprocess.run([sys.executable, str(SCRIPT), str(run), "run",
                                     "--stage", "generation", "--exec", sys.executable,
                                     "-c", "raise SystemExit(3)"], capture_output=True, text=True)
            self.assertEqual(result.returncode, 3, result.stderr)
            slot = json.loads((run / "manifest.json").read_text())["timing"]["generation"]
            self.assertLess(slot["startedAt"], slot["endedAt"])
            metric = json.loads((run / "timing.metrics.jsonl").read_text())
            self.assertEqual(metric["status"], "FAILED")

    def test_stamp_keeps_the_first_start_and_other_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps({
                "timing": {"review": {"approvedAt": "2026-11-11T10:00:00+08:00"}}
            }), encoding="utf-8")
            start = subprocess.run([sys.executable, str(SCRIPT), str(root), "stamp",
                                    "--stage", "exploration", "--event", "start"],
                                   capture_output=True, text=True)
            self.assertEqual(start.returncode, 0, start.stdout)
            first = json.loads(start.stdout)["startedAt"]
            again = subprocess.run([sys.executable, str(SCRIPT), str(root), "stamp",
                                    "--stage", "exploration", "--event", "start"],
                                   capture_output=True, text=True)
            self.assertEqual(json.loads(again.stdout)["startedAt"], first)
            end = subprocess.run([sys.executable, str(SCRIPT), str(root), "stamp",
                                  "--stage", "exploration", "--event", "end"],
                                 capture_output=True, text=True)
            self.assertEqual(end.returncode, 0, end.stdout)
            saved = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(saved["timing"]["review"]["approvedAt"], "2026-11-11T10:00:00+08:00")
            self.assertEqual(saved["timing"]["exploration"]["startedAt"], first)
            self.assertIn("endedAt", saved["timing"]["exploration"])
            missing = subprocess.run([sys.executable, str(SCRIPT), str(root), "stamp",
                                      "--stage", "publish", "--event", "end"],
                                     capture_output=True, text=True)
            self.assertEqual(missing.returncode, 2)

    def run_cli(self, run, *args):
        return subprocess.run([sys.executable, str(SCRIPT), str(run), *args], capture_output=True, text=True)

    def test_unknown_stage_never_blocks_the_wrapped_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            (run / "manifest.json").write_text("{}")
            marker = run / "ran"
            result = self.run_cli(run, "run", "--stage", "no-such-stage", "--exec", sys.executable, "-c",
                                  f"import sys; open({str(marker)!r}, 'w').write('x'); sys.exit(4)")
            self.assertTrue(marker.exists(), "业务命令必须照常执行")
            self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
            self.assertIn("计时", result.stderr)

    def test_design_total_is_a_recordable_stage(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            (run / "manifest.json").write_text("{}")
            for event in ("start", "end"):
                result = self.run_cli(run, "stamp", "--stage", "designTotal", "--event", event)
                self.assertEqual(result.returncode, 0, result.stdout)
            slot = json.loads((run / "manifest.json").read_text())["timing"]["designTotal"]
            self.assertGreaterEqual(slot["wallMs"], 0)

    def test_times_are_utc(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            (run / "manifest.json").write_text("{}")
            self.run_cli(run, "stamp", "--stage", "generation", "--event", "start")
            self.run_cli(run, "stamp", "--stage", "generation", "--event", "end")
            slot = json.loads((run / "manifest.json").read_text())["timing"]["generation"]
            self.assertTrue(slot["startedAt"].endswith("+00:00"), slot)
            self.assertTrue(slot["endedAt"].endswith("+00:00"), slot)

    def test_repeated_runs_do_not_count_the_idle_gap(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            (run / "manifest.json").write_text("{}")
            for _ in range(2):
                self.run_cli(run, "run", "--stage", "evidence", "--exec", sys.executable, "-c",
                             "import time; time.sleep(0.2)")
                time.sleep(1.0)
            slot = json.loads((run / "manifest.json").read_text())["timing"]["evidence"]
            self.assertEqual(len(slot["segments"]), 2)
            self.assertLess(slot["wallMs"], 900, slot)
            self.assertGreaterEqual(slot["wallMs"], 350, slot)

    def test_queue_round_does_not_erase_prior_stamp_or_round(self):
        from datetime import datetime, timezone
        sys.path.insert(0, str(SCRIPT.parent))
        import timing
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            manifest = run / "manifest.json"
            manifest.write_text("{}")
            self.run_cli(run, "stamp", "--stage", "exploration", "--event", "start")
            first = json.loads(manifest.read_text())["timing"]["exploration"]["startedAt"]

            def iso(ts):
                return datetime.fromtimestamp(ts, timezone.utc).isoformat()

            base = time.time() + 5
            for index, (a, b) in enumerate(((base, base + 10), (base + 50, base + 60))):
                timing.update(manifest, lambda t, a=a, b=b, index=index: timing.merge_segment(
                    t, "exploration", f"queue-{index}",
                    {"startedAt": iso(a), "endedAt": iso(b)}, probe="scheduler.py", queueStateRef=f"s{index}"))
            self.run_cli(run, "stamp", "--stage", "exploration", "--event", "end")
            slot = json.loads(manifest.read_text())["timing"]["exploration"]
            self.assertEqual(slot["startedAt"], first, "调度器不得覆盖主 Agent 的开始时间")
            self.assertLessEqual(slot["startedAt"], slot["endedAt"])
            self.assertEqual(len(slot["segments"]), 3)
            self.assertEqual(slot["queueStateRef"], "s1")

    def test_summary_reports_idle_share_and_uncovered_time(self):
        from datetime import datetime, timezone
        sys.path.insert(0, str(SCRIPT.parent))
        import timing

        def iso(ts):
            return datetime.fromtimestamp(ts, timezone.utc).isoformat()

        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            manifest = run / "manifest.json"
            manifest.write_text("{}")
            for stage, a, b in (("designTotal", 0, 100), ("exploration", 10, 40),
                                ("generation", 30, 60), ("caseReview", 80, 90)):
                timing.update(manifest, lambda t, stage=stage, a=a, b=b: timing.merge_segment(
                    t, stage, "probe", {"startedAt": iso(a), "endedAt": iso(b), "wallMs": (b - a) * 1000.0}))
            rows = [{"stage": "generation", "recordedAt": 1, "durationMs": 20000, "status": "PASSED", "task": f"t{i}",
                     "attempt": 1, "usage": {"workerSeconds": 12, "agentIdleSeconds": 3, "queueSeconds": 5}}
                    for i in range(2)]
            (run / "timing.metrics.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
            report = json.loads(self.run_cli(run, "summary", "--json").stdout)
            generation = next(row for row in report["stages"] if row["stage"] == "generation")
            self.assertEqual((generation["workerMs"], generation["idleMs"], generation["queueMs"]),
                             (24000, 6000, 10000))
            self.assertEqual(report["designTotalMs"], 100000)
            self.assertEqual(report["uncoveredMs"], 40000, "并集 [10,60]+[80,90]=60s，其余 40s 为编排/人工等待")
            self.assertNotIn("designTotal", [r["stage"] for r in report["ranking"]])
            self.assertEqual(report["ranking"][0]["share"], 0.3)
            self.assertEqual(report["slowest"]["stage"] in ("exploration", "generation"), True)
            text = self.run_cli(run, "summary").stdout
            self.assertIn("未覆盖", text)

    def test_summary_marks_uncovered_unknown_without_design_total(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            (run / "manifest.json").write_text("{}")
            self.run_cli(run, "run", "--stage", "evidence", "--exec", sys.executable, "-c", "pass")
            report = json.loads(self.run_cli(run, "summary", "--json").stdout)
            self.assertEqual(report["uncoveredMs"], "unknown")
            self.assertEqual(report["designTotalMs"], "unknown")

    def test_gaps_command_blocks_handwritten_slots(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            (run / "manifest.json").write_text(json.dumps({"timing": {
                "publish": {"startedAt": "2026-01-01T00:00:00+00:00", "endedAt": "2026-01-01T00:01:00+00:00"}}}))
            result = self.run_cli(run, "gaps")
            self.assertEqual(result.returncode, 2)
            self.assertIn("publish", result.stdout)
            self.run_cli(run, "run", "--stage", "evidence", "--exec", sys.executable, "-c", "pass")


if __name__ == "__main__":
    unittest.main()
