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
