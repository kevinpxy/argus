import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from publish_view import publish


def write(path, content=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")


class PublishViewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.view = root / "app" / ".argus"
        self.run = root / "state" / "suites" / "登录" / "runs" / "1234abcd-run"
        write(self.run / "argus-model.json", {"sources": {"viewRoot": str(self.view), "suite": "登录"}})
        write(self.run / "manifest.json", {"createdAt": "2026-12-01T08:54:01+00:00",
                                           "scope": {"workflow": {"device": "ios"}}, "platforms": ["mobile"]})
        write(self.run / "cases" / "cases.json", {"feature": "登录", "cases": [{"id": f"TC-{n}"} for n in (1, 2, 3)]})
        write(self.run / "cases" / "登录 用例(V1).xlsx", "cases")

    def tearDown(self):
        self.tmp.cleanup()

    def test_cases_only_run_publishes_case_table_and_ignores_itself_in_git(self):
        self.assertEqual(publish(self.run), self.view / "登录")
        self.assertEqual((self.view / "登录" / "用例-评审版(V1).xlsx").read_text(), "cases")
        self.assertEqual({p.name for p in (self.view / "登录").iterdir()}, {"用例-评审版(V1).xlsx"})
        self.assertEqual((self.view / ".gitignore").read_text(), "*\n")
        self.assertIn("(<登录/用例-评审版(V1).xlsx>)", (self.view / "README.md").read_text())

    def executed(self, run, created, verdict):
        write(run / "argus-model.json", {"sources": {"viewRoot": str(self.view), "suite": "登录"}})
        write(run / "manifest.json", {"createdAt": created, "scope": {"workflow": {"device": "ios"}}})
        write(run / "cases" / "登录 用例(V1).xlsx", "cases")
        write(run / "cases" / "cases.json", {"cases": [{"id": f"TC-{n}"} for n in (1, 2, 3)]})
        write(run / "cases" / "results.xlsx", f"internal {verdict}")
        write(run / "20261201-登录-执行结果.xlsx", f"named {verdict}")
        write(run / "report.md", f"report {verdict}")
        write(run / "doctor.md", "doctor")
        write(run / "delivery" / "20261201-登录-测试报告.xlsx", "summary")
        write(run / "results.json", {"results": [
            {"caseId": "TC-1", "status": "passed"},
            {"caseId": "TC-2", "status": verdict, "diagnosisRef": "evidence/diagnosis/TC-2-1.md"},
            {"caseId": "TC-3", "status": "skipped"}]})
        write(run / "evidence" / "cases" / "TC-1" / "1" / "shot.png", "ok")
        write(run / "evidence" / "cases" / "TC-2" / "1" / "shot.png", "bad")
        write(run / "evidence" / "diagnosis" / "TC-2-1.md", "why")

    def test_platform_keeps_one_result_table_and_only_unpassed_evidence(self):
        self.executed(self.run, "2026-12-01T08:54:01+00:00", "failed")
        stale = self.view / "登录" / "ios" / "失败证据" / "TC-9"
        stale.mkdir(parents=True)

        publish(self.run)
        publish(self.run)
        ios = self.view / "登录" / "ios"
        self.assertEqual({p.name for p in ios.iterdir()}, {"report.md", "执行结果.xlsx", "测试报告.xlsx", "失败证据", ".run.json"})
        self.assertEqual((ios / "执行结果.xlsx").read_text(), "named failed")
        self.assertEqual([p.name for p in (ios / "失败证据").iterdir()], ["TC-2"])
        self.assertEqual((ios / "失败证据" / "TC-2" / "TC-2-1.md").read_text(), "why")
        readme = (self.view / "README.md").read_text()
        self.assertIn("最近全量执行 2026-12-01 16:54（1234abcd），已执行 2/3，通过 1，未通过 1", readme)
        self.assertIn("失败证据 1 条", readme)
        self.assertNotIn("历史", readme)

    def test_internal_results_table_is_used_only_without_named_copy(self):
        self.executed(self.run, "2026-12-01T08:54:01+00:00", "failed")
        (self.run / "20261201-登录-执行结果.xlsx").unlink()
        publish(self.run)
        self.assertEqual((self.view / "登录" / "ios" / "执行结果.xlsx").read_text(), "internal failed")

    def test_newer_run_moves_previous_results_to_beijing_time_history(self):
        newer = self.run.parent / "9999ffff-run"
        self.executed(self.run, "2026-12-01T08:54:01+00:00", "failed")
        self.executed(newer, "2026-12-02T01:27:15+00:00", "error")
        publish(self.run)
        publish(newer)
        publish(self.run)
        ios = self.view / "登录" / "ios"
        self.assertEqual((ios / "report.md").read_text(), "report error")
        self.assertEqual([p.name for p in (ios / "历史").iterdir()], ["20261201-1654-1234abcd"])
        old = ios / "历史" / "20261201-1654-1234abcd"
        self.assertEqual((old / "report.md").read_text(), "report failed")
        self.assertTrue((old / "失败证据" / "TC-2").is_dir())
        self.assertIn("最近全量执行 2026-12-02 09:27（9999ffff）", (self.view / "README.md").read_text())
        self.assertIn("历史 1 次", (self.view / "README.md").read_text())

    def test_run_without_view_settings_is_left_alone(self):
        write(self.run / "argus-model.json", {"sources": {}})
        self.assertIsNone(publish(self.run))
        self.assertFalse(self.view.exists())

    def test_partial_run_goes_to_regression_and_keeps_full_results_in_place(self):
        regression = self.run.parent / "5555eeee-run"
        self.executed(self.run, "2026-12-01T08:54:01+00:00", "failed")
        self.executed(regression, "2026-12-03T02:05:00+00:00", "passed")
        write(regression / "results.json", {"results": [{"caseId": "TC-2", "status": "passed"}]})
        publish(self.run)
        publish(regression)
        publish(regression)
        ios = self.view / "登录" / "ios"
        self.assertEqual((ios / "report.md").read_text(), "report failed")
        self.assertFalse((ios / "历史").exists())
        self.assertEqual([p.name for p in (ios / "回归").iterdir()], ["20261203-1005-5555eeee"])
        self.assertEqual((ios / "回归" / "20261203-1005-5555eeee" / "report.md").read_text(), "report passed")
        readme = (self.view / "README.md").read_text()
        self.assertIn("最近全量执行 2026-12-01 16:54（1234abcd）", readme)
        self.assertIn("回归 1 次，最近 [20261203-1005-5555eeee](<登录/ios/回归/20261203-1005-5555eeee>)", readme)


if __name__ == "__main__":
    unittest.main()
