import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_layout


class RunLayoutTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run = Path(self.tmp.name)

    def test_run_with_old_snapshot_keeps_flat_layout(self):
        (self.run / "argus-model.json").write_text("{}")
        self.assertEqual(run_layout.version(self.run), 1)
        self.assertEqual(run_layout.rel(self.run, "caseEvidence", case="TC-1"), "evidence/cases/TC-1")
        self.assertEqual(run_layout.path(self.run, "report"), self.run / "report.md")

    def test_run_with_new_snapshot_groups_files_by_purpose(self):
        (self.run / "run-config.json").write_text("{}")
        self.assertEqual(run_layout.version(self.run), 2)
        self.assertEqual(run_layout.path(self.run, "config"), self.run / "run-config.json")
        self.assertEqual(run_layout.rel(self.run, "precondition", case="TC-1"), "evidence/TC-1/precondition.json")
        self.assertEqual(run_layout.rel(self.run, "diagnosis", case="TC-1", n=2), "evidence/TC-1/diagnosis-2.md")
        self.assertEqual(run_layout.rel(self.run, "resultTable", ext=".xlsx"), "out/results.xlsx")
        self.assertEqual(run_layout.rel(self.run, "caseReviewReceipt"), "gates/case-review-receipt.json")
        self.assertEqual(run_layout.rel(self.run, "appiumResults"), "raw/appium-results.json")
        self.assertEqual(run_layout.rel(self.run, "probe"), "env/probe.json")

    def test_every_key_has_both_versions_and_new_paths_stay_in_purpose_folders(self):
        folders = {"gates", "env", "raw", "evidence", "out"}
        for key, versions in run_layout.FILES.items():
            self.assertEqual(len(versions), run_layout.LATEST, key)
            if key != "config":
                self.assertIn(versions[-1].split("/")[0], folders, key)


if __name__ == "__main__":
    unittest.main()
