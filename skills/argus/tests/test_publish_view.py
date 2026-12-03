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

    def test_new_layout_run_publishes_from_out_and_per_case_evidence(self):
        run = self.run.parent / "5678abcd-run"
        write(run / "run-config.json", {"sources": {"viewRoot": str(self.view), "suite": "登录"}})
        write(run / "manifest.json", {"createdAt": "2026-12-02T08:00:00+00:00", "scope": {"workflow": {"device": "ios"}}})
        write(run / "cases" / "登录 用例(V1).xlsx", "cases")
        write(run / "cases" / "cases.json", {"cases": [{"id": f"TC-{n}"} for n in (1, 2, 3)]})
        write(run / "env" / "doctor.md", "doctor")
        write(run / "out" / "results.xlsx", "results")
        write(run / "out" / "report.md", "report")
        write(run / "out" / "20261202-登录-测试报告.xlsx", "summary")
        write(run / "results.json", {"results": [
            {"caseId": "TC-1", "status": "passed"},
            {"caseId": "TC-2", "status": "failed", "diagnosisRef": "evidence/TC-2/diagnosis-1.md"},
            {"caseId": "TC-3", "status": "passed"}]})
        write(run / "evidence" / "TC-1" / "1" / "shot.png", "ok")
        write(run / "evidence" / "TC-2" / "1" / "shot.png", "bad")
        write(run / "evidence" / "TC-2" / "diagnosis-1.md", "why")

        publish(run)
        ios = self.view / "登录" / "ios"
        self.assertEqual({p.name for p in ios.iterdir()}, {"report.md", "执行结果.xlsx", "测试报告.xlsx", "失败证据", ".run.json"})
        self.assertEqual((ios / "执行结果.xlsx").read_text(), "results")
        self.assertEqual((ios / "失败证据" / "TC-2" / "1" / "shot.png").read_text(), "bad")
        self.assertEqual((ios / "失败证据" / "TC-2" / "diagnosis-1.md").read_text(), "why")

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

    def test_reports_without_execution_results_stay_out_of_view(self):
        self.executed(self.run, "2026-12-01T08:54:01+00:00", "failed")
        (self.run / "results.json").unlink()
        publish(self.run)
        self.assertEqual({p.name for p in (self.view / "登录").iterdir()}, {"用例-评审版(V1).xlsx"})

    def test_legacy_run_without_view_root_follows_newest_project_snapshot(self):
        project_dir = self.run.parents[3]
        legacy = self.run.parent / "0000aaaa-run"
        self.executed(legacy, "2026-11-01T08:54:01+00:00", "failed")
        write(legacy / "argus-model.json", {"sources": {"projectDir": str(project_dir)}})
        publish(legacy)
        self.assertTrue((self.view / "登录" / "ios" / "执行结果.xlsx").is_file())
        self.assertFalse((project_dir / "view").exists())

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

    def test_single_case_regression_uses_suite_baseline_and_probe_platform_without_overwriting_review_table(self):
        self.executed(self.run, "2026-12-01T08:54:01+00:00", "failed")
        write(self.run / "cases" / "cases.json", {
            "feature": "登录", "version": "V1",
            "cases": [{"id": f"TC-{n}"} for n in (1, 2, 3)],
        })
        publish(self.run)

        reg = self.run.parent / "d9776541-a205-4c33-9d32-1a10757408d9"
        write(reg / "argus-model.json", {"sources": {"viewRoot": str(self.view), "suite": "登录"}})
        write(reg / "manifest.json", {"createdAt": "2026-12-02T09:30:01+00:00", "platforms": ["mobile"]})
        write(reg / "evidence" / "probe.json", {"targets": [
            {"deviceId": "AND-1", "platform": "android", "status": "READY"},
            {"deviceId": "IOS-1", "platform": "ios", "status": "BLOCKED"},
        ]})
        write(reg / "cases" / "cases.json", {
            "feature": "登录", "version": "字号回归", "cases": [{"id": "TC-001"}],
        })
        write(reg / "cases" / "登录 用例(字号回归).xlsx", "single regression table")
        write(reg / "report.md", "android regression report")
        write(reg / "results.json", {"results": [{"caseId": "TC-001", "status": "passed"}]})

        self.assertEqual(publish(reg), self.view / "登录")
        self.assertFalse((self.view / "登录" / "mobile").exists())
        android = self.view / "登录" / "android"
        self.assertFalse((android / ".run.json").exists())
        self.assertEqual([p.name for p in (android / "回归").iterdir()], ["20261202-1730-d9776541"])
        self.assertEqual((android / "回归" / "20261202-1730-d9776541" / "report.md").read_text(), "android regression report")
        # Suite master review table must stay untouched.
        self.assertEqual((self.view / "登录" / "用例-评审版(V1).xlsx").read_text(), "cases")
        self.assertFalse((self.view / "登录" / "用例-评审版.xlsx").exists())
        readme = (self.view / "README.md").read_text()
        self.assertIn("android：暂无全量执行", readme)
        self.assertIn("回归 1 次，最近 [20261202-1730-d9776541](<登录/android/回归/20261202-1730-d9776541>)", readme)

    def test_platform_infers_android_from_target_platform_or_appium_device_when_multiple_devices_ready(self):
        by_target = self.run.parent / "2222bbbb-run"
        self.executed(by_target, "2026-12-02T09:00:00+00:00", "passed")
        write(by_target / "manifest.json", {
            "createdAt": "2026-12-02T09:00:00+00:00", "platforms": ["mobile"],
            "target": {"platform": "android", "deviceId": "AND-1"},
        })
        publish(by_target)
        self.assertTrue((self.view / "登录" / "android" / "report.md").is_file())

        by_appium = self.run.parent / "3333cccc-run"
        self.executed(by_appium, "2026-12-03T09:00:00+00:00", "passed")
        write(by_appium / "manifest.json", {"createdAt": "2026-12-03T09:00:00+00:00", "platforms": ["mobile"]})
        write(by_appium / "evidence" / "probe.json", {"targets": [
            {"deviceId": "AND-1", "platform": "android", "status": "READY"},
            {"deviceId": "IOS-1", "platform": "ios", "status": "READY"},
        ]})
        write(by_appium / "evidence" / "appium-results.json", {"runs": [{"device": "AND-1", "tests": []}]})
        write(by_appium / "results.json", {"results": [{"caseId": "TC-1", "status": "passed"}]})
        publish(by_appium)
        self.assertEqual([p.name for p in (self.view / "登录" / "android" / "回归").iterdir()], ["20261203-1700-3333cccc"])

    def test_explicit_regression_mode_or_display_skip_goes_to_regression_even_as_first_run(self):
        first = self.run.parent / "4444dddd-run"
        write(first / "argus-model.json", {"sources": {"viewRoot": str(self.view), "suite": "新功能"}})
        write(first / "manifest.json", {
            "createdAt": "2026-12-02T10:00:00+00:00", "platforms": ["mobile"],
            "scope": {"workflow": {"device": "android", "mode": "regression"}},
        })
        write(first / "cases" / "cases.json", {"feature": "新功能", "cases": [{"id": "TC-001"}]})
        write(first / "cases" / "新功能 用例.xlsx", "single")
        write(first / "report.md", "mode regression")
        write(first / "results.json", {"results": [{"caseId": "TC-001", "status": "passed"}]})
        publish(first)
        suite = self.view / "新功能"
        self.assertFalse((suite / "用例-评审版.xlsx").exists())
        self.assertEqual([p.name for p in (suite / "android" / "回归").iterdir()], ["20261202-1800-4444dddd"])

        second = self.run.parent / "6666ffff-run"
        write(second / "argus-model.json", {"sources": {"viewRoot": str(self.view), "suite": "展示功能"}})
        write(second / "manifest.json", {
            "createdAt": "2026-12-02T11:00:00+00:00", "platforms": ["mobile"],
            "target": {"platform": "android"},
        })
        write(second / "cases" / "cases.json", {
            "feature": "展示功能",
            "codeSurvey": {"skipped": "展示回归，预期来自缺陷说明"},
            "cases": [{"id": "TC-001"}],
        })
        write(second / "cases" / "展示功能 用例.xlsx", "display single")
        write(second / "report.md", "display regression")
        write(second / "results.json", {"results": [{"caseId": "TC-001", "status": "passed"}]})
        publish(second)
        display_suite = self.view / "展示功能"
        self.assertFalse((display_suite / "用例-评审版.xlsx").exists())
        self.assertEqual([p.name for p in (display_suite / "android" / "回归").iterdir()], ["20261202-1900-6666ffff"])

    def test_regression_design_gate_publish_does_not_overwrite_existing_suite_review_table(self):
        self.executed(self.run, "2026-12-01T08:54:01+00:00", "failed")
        publish(self.run)

        reg = self.run.parent / "7777aaaa-run"
        write(reg / "argus-model.json", {"sources": {"viewRoot": str(self.view), "suite": "登录"}})
        write(reg / "manifest.json", {
            "createdAt": "2026-12-02T09:30:01+00:00", "platforms": ["mobile"],
            "scope": {"workflow": {"device": "android", "mode": "regression"}},
        })
        write(reg / "cases" / "cases.json", {"feature": "登录", "cases": [{"id": "TC-001"}]})
        write(reg / "cases" / "登录 用例.xlsx", "regression only")

        self.assertIsNone(publish(reg))
        self.assertEqual((self.view / "登录" / "用例-评审版(V1).xlsx").read_text(), "cases")
        self.assertFalse((self.view / "登录" / "用例-评审版.xlsx").exists())

    def test_reused_parent_subset_not_run_and_newer_full_version_are_distinguished(self):
        self.executed(self.run, "2026-12-01T08:54:01+00:00", "failed")
        write(self.run / "cases" / "cases.json", {
            "feature": "登录", "version": "V1", "cases": [{"id": f"TC-{n}"} for n in (1, 2, 3)],
        })
        publish(self.run)

        # Subset run referencing reusedFrom with trimmed cases.json goes to 回归/
        trimmed = self.run.parent / "8888bbbb-run"
        self.executed(trimmed, "2026-12-02T08:00:00+00:00", "passed")
        write(trimmed / "manifest.json", {
            "createdAt": "2026-12-02T08:00:00+00:00",
            "source": {"reusedFrom": self.run.name},
            "scope": {"workflow": {"device": "ios"}},
        })
        write(trimmed / "cases" / "cases.json", {"feature": "登录", "version": "V1", "cases": [{"id": "TC-2"}]})
        write(trimmed / "results.json", {"results": [{"caseId": "TC-2", "status": "passed"}]})
        publish(trimmed)
        ios = self.view / "登录" / "ios"
        self.assertEqual((ios / "report.md").read_text(), "report failed")
        self.assertEqual([p.name for p in (ios / "回归").iterdir()], ["20261202-1600-8888bbbb"])

        # Results marking unexecuted cases as not_run also count as partial
        not_run = self.run.parent / "8889cccc-run"
        self.executed(not_run, "2026-12-02T09:00:00+00:00", "passed")
        write(not_run / "results.json", {"results": [
            {"caseId": "TC-1", "status": "passed"},
            {"caseId": "TC-2", "status": "not_run"},
            {"caseId": "TC-3", "status": "not_run"},
        ]})
        publish(not_run)
        self.assertEqual(sorted(p.name for p in (ios / "回归").iterdir()),
                         ["20261202-1600-8888bbbb", "20261202-1700-8889cccc"])

        # Genuine newer PRD version V2 with fewer cases is still a full run and archives V1
        v2 = self.run.parent / "9999dddd-run"
        self.executed(v2, "2026-12-03T08:00:00+00:00", "passed")
        write(v2 / "cases" / "cases.json", {
            "feature": "登录", "version": "V2", "cases": [{"id": "TC-1"}, {"id": "TC-2"}],
        })
        write(v2 / "cases" / "登录 用例(V2).xlsx", "cases v2")
        (v2 / "cases" / "登录 用例(V1).xlsx").unlink()
        write(v2 / "results.json", {"results": [
            {"caseId": "TC-1", "status": "passed"},
            {"caseId": "TC-2", "status": "passed"},
        ]})
        publish(v2)
        self.assertEqual((ios / "report.md").read_text(), "report passed")
        self.assertEqual([p.name for p in (ios / "历史").iterdir()], ["20261201-1654-1234abcd"])
        self.assertEqual((self.view / "登录" / "用例-评审版(V2).xlsx").read_text(), "cases v2")


if __name__ == "__main__":
    unittest.main()
