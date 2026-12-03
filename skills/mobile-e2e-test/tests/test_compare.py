import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import compare  # noqa: E402


class ReconcileTest(unittest.TestCase):
    def test_identical_lists_match(self):
        report = compare.reconcile(["a", "b", "c"], ["a", "b", "c"])
        self.assertEqual(report["status"], "MATCH")
        self.assertEqual((report["uiCount"], report["apiCount"]), (3, 3))

    def test_count_missing_and_extra_are_named(self):
        report = compare.reconcile(["a", "c", "x"], ["a", "b", "c", "d"])
        self.assertEqual(report["status"], "MISMATCH")
        self.assertEqual((report["uiCount"], report["apiCount"]), (3, 4))
        self.assertEqual(report["missingInUi"], ["b", "d"])
        self.assertEqual(report["extraInUi"], ["x"])
        self.assertEqual(report["orderMismatch"], None)

    def test_order_error_compares_common_ids_only(self):
        report = compare.reconcile(["a", "c", "b"], ["a", "b", "c", "d"])
        self.assertEqual(report["orderMismatch"], {"position": 1, "ui": "c", "api": "b"})
        self.assertEqual(compare.reconcile(["b", "a"], ["a", "b"], check_order=False)["status"], "MATCH")

    def test_duplicates_on_either_side_are_mismatch(self):
        report = compare.reconcile(["a", "a", "b"], ["a", "b", "b"])
        self.assertEqual(report["duplicates"], {"ui": ["a"], "api": ["b"]})
        self.assertEqual(report["status"], "MISMATCH")

    def test_mapping_extracts_ids_from_nested_payloads(self):
        api = {"data": {"page": {"rows": [{"code": 1}, {"code": 2}]}}}
        self.assertEqual(compare.extract(api, {"items": "data.page.rows", "key": "code"}), ["1", "2"])
        self.assertEqual(compare.extract([{"id": "a"}], {"key": "id"}), ["a"])
        with self.assertRaisesRegex(ValueError, "data.missing"):
            compare.extract(api, {"items": "data.missing", "key": "code"})

    def test_cli_writes_report_and_exits_by_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ui.json").write_text(json.dumps({"items": [{"id": "a"}, {"id": "b"}]}))
            (root / "api.json").write_text(json.dumps({"data": {"rows": [{"no": "a"}, {"no": "c"}]}}))
            (root / "mapping.json").write_text(json.dumps({"ui": {"items": "items", "key": "id"},
                                                            "api": {"items": "data.rows", "key": "no"}}))
            out = root / "evidence/reconcile/C-1.json"
            done = subprocess.run([sys.executable, "-B", str(SCRIPTS / "compare.py"), str(root / "ui.json"),
                                   str(root / "api.json"), "--mapping", str(root / "mapping.json"), "--out", str(out)],
                                  capture_output=True, text=True)
            self.assertEqual(done.returncode, 1, done.stderr)
            self.assertEqual(json.loads(out.read_text())["missingInUi"], ["c"])


if __name__ == "__main__":
    unittest.main()
