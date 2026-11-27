import json
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
SCRIPTS = SKILL / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SKILL.parent / "argus/scripts"))
import results
from common import digest

SPEC = textwrap.dedent('''
    import pytest

    @pytest.mark.case("C-1")
    def test_passes():
        assert True

    @pytest.mark.case("C-2")
    def test_fails():
        assert 1 == 2, "visible value differs"

    @pytest.mark.case("C-3")
    @pytest.mark.needs("network-observe", "ui")
    def test_needs_proxy():
        assert True
''')


def run(*args, cwd=None):
    return subprocess.run([sys.executable, "-B", *map(str, args)], capture_output=True, text=True, cwd=cwd)


class HarnessTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run_dir = Path(self.tmp.name) / "run"
        self.run_dir.mkdir()
        result = run(SCRIPTS / "scaffold.py", self.run_dir)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.harness = self.run_dir / "harness"
        (self.harness / "tests").mkdir(exist_ok=True)
        (self.harness / "tests/test_sample.py").write_text(SPEC)

    def test_scaffold_keeps_existing_files(self):
        (self.harness / "conftest.py").write_text("# customized\n")
        result = run(SCRIPTS / "scaffold.py", self.run_dir)
        self.assertEqual(result.returncode, 0)
        self.assertEqual((self.harness / "conftest.py").read_text(), "# customized\n")
        self.assertIn("conftest.py", json.loads(result.stdout)["kept"])
        self.assertEqual(json.loads(result.stdout)["differsFromTemplate"], ["conftest.py"])

    def test_discovery_writes_case_and_automation_ref(self):
        result = run(SCRIPTS / "discover.py", self.run_dir)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        discovered = json.loads((self.run_dir / "cases/discovered.txt").read_text())
        self.assertEqual(discovered[0], {"caseId": "C-1", "automationRef": "harness/tests/test_sample.py::test_passes"})
        self.assertEqual([d["caseId"] for d in discovered], ["C-1", "C-2", "C-3"])

    def test_discovery_blocks_missing_or_duplicate_case_markers(self):
        (self.harness / "tests/test_extra.py").write_text(
            "import pytest\n\ndef test_unmarked():\n    pass\n\n"
            "@pytest.mark.case('C-1')\ndef test_again():\n    pass\n")
        result = run(SCRIPTS / "discover.py", self.run_dir)
        self.assertEqual(result.returncode, 2)
        self.assertIn("test_unmarked", result.stdout)
        self.assertIn("duplicate caseId C-1", result.stdout)
        self.assertFalse((self.run_dir / "cases/discovered.txt").exists())

    def test_runner_writes_raw_results_and_blocks_missing_capability(self):
        (self.run_dir / "capabilities.json").write_text(json.dumps({"available": ["ui"]}))
        run("-m", "pytest", "-q", "-p", "no:cacheprovider", cwd=self.harness)
        raw = json.loads((self.run_dir / "evidence/appium-results.json").read_text())
        tests = {t["caseId"]: t for t in raw["runs"][0]["tests"]}
        self.assertEqual(tests["C-1"]["outcome"], "passed")
        self.assertEqual(tests["C-2"]["outcome"], "failed")
        self.assertIn("visible value differs", tests["C-2"]["error"])
        self.assertEqual(tests["C-3"]["outcome"], "blocked")
        self.assertEqual(tests["C-3"]["blockedReason"], "missing capability: network-observe")
        self.assertEqual(tests["C-1"]["nodeId"], "tests/test_sample.py::test_passes")

        run("-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_sample.py::test_fails", cwd=self.harness)
        raw = json.loads((self.run_dir / "evidence/appium-results.json").read_text())
        self.assertEqual(len(raw["runs"]), 2)

    def recording_cases(self, *, start_error=None, stop_error=None, scope="session", fail=False):
        (self.harness / "tests/conftest.py").write_text(textwrap.dedent(f'''
            import base64
            import json
            from pathlib import Path
            import pytest

            RUN = Path(__file__).resolve().parents[2]
            CALLS = RUN / "calls.json"

            class Driver:
                def command(self, name, error):
                    calls = json.loads(CALLS.read_text()) if CALLS.exists() else []
                    calls.append(name)
                    CALLS.write_text(json.dumps(calls))
                    if error:
                        raise RuntimeError(error)

                def start_recording_screen(self):
                    self.command("start", {start_error!r})

                def stop_recording_screen(self):
                    self.command("stop", {stop_error!r})
                    return base64.b64encode(b"video").decode()

                def get_screenshot_as_file(self, path):
                    Path(path).write_bytes(b"screenshot")

                page_source = "<page/>"

                def get_log(self, kind):
                    return [{{"message": "device log"}}]

            @pytest.fixture(scope={scope!r})
            def driver():
                return Driver()

            @pytest.fixture
            def target():
                return {{"platform": "android"}}
        '''))
        (self.harness / "tests/test_sample.py").write_text(textwrap.dedent(f'''
            import pytest

            @pytest.mark.case("C-1")
            def test_first(driver):
                assert True

            @pytest.mark.case("C-2")
            def test_second(driver, target):
                assert {not fail!r}, "business failure"
        '''))
        result = run("-m", "pytest", "-q", "-p", "no:cacheprovider", cwd=self.harness)
        raw = json.loads((self.run_dir / "evidence/appium-results.json").read_text())
        tests = raw["runs"][0]["tests"]
        calls = json.loads((self.run_dir / "calls.json").read_text())
        self.assertEqual((self.run_dir / "evidence/network/current-case").read_text(), "")
        return result, tests, calls

    def test_confirmed_recording_unavailability_is_cached_for_the_session(self):
        messages = (
            "No screen recordings have been stored on the device so far",
            "The expected screen record file '/sdcard/recording.mp4' does not exist after 5000ms",
        )
        for message in messages:
            for phase in ("start", "stop"):
                with self.subTest(message=message, phase=phase):
                    result, tests, calls = self.recording_cases(**{phase + "_error": message})
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual([test["outcome"] for test in tests], ["passed", "passed"])
                    self.assertEqual(calls, ["start"] if phase == "start" else ["start", "stop"])
                    for test in tests:
                        self.assertIn(message, test["evidence"]["videoError"])
                        self.assertNotIn("video", test["evidence"])
                    (self.run_dir / "calls.json").unlink()
                    (self.run_dir / "evidence/appium-results.json").unlink()

    def test_recording_unavailability_does_not_leak_to_a_new_driver(self):
        result, tests, calls = self.recording_cases(
            start_error="No screen recordings have been stored on the device so far", scope="function")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls, ["start", "start"])

    def test_unknown_recording_errors_still_fail_and_clear_the_case_marker(self):
        for phase in ("start", "stop"):
            with self.subTest(phase=phase):
                result, tests, calls = self.recording_cases(**{phase + "_error": "session disconnected"})
                self.assertEqual(result.returncode, 1)
                self.assertEqual([test["outcome"] for test in tests], ["error", "error"])
                self.assertTrue(all("session disconnected" in test["error"] for test in tests))
                self.assertEqual(calls, ["start", "start"] if phase == "start" else ["start", "stop"] * 2)
                (self.run_dir / "calls.json").unlink()
                (self.run_dir / "evidence/appium-results.json").unlink()

    def test_business_failure_keeps_its_evidence_when_recording_is_unavailable(self):
        result, tests, calls = self.recording_cases(
            stop_error="No screen recordings have been stored on the device so far", fail=True)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(tests[1]["outcome"], "failed")
        self.assertIn("business failure", tests[1]["error"])
        for name in ("screenshot", "page-source", "device"):
            self.assertTrue((self.run_dir / tests[1]["evidence"][name]).is_file())

    def test_available_recording_is_saved_for_each_case(self):
        result, tests, calls = self.recording_cases()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls, ["start", "stop"] * 2)
        for test in tests:
            self.assertEqual((self.run_dir / test["evidence"]["video"]).read_bytes(), b"video")


class ResultsTest(unittest.TestCase):
    def raw(self):
        def test(case, outcome, **extra):
            return {"caseId": case, "nodeId": f"tests/t.py::{case}", "outcome": outcome, "durationMs": 5,
                    "startedAt": "2026-11-26T00:00:00+00:00", **extra}
        return {"schemaVersion": 1, "runner": "pytest-appium", "runs": [
            {"startedAt": "t1", "finishedAt": "t2", "tests": [
                test("C-1", "passed"), test("C-2", "failed", error="boom"),
                test("C-3", "blocked", blockedReason="missing capability: x")]},
            {"startedAt": "t3", "finishedAt": "t4", "tests": [test("C-2", "passed")]}]}

    def test_convert_groups_attempts_and_marks_flaky(self):
        raw = self.raw()
        converted = {item["caseId"]: item for item in results.convert(raw)}
        self.assertEqual(converted["C-1"]["status"], "passed")
        self.assertEqual(converted["C-2"]["status"], "flaky")
        self.assertEqual(converted["C-2"]["diagnosisRef"], "evidence/diagnosis/C-2-1.md")
        self.assertEqual([a["status"] for a in converted["C-2"]["attempts"]], ["failed", "passed"])
        self.assertEqual(converted["C-2"]["attempts"][0]["resultHash"], digest(raw["runs"][0]["tests"][1]))
        self.assertEqual(converted["C-3"]["status"], "blocked")
        self.assertEqual(converted["C-3"]["blockedReason"], "missing capability: x")
        self.assertNotIn("diagnosisRef", converted["C-1"])

    def test_cli_writes_results_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            (run_dir / "evidence").mkdir()
            (run_dir / "evidence/appium-results.json").write_text(json.dumps(self.raw()))
            result = run(SCRIPTS / "results.py", run_dir)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            written = json.loads((run_dir / "results.json").read_text())
            self.assertEqual(len(written["results"]), 3)

    def test_invalid_raw_output_is_rejected(self):
        for raw in ({}, {"schemaVersion": 1, "runs": []},
                    {"schemaVersion": 1, "runs": [{"tests": [{"caseId": "C-1", "outcome": "ok"}]}]}):
            with self.assertRaises(ValueError):
                results.convert(raw)


if __name__ == "__main__":
    unittest.main()
