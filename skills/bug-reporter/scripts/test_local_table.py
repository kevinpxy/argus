import csv
import json
import tempfile
import unittest
from pathlib import Path

from local_table import publish, validate_receipt, main
from unittest.mock import patch
import contextlib
import io


class DeliveryNamesTest(unittest.TestCase):
    def test_selected_formats_and_receipt_tampering(self):
        for local_format in ("csv", "xlsx"):
            with self.subTest(local_format=local_format), tempfile.TemporaryDirectory() as tmp:
                state = Path(tmp)
                project = state / "projects" / "app"
                config = project / "runs" / "run" / "argus-model.json"
                config.parent.mkdir(parents=True)
                config.write_text(json.dumps({"schemaVersion": 1, "runId": "run",
                    "sources": {"stateRoot": str(state), "projectId": "app", "projectDir": str(project)},
                    "config": {"delivery": {"mode": "local"}, "bugPublisher": {"localFormat": local_format}}}))
                data = {"schemaVersion": 1, "runId": "run", "bugs": [], "summary": {
                    "status": "passed", "scope": "full", "coverage": {}, "p0": {}, "counts": {},
                    "cleanup": {}, "limitations": [], "featureOverview": "test", "caseCount": 0,
                    "executedCount": 0, "passedCount": 0, "incompleteCases": [], "executor": "",
                    "executedAt": "2026-11-05T12:00:00+08:00"}}
                data["bugs"] = [{"schemaVersion": 1, "bugId": "BUG-1", "fingerprint": "a" * 64,
                    "runId": "run", "caseIds": ["TC-1"], "title": "=danger", "severity": "high",
                    "status": "open", "reproduction": ["打开页面"], "expected": "正常", "actual": "失败",
                    "evidence": ["screen.png"], "analysis": "待查", "priority": "P1"}]
                selected = json.loads(config.read_text())
                selected["config"].pop("bugPublisher")
                config.write_text(json.dumps(selected))
                with self.assertRaisesRegex(ValueError, "unsupported local format"):
                    publish(config, data, delivery_date="20261105", feature_name="测试")
                selected["config"]["bugPublisher"] = {"localFormat": local_format}
                config.write_text(json.dumps(selected))
                receipt = publish(config, data, delivery_date="20261105", feature_name="测试")
                self.assertEqual(receipt["status"], "LOCAL_COMPLETED")
                self.assertEqual(receipt["bugFingerprints"], [data["bugs"][0]["fingerprint"]])
                validate_receipt(receipt, config)
                files = list((config.parent / "delivery").iterdir())
                self.assertEqual(len(files), 1 if local_format == "xlsx" else 2)
                self.assertTrue(all(path.suffix == "." + local_format for path in files))
                (config.parent / "local-publish.json").unlink()
                publish(config, data, delivery_date="20261105", feature_name="测试")
                data["bugs"][0]["title"] = "updated title"
                receipt = publish(config, data, delivery_date="20261105", feature_name="测试")
                selected["config"]["delivery"]["mode"] = "online"
                selected["config"]["bugPublisher"]["tableAction"] = "import"
                config.write_text(json.dumps(selected))
                receipt = publish(config, data, delivery_date="20261105", feature_name="测试")
                self.assertEqual(receipt["onlineStatus"], "NOT_CONFIRMED")
                path = Path(receipt["bugDelivery"])
                if local_format == "xlsx":
                    original = path.read_bytes()
                    data["bugs"][0]["title"] = "x" * 32768
                    with self.assertRaisesRegex(ValueError, "content differs"):
                        publish(config, data, delivery_date="20261105", feature_name="测试")
                    self.assertEqual(path.read_bytes(), original)
                    data["bugs"][0]["title"] = "updated title"
                if local_format == "xlsx":
                    from openpyxl import load_workbook
                    workbook = load_workbook(path)
                    workbook["Bug列表"]["C2"] = "human edit"
                    workbook.save(path)
                    workbook.close()
                else:
                    path.write_bytes(path.read_bytes() + b"edited")
                with self.assertRaisesRegex(ValueError, "hash"):
                    validate_receipt(receipt, config)
                if local_format == "xlsx":
                    with self.assertRaisesRegex(ValueError, "content differs"):
                        publish(config, data, delivery_date="20261105", feature_name="测试")
                delivery = config.parent / "delivery"
                delivery.rename(config.parent / "preserved-delivery")
                outside = state / "outside"
                outside.mkdir()
                delivery.symlink_to(outside, target_is_directory=True)
                with self.assertRaisesRegex(ValueError, "delivery directory"):
                    publish(config, data, delivery_date="20261105", feature_name="测试")
                self.assertEqual(list(outside.iterdir()), [])
                delivery.unlink()
                (config.parent / "preserved-delivery").rename(delivery)
                if local_format == "xlsx":
                    path.write_bytes(b"corrupt xlsx")
                    input_path = config.parent / "input.json"
                    input_path.write_text(json.dumps(data))
                    with patch("sys.argv", ["local_table", "--run-config", str(config), "--input", str(input_path),
                                             "--delivery-date", "20261105", "--feature-name", "测试"]), contextlib.redirect_stdout(io.StringIO()) as output:
                        self.assertEqual(main(), 2)
                    self.assertEqual(json.loads(output.getvalue())["status"], "BLOCKED")

    def test_executed_count_excludes_only_unexecuted_statuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            project = state / "projects" / "app"
            config = project / "runs" / "run" / "argus-model.json"
            config.parent.mkdir(parents=True)
            config.write_text(json.dumps({"schemaVersion": 1, "runId": "run",
                "sources": {"stateRoot": str(state), "projectId": "app", "projectDir": str(project)},
                "config": {"delivery": {"mode": "local"}, "bugPublisher": {"localFormat": "csv"}}}))
            incomplete = [{"caseId": "TC-2", "status": "flaky"}, {"caseId": "TC-3", "status": "failed"},
                          {"caseId": "TC-4", "status": "blocked"}, {"caseId": "TC-5", "status": "error"}]
            data = {"schemaVersion": 1, "runId": "run", "bugs": [], "summary": {
                "status": "failed", "scope": "partial", "coverage": {}, "p0": {}, "counts": {},
                "cleanup": {}, "limitations": [], "featureOverview": "test", "caseCount": 5,
                "executedCount": 5, "passedCount": 1, "incompleteCases": incomplete, "executor": "agent",
                "executedAt": "2026-11-05T12:00:00+08:00"}}
            with self.assertRaisesRegex(ValueError, "invalid run case counts"):
                publish(config, data, delivery_date="20261105", feature_name="测试")
            data["summary"]["executedCount"] = 3
            self.assertEqual(publish(config, data, delivery_date="20261105", feature_name="测试")["status"],
                             "LOCAL_COMPLETED")

    def test_named_project_requires_matching_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            project = state / "projects" / "named-project"
            config = project / "runs" / "run" / "argus-model.json"
            config.parent.mkdir(parents=True)
            marker = project / ".project-id"
            marker.write_text("project-id\n")
            config.write_text(json.dumps({"schemaVersion": 1, "runId": "run",
                "sources": {"stateRoot": str(state), "projectId": "project-id", "projectDir": str(project)},
                "config": {"delivery": {"mode": "local"}, "bugPublisher": {"localFormat": "csv"}}}))
            data = {"schemaVersion": 1, "runId": "run", "bugs": [], "summary": {
                "status": "passed", "scope": "full", "coverage": {}, "p0": {}, "counts": {},
                "cleanup": {}, "limitations": [], "featureOverview": "test", "caseCount": 0,
                "executedCount": 0, "passedCount": 0, "incompleteCases": [], "executor": "",
                "executedAt": "2026-11-05T12:00:00+08:00"}}
            result = publish(config, data, delivery_date="20261105", feature_name="test")
            self.assertTrue(Path(result["summaryDelivery"]).is_file())
            marker.write_text("wrong-id\n")
            with self.assertRaisesRegex(ValueError, "invalid project scope"):
                publish(config, data, delivery_date="20261105", feature_name="test")

    def test_delivery_files_are_named_and_scoped_to_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            project = state / "projects" / "app-01"
            def run(run_id, date, feature):
                config = project / "runs" / run_id / "argus-model.json"
                config.parent.mkdir(parents=True)
                config.write_text(json.dumps({"schemaVersion": 1, "runId": run_id,
                    "sources": {"stateRoot": str(state), "projectId": "app-01", "projectDir": str(project)},
                    "config": {"delivery": {"mode": "local"}, "bugPublisher": {"localFormat": "csv"}}}))
                data = {"schemaVersion": 1, "runId": run_id, "bugs": [], "summary": {
                    "status": "passed", "scope": "full", "coverage": {}, "p0": {}, "counts": {},
                    "cleanup": {}, "limitations": [], "featureOverview": feature, "caseCount": 0,
                    "executedCount": 0, "passedCount": 0, "incompleteCases": [], "executor": "",
                    "executedAt": "2026-11-05T12:00:00+08:00"}}
                return publish(config, data, delivery_date=date, feature_name=feature)
            run("run1", "20261104", "旧功能")
            result = run("run2", "20261105", "审批意见")
            self.assertEqual(Path(result["bugDelivery"]).name, "20261105-审批意见-Bug列表.csv")
            summary = Path(result["summaryDelivery"])
            self.assertEqual(summary.name, "20261105-审批意见-测试汇总表.csv")
            with summary.open(encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["测试功能概述"], "审批意见")
            self.assertTrue((project / "tables" / "runs.csv").is_file())


if __name__ == "__main__":
    unittest.main()
