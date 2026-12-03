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
                (config.parent / "results.json").write_text('{"results": [{"caseId": "TC-1", "status": "passed"}]}')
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
                path = config.parent / receipt["bugDelivery"]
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
            (config.parent / "results.json").write_text('{"results": [{"caseId": "TC-1", "status": "passed"}]}')
            config.write_text(json.dumps({"schemaVersion": 1, "runId": "run",
                "sources": {"stateRoot": str(state), "projectId": "app", "projectDir": str(project)},
                "config": {"delivery": {"mode": "local"}, "bugPublisher": {"localFormat": "csv"}}}))
            incomplete = [{"caseId": "TC-2", "status": "flaky", "reason": "同脚本重跑结果不一致"},
                          {"caseId": "TC-3", "status": "failed", "attribution": "unknown", "reason": "接口 200 但画面仍为失败页"},
                          {"caseId": "TC-4", "status": "blocked", "reason": "测试库缺少已归档品牌数据且无后台造数入口"},
                          {"caseId": "TC-5", "status": "error", "reason": "执行至提交页时真机连接断开，未能完成结果断言"}]
            data = {"schemaVersion": 1, "runId": "run", "bugs": [], "summary": {
                "status": "failed", "scope": "partial", "coverage": {}, "p0": {}, "counts": {},
                "cleanup": {}, "limitations": [], "featureOverview": "test", "caseCount": 5,
                "executedCount": 5, "passedCount": 1, "incompleteCases": incomplete, "executor": "agent",
                "executedAt": "2026-11-05T12:00:00+08:00"}}
            with self.assertRaisesRegex(ValueError, "invalid run case counts"):
                publish(config, data, delivery_date="20261105", feature_name="测试")
            data["summary"]["executedCount"] = 3
            receipt = publish(config, data, delivery_date="20261105", feature_name="测试")
            self.assertEqual(receipt["status"], "LOCAL_COMPLETED")
            with (config.parent / receipt["summaryDelivery"]).open(encoding="utf-8-sig", newline="") as stream:
                cell = next(csv.DictReader(stream))["未执行或失败的用例"]
            self.assertEqual(cell, "TC-2（不稳定：同脚本重跑结果不一致）\nTC-3（失败·待复现：接口 200 但画面仍为失败页）\n"
                                   "TC-4（阻塞：测试库缺少已归档品牌数据且无后台造数入口）\n"
                                   "TC-5（执行出错：执行至提交页时真机连接断开，未能完成结果断言）")

    def test_run_without_execution_results_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, config = self.make_run(Path(tmp), "csv")
            (config.parent / "results.json").unlink()
            data = {"schemaVersion": 1, "runId": "run", "bugs": [], "summary": {}}
            with self.assertRaisesRegex(ValueError, "results.json"):
                publish(config, data, delivery_date="20261105", feature_name="测试")
            self.assertFalse((config.parent / "delivery").exists())

    def test_receipt_survives_moving_the_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, config = self.make_run(Path(tmp), "csv")
            receipt = publish(config, self.bug_data([]), delivery_date="20261105", feature_name="测试")
            self.assertEqual(receipt["bugDelivery"], "delivery/20261105-测试-Bug列表.csv")
            moved = Path(tmp) / "suites" / "s" / "runs" / "run"
            moved.parent.mkdir(parents=True)
            config.parent.rename(moved)
            stale = {**receipt, "bugDelivery": str(config.parent / receipt["bugDelivery"]),
                     "summaryDelivery": str(config.parent / receipt["summaryDelivery"])}
            for item in (receipt, stale):
                self.assertEqual(validate_receipt(item, moved / config.name, "csv"), item)

    def test_new_layout_run_delivers_into_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, config = self.make_run(Path(tmp), "csv", snapshot="run-config.json")
            receipt = publish(config, self.bug_data([]), delivery_date="20261105", feature_name="测试")
            self.assertEqual(receipt["bugDelivery"], "out/20261105-测试-Bug列表.csv")
            self.assertTrue((config.parent / "out" / "local-publish.json").is_file())
            self.assertFalse((config.parent / "delivery").exists())
            self.assertEqual(validate_receipt(receipt, config, "csv"), receipt)

    def test_failed_cases_require_attribution(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, config = self.make_run(Path(tmp), "csv")
            data = self.bug_data([])
            item = data["summary"]["incompleteCases"][0]
            for bad in ({}, {"attribution": "test", "reason": "脚本定位器点错按钮导致断言失败"}, {"attribution": "unknown"},
                        {"attribution": "product", "bugId": "BUG-9"}):
                item.clear()
                item.update({"caseId": "TC-1", "status": "failed", **bad})
                with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "attribution"):
                    publish(config, data, delivery_date="20261105", feature_name="测试")
            item.clear()
            item.update({"caseId": "TC-1", "status": "blocked"})
            data["summary"]["executedCount"] = 0
            with self.assertRaisesRegex(ValueError, "reason"):
                publish(config, data, delivery_date="20261105", feature_name="测试")
            data["summary"]["executedCount"] = 1
            item.update({"status": "failed", "attribution": "product", "bugId": "BUG-1"})
            receipt = publish(config, data, delivery_date="20261105", feature_name="测试")
            with (config.parent / receipt["summaryDelivery"]).open(encoding="utf-8-sig", newline="") as stream:
                self.assertEqual(next(csv.DictReader(stream))["未执行或失败的用例"], "TC-1（失败·产品缺陷：输入未截断）")

    def test_incomplete_reasons_reject_raw_tokens_and_vague_stubs(self):
        from openpyxl import load_workbook
        with tempfile.TemporaryDirectory() as tmp:
            _, config = self.make_run(Path(tmp), "xlsx")
            for bad_reason in (
                "missing capability: hot-brands-lt-10",
                "missing capability: network-fault",
                "missing capability: spec-note-only",
                "缺少 hot-brands-lt-10 能力，无法执行",
                "缺少品牌数据",
                "设备断连",
            ):
                data = {"schemaVersion": 1, "runId": "run", "bugs": [], "summary": {
                    "status": "failed", "scope": "partial", "coverage": {}, "p0": {}, "counts": {},
                    "cleanup": {}, "limitations": [], "featureOverview": "test", "caseCount": 1,
                    "executedCount": 0, "passedCount": 0,
                    "incompleteCases": [{"caseId": "TC-17", "status": "blocked", "reason": bad_reason}],
                    "executor": "agent", "executedAt": "2026-12-01T12:00:00+08:00"}}
                with self.subTest(bad_reason=bad_reason), self.assertRaisesRegex(ValueError, "reason"):
                    publish(config, data, delivery_date="20261201", feature_name="汇总校验")

            data = self.bug_data([])
            data["summary"]["caseCount"] = 3
            data["summary"]["executedCount"] = 1
            data["summary"]["incompleteCases"] = [
                {"caseId": "TC-1", "status": "failed", "attribution": "product", "bugId": "BUG-1"},
                {"caseId": "TC-17", "status": "blocked",
                 "reason": "测试环境热门品牌不少于 10 个且无造数入口，无法验证不足 10 条时的展示"},
                {"caseId": "TC-69", "status": "skipped", "reason": "仅限 iOS，本次授权范围仅 Android"},
            ]
            receipt = publish(config, data, delivery_date="20261201", feature_name="汇总校验")
            workbook = load_workbook(config.parent / receipt["summaryDelivery"])
            sheet = workbook["测试汇总表"]
            self.assertEqual(
                sheet["F2"].value,
                "TC-1（失败·产品缺陷：输入未截断）\n"
                "TC-17（阻塞：测试环境热门品牌不少于 10 个且无造数入口，无法验证不足 10 条时的展示）\n"
                "TC-69（跳过：仅限 iOS，本次授权范围仅 Android）",
            )
            self.assertGreaterEqual(sheet.column_dimensions["F"].width, 50)
            workbook.close()

    def test_named_project_requires_matching_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            project = state / "projects" / "named-project"
            config = project / "runs" / "run" / "argus-model.json"
            config.parent.mkdir(parents=True)
            (config.parent / "results.json").write_text('{"results": [{"caseId": "TC-1", "status": "passed"}]}')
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
            self.assertTrue((config.parent / result["summaryDelivery"]).is_file())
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
                (config.parent / "results.json").write_text('{"results": [{"caseId": "TC-1", "status": "passed"}]}')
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
            run_dir = project / "runs" / "run2"
            self.assertEqual(Path(result["bugDelivery"]).name, "20261105-审批意见-Bug列表.csv")
            summary = run_dir / result["summaryDelivery"]
            self.assertEqual(summary.name, "20261105-审批意见-测试汇总表.csv")
            with summary.open(encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["测试功能概述"], "审批意见")
            self.assertTrue((project / "tables" / "runs.csv").is_file())

    def make_run(self, state, local_format, snapshot="argus-model.json"):
        project = state / "projects" / "app"
        config = project / "runs" / "run" / snapshot
        config.parent.mkdir(parents=True)
        (config.parent / "results.json").write_text('{"results": [{"caseId": "TC-1", "status": "passed"}]}')
        config.write_text(json.dumps({"schemaVersion": 1, "runId": "run",
            "sources": {"stateRoot": str(state), "projectId": "app", "projectDir": str(project)},
            "config": {"delivery": {"mode": "local"}, "bugPublisher": {"localFormat": local_format}}}))
        return project, config

    def bug_data(self, evidence):
        return {"schemaVersion": 1, "runId": "run", "summary": {
            "status": "failed", "scope": "full", "coverage": {}, "p0": {}, "counts": {},
            "cleanup": {}, "limitations": [], "featureOverview": "test", "caseCount": 1,
            "executedCount": 1, "passedCount": 0, "incompleteCases": [{"caseId": "TC-1", "status": "failed", "attribution": "product", "bugId": "BUG-1"}],
            "executor": "agent", "executedAt": "2026-11-05T12:00:00+08:00"},
            "bugs": [{"schemaVersion": 1, "bugId": "BUG-1", "fingerprint": "b" * 64, "runId": "run",
                      "caseIds": ["TC-1"], "title": "输入未截断", "severity": "high", "status": "open",
                      "reproduction": ["打开页面"], "expected": "截断", "actual": "未截断",
                      "evidence": evidence, "analysis": "待查", "priority": "P1"}]}

    def test_xlsx_embeds_screenshots_and_puts_priority_first(self):
        from zipfile import ZipFile
        from openpyxl import load_workbook
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            _, config = self.make_run(state, "xlsx")
            png = state / "shot.png"
            self.make_png(png)
            receipt = publish(config, self.bug_data([str(png), "missing.png", "page.xml"]),
                              delivery_date="20261105", feature_name="测试")
            path = config.parent / receipt["bugDelivery"]
            workbook = load_workbook(path)
            sheet = workbook["Bug列表"]
            self.assertEqual([c.value for c in sheet[1]], ["优先级", "模块", "标题描述", "操作步骤", "证据（截图）", "期望"])
            self.assertEqual(sheet["A2"].value, "P1")
            expected_missing = (config.parent / "missing.png").resolve().as_uri()
            self.assertEqual(sheet["E2"].value, expected_missing, "无法嵌入的截图以可打开的 file:// 绝对路径展示")
            self.assertEqual(sheet["E2"].hyperlink.target, expected_missing)
            workbook.close()
            with ZipFile(path) as archive:
                self.assertEqual(sum(n.startswith("xl/media/") for n in archive.namelist()), 1)
            self.assertEqual(publish(config, self.bug_data([str(png), "missing.png"]),
                                     delivery_date="20261105", feature_name="测试")["status"], "LOCAL_COMPLETED")

    def make_png(self, path):
        import struct, zlib
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = b"\x00\xff\x00\x00" * 1
        chunk = lambda kind, body: struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
        path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 2, 8, 2, 0, 0, 0))
                         + chunk(b"IDAT", zlib.compress(raw * 2)) + chunk(b"IEND", b""))

    def test_reproduction_string_and_relative_evidence_in_xlsx_and_csv(self):
        from zipfile import ZipFile
        from openpyxl import load_workbook
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            _, config = self.make_run(state, "xlsx")
            rel_png = "evidence/cases/TC-032/2026-12-01T095447.872802+0000/screenshot.png"
            self.make_png(config.parent / rel_png)
            rel_webp = "evidence/cases/TC-032/shot.webp"
            (config.parent / rel_webp).write_bytes(b"RIFF\x00\x00\x00\x00WEBP")
            data = self.bug_data([rel_png])
            data["bugs"][0]["reproduction"] = "清除全部已选区域"
            receipt = publish(config, data, delivery_date="20261201", feature_name="拓展区域")
            xlsx_path = config.parent / receipt["bugDelivery"]
            workbook = load_workbook(xlsx_path)
            sheet = workbook["Bug列表"]
            self.assertEqual(sheet["D2"].value, "清除全部已选区域")
            self.assertIsNone(sheet["E2"].value)
            workbook.close()
            with ZipFile(xlsx_path) as archive:
                self.assertEqual(sum(n.startswith("xl/media/") for n in archive.namelist()), 1)

            # Unembeddable relative screenshot (.webp) and single-string evidence resolve to file:// URI.
            data["bugs"][0]["reproduction"] = "1. 打开查询页\r\n2. 点击清空"
            data["bugs"][0]["evidence"] = rel_webp
            receipt = publish(config, data, delivery_date="20261201", feature_name="拓展区域")
            workbook = load_workbook(config.parent / receipt["bugDelivery"])
            sheet = workbook["Bug列表"]
            expected_webp = (config.parent / rel_webp).resolve().as_uri()
            self.assertEqual(sheet["D2"].value, "1. 打开查询页\n2. 点击清空")
            self.assertEqual(sheet["E2"].value, expected_webp)
            self.assertEqual(sheet["E2"].hyperlink.target, expected_webp)
            workbook.close()

            # Invalid reproduction type fails loudly instead of corrupting output.
            data["bugs"][0]["reproduction"] = 123
            with self.assertRaisesRegex(ValueError, "reproduction"):
                publish(config, data, delivery_date="20261201", feature_name="拓展区域")

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            _, config = self.make_run(state, "csv")
            rel_png = "evidence/cases/TC-032/2026-12-01T095447.872802+0000/screenshot.png"
            self.make_png(config.parent / rel_png)
            data = self.bug_data([rel_png, "https://example.com/a.png?k=1"])
            data["bugs"][0]["reproduction"] = "清除全部已选区域"
            receipt = publish(config, data, delivery_date="20261201", feature_name="拓展区域")
            with (config.parent / receipt["bugDelivery"]).open(encoding="utf-8-sig", newline="") as stream:
                row = next(csv.DictReader(stream))
            self.assertEqual(row["操作步骤"], "清除全部已选区域")
            self.assertEqual(
                row["证据（截图）"],
                f"{(config.parent / rel_png).resolve().as_uri()}\nhttps://example.com/a.png?k=1",
            )

    def test_legacy_bug_table_header_migrates(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            project, config = self.make_run(state, "csv")
            tables = project / "tables"
            tables.mkdir()
            with (tables / "bugs.csv").open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(["序号", "模块", "标题描述", "操作步骤", "证据（截图）", "期望", "实际结果", "优先级"])
                writer.writerow(["01", "", "旧缺陷", "步骤", "", "期望", "实际", "P0"])
            (tables / "bugs.meta.json").write_text(json.dumps([{"fingerprint": "c" * 64, "number": "01",
                "title": "旧缺陷", "runIds": "[]", "caseIds": "[]", "createdAt": "t", "firstSeenAt": "t"}]))
            publish(config, self.bug_data(["screen.png"]), delivery_date="20261105", feature_name="测试")
            with (tables / "bugs.csv").open(encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(list(rows[0]), ["优先级", "模块", "标题描述", "操作步骤", "证据（截图）", "期望"])
            self.assertEqual([(r["优先级"], r["标题描述"]) for r in rows], [("P0", "旧缺陷"), ("P1", "输入未截断")])


if __name__ == "__main__":
    unittest.main()
