import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = str(Path(__file__).resolve().parents[1] / "scripts" / "host_config.py")


class EnsureRunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.project = self.root / "app"
        self.project.mkdir()
        self.config = self.root / "runtime" / "argus-model.json"
        self.project_dir = self.root / "state" / "projects" / "app"

    def tearDown(self):
        self.tmp.cleanup()

    def run_ensure(self, *extra, session="s1", suite="demo"):
        command = [sys.executable, SCRIPT, "ensure-run", "--host", "claude", "--project", str(self.project),
                   "--runtime-dir", str(self.root / "runtime"), "--state-dir", str(self.root / "state"),
                   *(["--session-id", session] if session else []), *(["--suite", suite] if suite else []), *extra]
        result = subprocess.run(command, capture_output=True, text=True)
        return result.returncode, json.loads(result.stdout)

    def ids(self, report):
        return [question["id"] for question in report["questions"]]

    def test_first_case_design_asks_model_mapping_and_case_format_then_creates_run(self):
        code, report = self.run_ensure("--stage", "cases")
        self.assertEqual(code, 0, report)
        self.assertEqual(report["status"], "NEEDS_INPUT")
        self.assertEqual(self.ids(report), ["model_mapping", "case_format"])
        self.assertFalse((self.project_dir / "runs").exists())

        code, report = self.run_ensure("--stage", "cases", "--answers",
                                       '{"model_mapping": "全部继承当前会话（推荐）", "case_format": "CSV"}')
        self.assertEqual(code, 0, report)
        self.assertEqual(report["status"], "READY")
        self.assertEqual(report["effective"]["caseFormat"], "csv")
        saved = json.loads(self.config.read_text())
        self.assertEqual(saved["roles"]["script_generation"]["model"], "inherit-parent")
        self.assertEqual(saved["projects"]["app"]["caseFormat"], "csv")
        snapshot = Path(report["runConfigPath"])
        self.assertTrue(snapshot.is_file())
        self.assertTrue((snapshot.parent / "cases").is_dir())
        for directory in (snapshot.parent, snapshot.parent.parent, snapshot.parent / "cases"):
            self.assertEqual(directory.stat().st_mode & 0o777, 0o700, directory)
        self.assertEqual(report["workspacePath"], str(snapshot.parent))
        manifest = json.loads(Path(report["manifestPath"]).read_text())
        self.assertEqual(Path(report["manifestPath"]), snapshot.parent / "manifest.json")
        self.assertEqual({k: manifest[k] for k in ("runId", "projectId", "runConfigHash", "state")},
                         {"runId": report["runId"], "projectId": "app",
                          "runConfigHash": report["runConfigHash"], "state": "initialized"})
        self.assertNotIn("platforms", manifest)
        self.assertEqual(report["privateFiles"], [])
        self.assertFalse((self.project_dir / "setup-answers.json").exists())

    def test_configured_project_goes_straight_to_ready_without_rewriting_config(self):
        self.run_ensure("--stage", "cases", "--answers", '{"model_mapping": "inherit", "case_format": "xlsx"}')
        before = self.config.read_bytes()
        code, report = self.run_ensure("--stage", "cases", session="s2")
        self.assertEqual(report["status"], "READY", report)
        self.assertFalse(report["sessionRunReused"])
        self.assertEqual(self.config.read_bytes(), before)
        manifest = Path(report["manifestPath"])
        manifest.write_text(json.dumps({"runId": report["runId"], "state": "design_completed"}))
        code, again = self.run_ensure("--stage", "cases", session="s2")
        self.assertTrue(again["sessionRunReused"])
        self.assertEqual(again["runId"], report["runId"])
        self.assertEqual(json.loads(manifest.read_text())["state"], "design_completed")

    def test_execute_stage_collects_answers_across_rounds_and_reports_private_files(self):
        code, report = self.run_ensure("--stage", "execute", "--platform", "web")
        self.assertEqual(self.ids(report), ["setup_preset"])
        self.assertEqual(report["configUi"]["preferredMode"], "web-form")
        self.assertEqual(report["privateFiles"][0]["status"], "MISSING")
        self.assertFalse((self.project_dir / "web-private.json").exists())

        code, report = self.run_ensure("--stage", "execute", "--platform", "web", "--answers",
                                       '{"setup_preset": "custom"}')
        first_round = self.ids(report)
        self.assertLessEqual(len(first_round), 3)
        self.assertEqual(first_round[:3], ["model_mapping", "human_case_review", "parallel_enabled"])

        self.run_ensure("--stage", "execute", "--platform", "web", "--answers",
                        '{"model_mapping": "inherit", "human_case_review": "no", "parallel_enabled": "no"}')
        saved = json.loads(self.config.read_text())
        self.assertIs(saved["projects"]["app"]["execution"]["requireHumanCaseReview"], False)

        code, report = self.run_ensure("--stage", "execute", "--platform", "web")
        self.assertEqual(self.ids(report), ["bug_destination"])

        code, report = self.run_ensure("--stage", "execute", "--platform", "web", "--answers",
                                       '{"bug_destination": "local"}')
        self.assertEqual(self.ids(report), ["local_format"])
        code, report = self.run_ensure("--stage", "execute", "--platform", "web", "--answers", '{"local_format": "CSV"}')
        self.assertEqual(report["status"], "READY", report)
        project = json.loads(self.config.read_text())["projects"]["app"]
        self.assertEqual(project["delivery"]["mode"], "local")
        self.assertEqual(project["bugPublisher"]["localFormat"], "csv")
        self.assertIs(report["effective"]["requireHumanCaseReview"], False)
        self.assertEqual(json.loads(Path(report["manifestPath"]).read_text())["platforms"], ["web"])

        files = {entry["file"]: entry for entry in report["privateFiles"]}
        self.assertEqual(files["web-private.json"]["status"], "TEMPLATE_CREATED")
        self.assertIn("baseUrl", files["web-private.json"]["missingFields"])
        self.assertEqual((self.project_dir / "web-private.json").stat().st_mode & 0o777, 0o600)
        self.assertEqual(files["mysql-private.json"]["status"], "NOT_CONFIGURED")
        self.assertFalse(files["mysql-private.json"]["blocking"])
        self.assertFalse((self.project_dir / "mysql-private.json").exists())

    def test_setup_preset_recommended_completes_execute_stage_in_one_round(self):
        code, prompt = self.run_ensure("--stage", "execute", "--platform", "web")
        self.assertEqual((code, prompt["status"], self.ids(prompt)), (0, "NEEDS_INPUT", ["setup_preset"]))
        labels = [o["label"] for o in prompt["questions"][0]["options"]]
        self.assertEqual(labels[0], "打开本地配置页（推荐）")

        code, report = self.run_ensure("--stage", "execute", "--platform", "web",
                                       "--answers", '{"setup_preset": "recommended"}')
        self.assertEqual((code, report["status"]), (0, "READY"), report)
        self.assertIs(report["effective"]["requireHumanCaseReview"], True)
        self.assertIs(report["effective"]["parallelEnabled"], False)
        self.assertEqual(report["effective"]["deliveryMode"], "local")
        self.assertEqual(report["effective"]["localFormat"], "xlsx")
        self.assertFalse((self.project_dir / "setup-answers.json").exists())

    def test_setup_preset_web_form_returns_runnable_guide_without_locking_pending(self):
        code, report = self.run_ensure("--stage", "execute", "--platform", "web",
                                       "--answers", '{"setup_preset": "web_form"}')
        self.assertEqual((code, report["status"]), (0, "NEEDS_INPUT"))
        self.assertEqual(report["questions"], [])
        self.assertEqual(report["guides"][0]["mode"], "web-form")
        self.assertIn("config_ui.py", report["guides"][0]["command"])
        self.assertFalse((self.project_dir / "setup-answers.json").exists())

    def test_same_run_uses_first_explicit_publication_without_changing_snapshot(self):
        _, design = self.run_ensure("--stage", "cases", "--answers", '{"model_mapping": "inherit", "case_format": "xlsx"}')
        snapshot = Path(design["runConfigPath"])
        before = snapshot.read_bytes()
        self.assertIs(json.loads(before)["deliveryConfiguredAtFreeze"], False)
        code, execute = self.run_ensure("--stage", "execute", "--platform", "web", "--answers",
            '{"human_case_review": "yes", "parallel_enabled": "no", "bug_destination": "local", "local_format": "xlsx"}')
        self.assertEqual(code, 0, execute)
        self.assertEqual(execute["runId"], design["runId"])
        self.assertEqual(execute["effective"]["deliveryMode"], "local")
        self.assertEqual(execute["effective"]["localFormat"], "xlsx")
        self.assertEqual(snapshot.read_bytes(), before)
        run_dir = snapshot.parent
        data = {"schemaVersion": 1, "runId": execute["runId"], "bugs": [], "summary": {
            "status": "passed", "scope": "full", "coverage": {}, "p0": {}, "counts": {},
            "cleanup": {}, "limitations": [], "featureOverview": "test", "caseCount": 0,
            "executedCount": 0, "passedCount": 0, "incompleteCases": [], "executor": "",
            "executedAt": "2026-11-27T12:00:00+08:00"}}
        inputs = self.root / "publication.json"
        inputs.write_text(json.dumps(data))
        (snapshot.parent / "results.json").write_text('{"results": [{"caseId": "TC-1", "status": "passed"}]}')
        scripts = Path(__file__).resolve().parents[2]
        published = subprocess.run([sys.executable, str(scripts / "bug-reporter/scripts/local_table.py"),
            "--run-config", str(snapshot), "--input", str(inputs), "--delivery-date", "20261127",
            "--feature-name", "same-run"], text=True, capture_output=True)
        self.assertEqual(published.returncode, 0, published.stdout + published.stderr)
        self.assertEqual(json.loads(published.stdout)["format"], "xlsx")
        (run_dir / "results.json").write_text(json.dumps({"bugs": []}))
        gated = subprocess.run([sys.executable, str(scripts / "argus/scripts/phase_gate.py"),
            str(run_dir), "--phase", "delivery", "--json"], text=True, capture_output=True)
        self.assertEqual(gated.returncode, 0, gated.stdout + gated.stderr)
        self.assertEqual(snapshot.read_bytes(), before)
        manifest = json.loads(Path(execute["manifestPath"]).read_text())
        self.assertEqual(manifest["publication"]["bugPublisher"]["localFormat"], "xlsx")
        saved = json.loads(self.config.read_text())
        saved["projects"]["app"]["bugPublisher"].update(localFormat="csv", csvConfirmed=True)
        self.config.write_text(json.dumps(saved))
        _, again = self.run_ensure("--stage", "publish")
        self.assertEqual(json.loads(Path(again["manifestPath"]).read_text())["publication"], manifest["publication"])

    def test_reused_snapshot_with_channel_picks_up_first_format(self):
        self.run_ensure("--stage", "cases", "--config-only", "--answers",
                        '{"model_mapping":"inherit","case_format":"xlsx"}')
        saved = json.loads(self.config.read_text())
        saved["projects"]["app"].update(delivery={"mode": "local"}, bugPublisher={"method": "local"})
        self.config.write_text(json.dumps(saved))
        _, design = self.run_ensure("--stage", "cases")
        snapshot = Path(design["runConfigPath"])
        before = snapshot.read_bytes()
        _, prompt = self.run_ensure("--stage", "publish")
        self.assertEqual(self.ids(prompt), ["local_format"])
        _, configured = self.run_ensure("--stage", "publish", "--answers", '{"local_format":"csv"}')
        self.assertEqual(configured["runId"], design["runId"])
        _, resumed = self.run_ensure("--stage", "publish")
        self.assertEqual(resumed["status"], "READY")
        manifest = json.loads(Path(resumed["manifestPath"]).read_text())
        self.assertEqual(manifest["publication"], {"localFormat": "csv"})
        self.assertEqual(resumed["effective"]["localFormat"], "csv")
        self.assertEqual(snapshot.read_bytes(), before)

    def test_partial_setup_reuses_format_while_collecting_destination(self):
        self.run_ensure("--stage", "cases", "--answers", '{"model_mapping": "inherit", "case_format": "xlsx"}')
        saved = json.loads(self.config.read_text())
        saved["projects"]["app"]["bugPublisher"] = {"localFormat": "xlsx"}
        self.config.write_text(json.dumps(saved))
        _, report = self.run_ensure("--stage", "publish", "--answers", '{"bug_destination": "local"}')
        self.assertEqual(report["status"], "READY", report)
        self.assertEqual(json.loads(self.config.read_text())["projects"]["app"]["bugPublisher"]["localFormat"], "xlsx")

    def test_saved_delivery_missing_format_asks_once_and_persists_single_choice(self):
        self.run_ensure("--stage", "cases", "--answers", '{"model_mapping": "inherit", "case_format": "xlsx"}')
        for mode, publisher, fallback in (
                ("local", {"method": "local"}, "ask"),
                ("both", {"method": "cli", "targetUrl": "https://example.com/custom"}, "ask"),
                ("online", {"method": "cli", "tableAction": "import"}, "ask"),
                ("online", {"method": "cli"}, "local")):
            with self.subTest(mode=mode, publisher=publisher, fallback=fallback):
                saved = json.loads(self.config.read_text())
                entry = saved["projects"]["app"]
                entry.update(delivery={"mode": mode, "onFailure": fallback}, bugPublisher=publisher)
                self.config.write_text(json.dumps(saved))
                code, report = self.run_ensure("--stage", "publish", "--config-only")
                self.assertEqual(self.ids(report), ["local_format"], report)
                self.assertEqual([o["label"] for o in report["questions"][0]["options"]], ["Excel（推荐）", "CSV"])
                for invalid in (["xlsx", "csv"], "xlsx,csv"):
                    code, report = self.run_ensure("--stage", "publish", "--config-only", "--answers",
                                                   json.dumps({"local_format": invalid}))
                    self.assertEqual(code, 2, report)
                code, report = self.run_ensure("--stage", "publish", "--config-only", "--answers",
                                               '{"local_format": "Excel（推荐）"}')
                self.assertEqual(report["status"], "CONFIGURED", report)
                stored = json.loads(self.config.read_text())["projects"]["app"]["bugPublisher"]
                self.assertEqual(stored, {**publisher, "localFormat": "xlsx"})
                before = self.config.read_bytes()
                code, report = self.run_ensure("--stage", "publish", "--config-only")
                self.assertEqual(report["status"], "CONFIGURED", report)
                self.assertEqual(self.config.read_bytes(), before)

    def test_legacy_csv_format_is_asked_again_until_confirmed(self):
        self.run_ensure("--stage", "cases", "--answers", '{"model_mapping": "inherit", "case_format": "xlsx"}')
        for delivery, extra in (({"mode": "local"}, {}), (None, {"bug_destination": "local"})):
            for label, expected in (("CSV", {"localFormat": "csv", "csvConfirmed": True}),
                                    ("Excel（推荐）", {"localFormat": "xlsx"})):
                with self.subTest(delivery=delivery, label=label):
                    saved = json.loads(self.config.read_text())
                    entry = saved["projects"]["app"]
                    entry.pop("delivery", None)
                    if delivery:
                        entry["delivery"] = delivery
                    entry["bugPublisher"] = {"localFormat": "csv", **({"method": "local"} if delivery else {})}
                    self.config.write_text(json.dumps(saved))
                    _, report = self.run_ensure("--stage", "publish", "--config-only", "--answers", json.dumps(extra))
                    self.assertEqual(self.ids(report), ["local_format"], report)
                    _, report = self.run_ensure("--stage", "publish", "--config-only", "--answers",
                                                json.dumps({"local_format": label}))
                    self.assertEqual(report["status"], "CONFIGURED", report)
                    stored = json.loads(self.config.read_text())["projects"]["app"]["bugPublisher"]
                    self.assertEqual({k: stored.get(k) for k in ("localFormat", "csvConfirmed") if k in stored},
                                     expected)
                    _, report = self.run_ensure("--stage", "publish", "--config-only")
                    self.assertEqual(report["status"], "CONFIGURED", report)

    def test_config_only_saves_settings_without_creating_run(self):
        answers = json.dumps({"model_mapping": "inherit", "human_case_review": "yes", "parallel_enabled": "no",
                              "bug_destination": "local", "local_format": "CSV"})
        self.run_ensure("--stage", "execute", "--platform", "web", "--config-only", "--answers", answers)
        code, report = self.run_ensure("--stage", "execute", "--platform", "web", "--config-only")
        self.assertEqual(code, 0, report)
        self.assertEqual(report["status"], "CONFIGURED", report)
        self.assertNotIn("runId", report)
        self.assertIs(report["effective"]["requireHumanCaseReview"], True)
        self.assertEqual(json.loads(self.config.read_text())["projects"]["app"]["delivery"]["mode"], "local")
        self.assertEqual({e["file"] for e in report["privateFiles"]}, {"web-private.json", "mysql-private.json"})
        self.assertFalse((self.project_dir / "runs").exists())
        self.assertFalse((self.project_dir / ".sessions").exists())

        code, report = self.run_ensure("--stage", "cases", "--answers", '{"case_format": "xlsx"}', session="s2")
        self.assertEqual(report["status"], "READY", report)
        self.assertEqual([p.name for p in (self.project_dir / "suites" / "demo" / "runs").iterdir()], [report["runId"]])

    def test_existing_private_file_is_not_overwritten(self):
        self.run_ensure("--stage", "cases", "--answers", '{"model_mapping": "inherit", "case_format": "xlsx"}')
        web = self.project_dir / "web-private.json"
        web.write_text(json.dumps({"baseUrl": "https://test.example", "accounts": {}}))
        web.chmod(0o600)
        self.run_ensure("--stage", "explore", "--platform", "web", "--answers",
                        json.dumps({"human_case_review": "yes"}))
        code, report = self.run_ensure("--stage", "explore", "--platform", "web")
        self.assertEqual(report["status"], "READY", report)
        self.assertEqual(report["privateFiles"][0]["status"], "FILLED")
        self.assertEqual(json.loads(web.read_text())["baseUrl"], "https://test.example")

    def test_mobile_stage_creates_private_template_that_validator_reports_field_by_field(self):
        self.run_ensure("--stage", "cases", "--answers", '{"model_mapping": "inherit", "case_format": "xlsx"}')
        code, report = self.run_ensure("--stage", "explore", "--platform", "mobile",
                                       "--answers", '{"human_case_review": "yes"}')
        self.assertEqual(report["status"], "READY", report)
        entry = report["privateFiles"][0]
        self.assertEqual((entry["file"], entry["status"]), ("mobile-private.json", "TEMPLATE_CREATED"))
        self.assertIn("targets[0].deviceId", entry["missingFields"])
        self.assertNotIn("targets[0].appPath", entry["missingFields"])
        self.assertIn("service.baseUrl", entry["missingFields"])
        mobile = self.project_dir / "mobile-private.json"
        self.assertEqual(mobile.stat().st_mode & 0o777, 0o600)
        validator = Path(__file__).resolve().parents[2] / "mobile-e2e-test/scripts/validate_config.py"
        result = subprocess.run([sys.executable, "-B", str(validator), str(mobile)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        for field in ("targets[0].platform: must be android or ios", "targets[0].deviceId: required",
                      "targets[0].appId: required", "service.baseUrl: required",
                      "accounts.default.password: required"):
            self.assertIn(field, result.stderr)
        self.assertNotIn("targets[0].appPath", result.stderr)
        mobile.write_text(json.dumps({"schemaVersion": 1, "targets": []}))
        code, report = self.run_ensure("--stage", "explore", "--platform", "mobile")
        self.assertEqual(report["privateFiles"][0]["status"], "INCOMPLETE")
        self.assertEqual(json.loads(mobile.read_text())["targets"], [])

    def test_custom_model_answer_points_to_guide_until_roles_are_saved(self):
        code, report = self.run_ensure("--stage", "cases", "--answers", '{"model_mapping": "custom", "case_format": "xlsx"}')
        self.assertEqual(report["status"], "NEEDS_INPUT")
        self.assertEqual(report["questions"], [])
        self.assertEqual(report["guides"], [{"id": "model_mapping", "guide": "references/models.md"}])
        saved = subprocess.run([sys.executable, SCRIPT, "save", "--host", "claude", "--project", str(self.project),
                                "--runtime-dir", str(self.root / "runtime"), "--state-dir", str(self.root / "state"),
                                "--overrides",
                                '{"schemaVersion": 1, "roles": {"script_generation": {"mode": "delegate", "model": "m1"}}}'],
                               capture_output=True, text=True)
        self.assertEqual(saved.returncode, 0, saved.stdout)
        code, report = self.run_ensure("--stage", "cases")
        self.assertEqual(report["status"], "READY", report)

    def test_rejects_invalid_answer_and_missing_platform(self):
        code, report = self.run_ensure("--stage", "cases", "--answers", '{"model_mapping": "maybe"}')
        self.assertEqual(code, 2)
        self.assertEqual(report["reason"], "invalid answer: model_mapping")
        code, report = self.run_ensure("--stage", "execute")
        self.assertEqual(code, 2)
        self.assertEqual(report["reason"], "platform is required for this stage")
        code, report = self.run_ensure("--stage", "cases", "--overrides", '{"schemaVersion": 1}')
        self.assertEqual(code, 2)
        self.assertFalse(self.config.exists())

    def test_run_id_reuses_existing_run_when_host_has_no_session_id(self):
        code, first = self.run_ensure("--stage", "cases", "--answers", '{"model_mapping": "inherit", "case_format": "xlsx"}', session=None)
        self.assertEqual(first["status"], "READY", first)
        code, again = self.run_ensure("--stage", "execute", "--platform", "api", "--run-id", first["runId"], "--answers",
                                      '{"human_case_review": "yes", "parallel_enabled": "no", "bug_destination": "local", "local_format": "csv"}',
                                      session=None)
        self.assertEqual(again["status"], "READY", again)
        self.assertEqual(again["runId"], first["runId"])
        self.assertEqual(again["runConfigHash"], first["runConfigHash"])
        self.assertTrue(again["sessionRunReused"])
        self.assertEqual([p.name for p in (self.project_dir / "suites" / "demo" / "runs").iterdir()], [first["runId"]])

    def test_runs_group_by_suite_and_list_earlier_runs_with_cases(self):
        inherit = '{"model_mapping": "inherit", "case_format": "xlsx"}'
        code, report = self.run_ensure("--stage", "cases", "--answers", inherit, session="a", suite=None)
        self.assertEqual((code, report["reason"]), (2, "suite name is required for a new run"))
        _, first = self.run_ensure("--stage", "cases", "--answers", inherit, session="a", suite="登录 / 注册")
        self.assertEqual(first["suite"], "登录-注册")
        self.assertEqual(Path(first["workspacePath"]).parent, (self.project_dir / "suites" / "登录-注册" / "runs").resolve())
        (Path(first["workspacePath"]) / "cases" / "cases.json").write_text("{}")
        _, second = self.run_ensure("--stage", "cases", session="b", suite="登录 / 注册")
        _, other = self.run_ensure("--stage", "cases", session="c", suite="支付")
        self.assertEqual([r["runId"] for r in second["suiteRuns"]], [first["runId"]])
        self.assertEqual(other["suiteRuns"], [])
        self.assertEqual(second["viewRoot"], str(self.project.resolve() / ".argus"))

    def test_reports_entries_outside_the_project_layout_without_touching_them(self):
        _, report = self.run_ensure("--stage", "cases", "--answers", '{"model_mapping": "inherit", "case_format": "xlsx"}')
        self.assertNotIn("strayEntries", report)
        (self.project_dir / "deliverables").mkdir()
        (self.project_dir / "packages").mkdir()
        _, report = self.run_ensure("--stage", "cases", session="s2")
        self.assertEqual(report["strayEntries"], ["deliverables"])
        self.assertTrue((self.project_dir / "deliverables").is_dir())

    def test_legacy_flat_run_is_still_resumed_by_run_id(self):
        _, first = self.run_ensure("--stage", "cases", "--answers", '{"model_mapping": "inherit", "case_format": "xlsx"}')
        legacy = self.project_dir / "runs" / first["runId"]
        legacy.parent.mkdir()
        Path(first["workspacePath"]).rename(legacy)
        code, again = self.run_ensure("--stage", "cases", "--run-id", first["runId"], session=None, suite=None)
        self.assertEqual((code, again["status"], again["workspacePath"]), (0, "READY", str(legacy.resolve())), again)

    def test_view_defaults_to_session_project_dot_argus_without_git_or_question(self):
        code, report = self.run_ensure("--stage", "cases", "--answers", '{"model_mapping": "inherit", "case_format": "xlsx"}')
        self.assertEqual((report["status"], report["viewRoot"]), ("READY", str(self.project.resolve() / ".argus")), report)

    def test_home_directory_keeps_view_in_private_workspace(self):
        command = [sys.executable, SCRIPT, "ensure-run", "--host", "claude", "--project", str(self.project),
                   "--runtime-dir", str(self.root / "runtime"), "--state-dir", str(self.root / "state"),
                   "--session-id", "s1", "--suite", "demo", "--stage", "cases",
                   "--answers", '{"model_mapping": "inherit", "case_format": "xlsx"}']
        result = subprocess.run(command, capture_output=True, text=True, env={**os.environ, "HOME": str(self.project)})
        self.assertEqual(Path(json.loads(result.stdout)["viewRoot"]), self.project_dir.resolve() / "view")

    def test_run_id_must_name_an_existing_run(self):
        self.run_ensure("--stage", "cases", "--answers", '{"model_mapping": "inherit", "case_format": "xlsx"}')
        code, report = self.run_ensure("--stage", "cases", "--run-id", "00000000-0000-4000-8000-000000000000", session=None)
        self.assertEqual((code, report["reason"]), (2, "existing run snapshot not found"))
        code, report = self.run_ensure("--stage", "cases", "--run-id", "../app", session=None)
        self.assertEqual((code, report["reason"]), (2, "invalid run ID"))
        code, report = self.run_ensure("--stage", "cases", "--run-id", "00000000-0000-4000-8000-000000000000", "--new-task")
        self.assertEqual((code, report["reason"]), (2, "--run-id cannot be combined with --new-task"))

    def test_config_errors_report_their_reason(self):
        saved = subprocess.run([sys.executable, SCRIPT, "save", "--host", "claude", "--project", str(self.project),
                                "--runtime-dir", str(self.root / "runtime"), "--state-dir", str(self.root / "state"),
                                "--overrides", '{"schemaVersion": 1, "execution": {"parallelEnabled": "yes"}}'],
                               capture_output=True, text=True)
        self.assertEqual(saved.returncode, 2)
        self.assertEqual(json.loads(saved.stdout)["reason"], "execution.parallelEnabled must be a boolean")
        code, report = self.run_ensure("--stage", "cases", "--answers", '{"model_mapping": "private-value"')
        self.assertEqual(code, 2)
        self.assertNotIn("private-value", json.dumps(report))
        self.assertEqual(report["reason"], "inspect the indicated stage and local configuration")

    def save(self, overrides):
        result = subprocess.run([sys.executable, SCRIPT, "save", "--host", "claude", "--project", str(self.project),
                                 "--runtime-dir", str(self.root / "runtime"), "--state-dir", str(self.root / "state"),
                                 "--overrides", overrides], capture_output=True, text=True)
        return result.returncode, json.loads(result.stdout)

    def test_api_mode_is_retired_and_saved_api_role_can_be_replaced(self):
        retired = "roles.script_generation uses retired api mode; save a delegate binding for it"
        code, report = self.save('{"schemaVersion": 1, "roles": {"script_generation": {"mode": "api", "model": "m1"}}}')
        self.assertEqual((code, report["reason"]), (2, retired))
        self.config.parent.mkdir(parents=True)
        self.config.write_text(json.dumps({"schemaVersion": 1, "roles": {
            "case_review": {"mode": "delegate", "model": "inherit-parent"},
            "script_generation": {"mode": "api", "model": "m1", "protocol": "openai-chat", "apiKeyEnv": "KEY"}}}))
        code, report = self.run_ensure("--stage", "cases")
        self.assertEqual((code, report["reason"]), (2, retired))
        code, report = self.save('{"schemaVersion": 1, "roles": {"script_generation": {"mode": "delegate", "model": "inherit-parent"}}}')
        self.assertEqual(code, 0, report)
        self.assertEqual(json.loads(self.config.read_text())["roles"]["script_generation"],
                         {"mode": "delegate", "model": "inherit-parent"})
        code, report = self.run_ensure("--stage", "cases", "--answers", '{"case_format": "xlsx"}')
        self.assertEqual(report["status"], "READY", report)

    def test_case_format_flag_overrides_single_new_run_without_mutating_project_default(self):
        self.run_ensure("--stage", "cases", "--answers", '{"model_mapping": "inherit", "case_format": "xlsx"}')
        before = self.config.read_bytes()

        code, report = self.run_ensure("--stage", "cases", "--new-task", "--case-format", "xmind")
        self.assertEqual(code, 0, report)
        self.assertEqual(report["status"], "READY")
        self.assertEqual(report["effective"]["caseFormat"], "xmind")
        frozen = json.loads(Path(report["runConfigPath"]).read_text())
        self.assertEqual(frozen["config"]["caseFormat"], "xmind")
        self.assertEqual(self.config.read_bytes(), before, "saved project default stays xlsx")

        code, conflict = self.run_ensure("--stage", "cases", "--case-format", "csv")
        self.assertEqual(code, 2)
        self.assertIn("different caseFormat", conflict["reason"])

        code, bad_only = self.run_ensure("--stage", "cases", "--config-only", "--case-format", "xmind")
        self.assertEqual(code, 2)
        self.assertIn("--config-only", bad_only["reason"])

        saved_err = subprocess.run(
            [sys.executable, SCRIPT, "doctor", "--host", "claude", "--project", str(self.project),
             "--runtime-dir", str(self.root / "runtime"), "--state-dir", str(self.root / "state"),
             "--case-format", "xmind"],
            capture_output=True, text=True,
        )
        self.assertEqual(saved_err.returncode, 2)
        self.assertIn("only valid for ensure-run", json.loads(saved_err.stdout)["reason"])

    def test_case_format_flag_skips_case_format_question_for_unconfigured_project(self):
        code, report = self.run_ensure("--stage", "cases", "--case-format", "xmind",
                                       "--answers", '{"model_mapping": "inherit"}')
        self.assertEqual(code, 0, report)
        self.assertEqual(report["status"], "READY")
        self.assertEqual(report["effective"]["caseFormat"], "xmind")
        self.assertNotIn("caseFormat", json.loads(self.config.read_text())["projects"]["app"])

    def test_ensure_run_records_device_and_mode_into_manifest_workflow(self):
        code, reg = self.run_ensure("--stage", "cases", "--mode", "regression",
                                    "--answers", '{"model_mapping": "inherit", "case_format": "xlsx"}', session=None)
        self.assertEqual((code, reg["status"]), (0, "READY"), reg)
        manifest_path = Path(reg["manifestPath"])
        self.assertEqual(json.loads(manifest_path.read_text())["scope"]["workflow"], {"mode": "regression"})

        exec_answers = '{"human_case_review": "yes", "parallel_enabled": "no", "bug_destination": "local", "local_format": "xlsx"}'
        code, exec_run = self.run_ensure("--stage", "execute", "--platform", "mobile", "--device", "android",
                                         "--run-id", reg["runId"], "--answers", exec_answers, session=None, suite=None)
        self.assertEqual((code, exec_run["status"]), (0, "READY"), exec_run)
        self.assertEqual(json.loads(manifest_path.read_text())["scope"]["workflow"],
                         {"mode": "regression", "device": "android"})

        code, bad = self.run_ensure("--stage", "execute", "--platform", "web", "--device", "android",
                                    "--new-task", session=None)
        self.assertEqual(code, 2)
        self.assertIn("mobile", bad["reason"])


if __name__ == "__main__":
    unittest.main()
