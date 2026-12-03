import hashlib
import runpy
import json
import os
import tempfile
import uuid
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from config_schema import load_override, project_settings, runtime_overrides
from discovery import host_agent_slots, inspect_config
from workspace import configure, configure_session, freeze_run, workspace_paths


SCRIPT = str(Path(__file__).resolve().parents[1] / "scripts" / "host_config.py")


def cli(root, command, *extra, host="codex", project=None, session=None, runtime_dir=None):
    env = {k: v for k, v in os.environ.items() if k not in {"CODEX_THREAD_ID", "CODEX_SESSION_ID"}}
    if session:
        env["CODEX_THREAD_ID"] = session
    result = subprocess.run([sys.executable, "-B", SCRIPT, command, "--host", host,
                             "--project", str(project or root / "project"), "--runtime-dir", str(runtime_dir or root / "runtime"),
                             "--state-dir", str(root / "state"), *(["--suite", "demo"] if command == "ensure-run" else []), *extra],
                            env=env, capture_output=True, text=True)
    return result.returncode, json.loads(result.stdout)


class RunIdTests(unittest.TestCase):
    def test_generated_ids_are_unique_with_concurrent_runs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "项目 name"
            project.mkdir()
            session = lambda run_id=None: configure_session(project, "codex", root / "runtime", None, root / "state",
                                                            None, None, False, run_id, suite="demo")
            with ThreadPoolExecutor(max_workers=4) as executor:
                runs = list(executor.map(lambda _: session(), range(4)))
            self.assertEqual(len({run[4] for run in runs}), 4)
            self.assertTrue(all(uuid.UUID(run[4]).version == 4 for run in runs))
            self.assertEqual({run[1]["projectId"] for run in runs}, {"项目-name"})
            self.assertTrue(all(run[3].is_file() for run in runs))
            self.assertEqual(session(runs[0][4])[4:], (runs[0][4], True))

    def test_cli_reuses_session_run_and_preserves_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            run = lambda *extra: cli(root, "ensure-run", "--stage", "cases", *extra, session="test-session")
            code, report = run()
            self.assertEqual((code, report["status"]), (0, "READY"), report)
            snapshot = Path(report["runConfigPath"])
            before = snapshot.read_bytes()
            code, second = run()
            self.assertEqual(code, 0, second)
            self.assertEqual(second["runId"], report["runId"])
            self.assertTrue(second["sessionRunReused"])
            self.assertEqual(snapshot.read_bytes(), before)
            self.assertEqual(len(list(snapshot.parent.parent.iterdir())), 1)
            code, changed = run("--overrides", json.dumps({"schemaVersion": 1, "defaultEffort": "high"}))
            self.assertEqual(code, 2)
            self.assertEqual(changed["reason"], "ensure-run takes --stage and rejects overrides")
            self.assertEqual(snapshot.read_bytes(), before)
            code, new = run("--new-task")
            self.assertEqual(code, 0, new)
            self.assertNotEqual(new["runId"], report["runId"])

    def test_missing_existing_snapshot_is_not_recreated(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            run = lambda: cli(root, "ensure-run", "--stage", "cases", session="missing-snapshot")
            code, first = run()
            self.assertEqual(code, 0, first)
            snapshot = Path(first["runConfigPath"])
            (snapshot.parent / "manifest.json").write_text("{}")
            snapshot.unlink()
            code, retried = run()
            self.assertEqual(code, 2)
            self.assertIn("snapshot is missing", retried["reason"])
            self.assertFalse(snapshot.exists())

    def test_parallel_cli_calls_share_session_run(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(cli(root, "save", "--overrides", json.dumps({"schemaVersion": 1, "roles": {}}),
                                 "--project-overrides", json.dumps({"schemaVersion": 1, "caseFormat": "xlsx"}))[0], 0)
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(lambda _: cli(root, "ensure-run", "--stage", "cases", session="concurrent-session"), range(4)))
            self.assertTrue(all(code == 0 for code, _ in results), results)
            reports = [report for _, report in results]
            self.assertEqual(len({report["runId"] for report in reports}), 1)
            self.assertEqual(sum(not report["sessionRunReused"] for report in reports), 1)

    def test_same_name_projects_and_legacy_reuse(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first, second = root / "a" / "app", root / "b" / "app"
            first.mkdir(parents=True)
            second.mkdir(parents=True)
            options = dict(runtime_dir=root / "runtime", state_dir=root / "state", save=True)
            one = configure(first, "codex", **options)
            two = configure(second, "codex", **options)
            self.assertEqual(one[1]["projectId"], "app")
            self.assertEqual(two[1]["projectId"], "app-01")
            self.assertEqual(configure(first, "codex", **options)[1]["projectId"], "app")
            third = root / "c" / "app"
            third.mkdir(parents=True)
            self.assertEqual(configure(third, "codex", **options)[1]["projectId"], "app-02")
            legacy = root / "legacy"
            legacy.mkdir()
            old_id = hashlib.sha256(str(legacy.resolve()).encode()).hexdigest()[:24]
            (root / "state" / "projects" / old_id).mkdir()
            self.assertEqual(configure(legacy, "codex", **options)[1]["projectId"], old_id)
            self.assertEqual(configure(first, "codex", project_id=old_id, **options)[1]["projectId"], old_id)

    def test_existing_numbered_project_is_reused(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "app"
            project.mkdir()
            existing = root / "state" / "projects" / "app-01"
            existing.mkdir(parents=True)
            (existing / ".project-id").write_text(hashlib.sha256(str(project.resolve()).encode()).hexdigest()[:24])
            options = dict(runtime_dir=root / "runtime", state_dir=root / "state")
            self.assertEqual(configure(project, "codex", **options)[1]["projectId"], "app-01")


class InlineOverridesTests(unittest.TestCase):
    def test_new_runs_reuse_project_without_rewriting_setup_or_private_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            options = dict(runtime_dir=root / "runtime", state_dir=root / "state")
            expected, sources, config_path = configure(
                root / "project", "codex", **options, save=True,
                overrides={"schemaVersion": 1, "roles": {}, "execution": {"requireHumanCaseReview": False}},
                project_overrides={"schemaVersion": 1, "caseFormat": "xlsx"})
            old_snapshot = freeze_run(root / "project", "codex", str(uuid.uuid4()), **options, suite="demo")[3]
            project_dir = Path(sources["projectDir"])
            private_files = [project_dir / name for name in ("web-private.json", "mysql-private.json")]
            for path in private_files:
                path.write_text(json.dumps({"password": "private-test-secret"}))
                path.chmod(0o600)
            protected = [config_path, old_snapshot, *private_files]
            before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in protected}
            snapshots = []
            for _ in range(2):
                code, report = cli(root, "ensure-run", "--stage", "cases", "--project-id", sources["projectId"],
                                   "--new-task", project=root / "new-chat-directory", session="chat")
                self.assertEqual((code, report["status"]), (0, "READY"), report)
                self.assertEqual(report["projectId"], sources["projectId"])
                snapshot = Path(report["runConfigPath"])
                data = json.loads(snapshot.read_text())
                self.assertEqual(data["config"], expected)
                self.assertEqual(data["runId"], report["runId"])
                self.assertEqual(snapshot.parent.parent, project_dir / "suites" / "demo" / "runs")
                self.assertEqual(snapshot.name, "run-config.json")
                self.assertEqual(sorted(snapshot.parent.iterdir()),
                                 sorted([snapshot, snapshot.parent / "cases", snapshot.parent / "manifest.json"]))
                self.assertNotIn("private-test-secret", snapshot.read_text() + json.dumps(report))
                snapshots.append(snapshot)
            self.assertNotEqual(*snapshots)
            self.assertEqual({path: (path.read_bytes(), path.stat().st_mtime_ns) for path in protected}, before)
            self.assertEqual([path.resolve() for path in (root / "state" / "projects").iterdir()
                              if path.is_dir()], [project_dir])

    def test_reused_run_snapshot_rejects_different_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            options = dict(runtime_dir=root / "runtime", state_dir=root / "state")
            project = root / "project"
            configure(project, "codex", **options, save=True)
            snapshot = freeze_run(project, "codex", "new-run", **options, suite="demo")[3]
            before = snapshot.read_bytes()
            configure(project, "codex", **options, save=True, overrides={
                "schemaVersion": 1, "execution": {"requireHumanCaseReview": False}})
            with self.assertRaises(FileExistsError):
                freeze_run(project, "codex", "new-run", **options, suite="demo")
            self.assertEqual(snapshot.read_bytes(), before)

    def test_cli_accepts_confirmed_inline_overrides_and_freezes_them(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            code, saved = cli(root, "save",
                              "--overrides", json.dumps({"schemaVersion": 1, "roles": {}, "execution": {"requireHumanCaseReview": True}}),
                              "--project-overrides", json.dumps({"schemaVersion": 1, "caseFormat": "xlsx"}))
            self.assertEqual(code, 0, saved)
            code, report = cli(root, "ensure-run", "--stage", "cases")
            self.assertEqual((code, report["status"]), (0, "READY"), report)
            snapshot = json.loads(Path(report["runConfigPath"]).read_text())
            self.assertEqual(report["runConfigHash"], hashlib.sha256(Path(report["runConfigPath"]).read_bytes()).hexdigest())
            self.assertEqual(snapshot["config"]["caseFormat"], "xlsx")
            self.assertTrue(snapshot["config"]["execution"]["requireHumanCaseReview"])
            self.assertEqual(list((root / "state").rglob("*.csv")), [])
            self.assertEqual(list((root / "state").rglob("*.xlsx")), [])

    def test_file_override_remains_supported(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "override.json"
            data = {"schemaVersion": 1, "execution": {"requireHumanCaseReview": False}}
            path.write_text(json.dumps(data))
            self.assertEqual(load_override(str(path)), data)

    def test_rejects_mistyped_delivery_keys(self):
        with self.assertRaises(ValueError):
            project_settings({"schemaVersion": 1, "delivery": {"channel": "local", "format": "csv"}})


class SetupArtifactTests(unittest.TestCase):
    def test_initialization_does_not_create_or_change_tables(self):
        for case_format in ("xmind", "xlsx", "csv"):
            with self.subTest(case_format=case_format), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                project = root / "project"
                project.mkdir()
                state = root / "state"
                existing = state / "projects" / "existing" / "tables" / "bugs.csv"
                existing.parent.mkdir(parents=True)
                existing.write_text("historical data\n")
                before = {p.relative_to(state): p.read_bytes() for p in state.rglob("*") if p.is_file()}
                configure(project, "codex", runtime_dir=root / "runtime", state_dir=state,
                          save=True, project_overrides={"schemaVersion": 1, "caseFormat": case_format})
                tables = {p.relative_to(state): p.read_bytes() for p in state.rglob("*")
                          if p.is_file() and p.suffix in {".csv", ".xlsx"}}
                self.assertEqual(tables, before)


class HumanCaseReviewConfigTests(unittest.TestCase):
    def test_default_legacy_config_and_frozen_switch(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            runtime = root / "runtime"
            runtime.mkdir()
            config_path = runtime / "argus-model.json"
            config_path.write_text(json.dumps({
                "schemaVersion": 1, "execution": {"workers": 3}, "projects": {}
            }))

            options = dict(runtime_dir=runtime, state_dir=root / "state")
            run = lambda run_id: freeze_run(project, "codex", run_id, **options, suite="demo")

            config, _, _, snapshot = run("default")
            self.assertIs(config["execution"]["requireHumanCaseReview"], True)
            original_snapshot = snapshot.read_bytes()
            preview = configure(project, "codex", **options, overrides={
                "schemaVersion": 1, "execution": {"requireHumanCaseReview": False}})[0]
            self.assertIs(preview["execution"]["requireHumanCaseReview"], False)
            self.assertIs(run("preview-not-saved")[0]["execution"]["requireHumanCaseReview"], True)
            configure(project, "codex", **options, save=True, overrides={
                "schemaVersion": 1, "execution": {"requireHumanCaseReview": False}})
            config = run("disabled")[0]
            self.assertIs(config["execution"]["requireHumanCaseReview"], False)
            self.assertNotIn("workers", config["execution"])
            self.assertEqual(snapshot.read_bytes(), original_snapshot)

    def test_project_switch_and_runtime_precedence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            options = dict(runtime_dir=root / "runtime", state_dir=root / "state",
                           project_overrides={"schemaVersion": 1, "execution": {
                               "requireHumanCaseReview": False}})
            self.assertIs(configure(project, "codex", **options)[0]["execution"]["requireHumanCaseReview"], False)
            config = configure(project, "codex", **options, overrides={
                "schemaVersion": 1, "execution": {"requireHumanCaseReview": True}})[0]
            self.assertIs(config["execution"]["requireHumanCaseReview"], True)

    def test_execution_must_be_an_object(self):
        with self.assertRaisesRegex(ValueError, "^execution must be an object$"):
            project_settings({"schemaVersion": 1, "execution": True})

    def test_case_format_is_one_known_format(self):
        for value in ("xlsx", "xmind", "csv"):
            project_settings({"schemaVersion": 1, "caseFormat": value})
        for value in ("pdf", ["xlsx"], "", None):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "caseFormat"):
                    project_settings({"schemaVersion": 1, "caseFormat": value})

    def test_switch_rejects_non_booleans(self):
        for validate in (project_settings, runtime_overrides):
            for value in ("false", "true", 0, 1, None, [], {}):
                with self.subTest(validator=validate.__name__, value=value):
                    with self.assertRaisesRegex(ValueError, "must be a boolean"):
                        validate({"schemaVersion": 1, "execution": {
                            "requireHumanCaseReview": value}})


class RetiredFieldTests(unittest.TestCase):
    def test_saved_retired_fields_are_dropped_and_new_ones_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            runtime = root / "runtime"
            runtime.mkdir()
            config_path = runtime / "argus-model.json"
            config_path.write_text(json.dumps({
                "schemaVersion": 1, "decision": {"maxCallsPerRun": 5},
                "projects": {"project": {"schemaVersion": 1, "coverage": {"score": 0.9}, "prdPath": "/prd.md",
                                         "baseUrlEnv": "APP_URL", "allowedHosts": ["a.example"],
                                         "delivery": {"mode": "online"}, "bugPublisher": {"provider": "feishu"}}}}))
            configure(project, "codex", runtime_dir=runtime, state_dir=root / "state", save=True)
            config, _, _, snapshot = freeze_run(project, "codex", "retired", runtime_dir=runtime, state_dir=root / "state", suite="demo")
            frozen = json.loads(snapshot.read_text())
            saved = json.loads(config_path.read_text())
            for data in (config, frozen, saved, saved["projects"]["project"]):
                self.assertFalse({"decision", "coverage", "prdPath", "baseUrlEnv", "allowedHosts",
                                  "delivery", "bugPublisher"} & set(data))
        with self.assertRaises(ValueError):
            runtime_overrides({"schemaVersion": 1, "decision": {}})
        for key in ("coverage", "prdPath", "baseUrlEnv", "allowedHosts", "delivery", "bugPublisher"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                project_settings({"schemaVersion": 1, key: {}})





class RetiredExecutionKeyTests(unittest.TestCase):
    def test_saved_web_assistant_and_parallel_settings_are_dropped(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            options = dict(runtime_dir=root / "runtime", state_dir=root / "state")
            configure(project, "codex", **options, save=True, project_overrides={
                "schemaVersion": 1, "execution": {"webAssistant": "ego", "parallelEnabled": True,
                                                  "maxConcurrency": 3, "executionConcurrency": 2, "workers": 2}})
            config = freeze_run(project, "codex", "retired", **options, suite="demo")[0]
            self.assertEqual(set(config["execution"]) & {"webAssistant", "parallelEnabled", "maxConcurrency",
                                                         "executionConcurrency", "workers"}, set())


class ProjectNamingTests(unittest.TestCase):
    def test_names_collisions_and_concurrent_reuse(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "a" / "todo-app"
            options = dict(host="unknown", state_dir=root / "state", allocate=True)
            with ThreadPoolExecutor(max_workers=4) as pool:
                paths = list(pool.map(lambda _: workspace_paths(first, **options), range(4)))
            self.assertEqual({p["projectId"] for p in paths}, {"todo-app"})
            for index, expected in enumerate(("todo-app-01", "todo-app-02")):
                self.assertEqual(workspace_paths(root / str(index) / "todo-app", **options)["projectId"], expected)

    def test_existing_numbered_and_legacy_projects_are_reused(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "app"
            project_id = hashlib.sha256(str(project.resolve()).encode()).hexdigest()[:24]
            existing = root / "state" / "projects" / "app-01"
            existing.mkdir(parents=True)
            (existing / ".project-id").write_text(project_id)
            options = dict(host="unknown", state_dir=root / "state", allocate=True)
            self.assertEqual(workspace_paths(project, **options)["projectId"], "app-01")
            legacy_project = root / "legacy"
            legacy_id = hashlib.sha256(str(legacy_project.resolve()).encode()).hexdigest()[:24]
            (root / "state" / "projects" / legacy_id).mkdir()
            self.assertEqual(workspace_paths(legacy_project, **options)["projectId"], legacy_id)

    def test_configure_persists_named_project(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            options = dict(runtime_dir=root / "runtime", state_dir=root / "state", save=True)
            first = configure(root / "todo-app", "codex", **options)
            self.assertEqual(first[1]["projectId"], "todo-app")
            self.assertEqual(configure(root / "todo-app", "codex", **options)[1]["projectId"], "todo-app")

    def test_local_publisher_accepts_named_project(self):
        publish = runpy.run_path(str(Path(__file__).resolve().parents[2] / "bug-reporter/scripts/local_table.py"))["publish"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            options = dict(runtime_dir=root / "runtime", state_dir=root / "state")
            configure(root / "todo-app", "codex", **options, save=True)
            run_id = str(uuid.uuid4())
            _, sources, _, snapshot = freeze_run(root / "todo-app", "codex", run_id, **options, suite="demo")
            snapshot.with_name("results.json").write_text('{"results": [{"caseId": "TC-1", "status": "passed"}]}')
            summary = dict.fromkeys(("status", "scope", "coverage", "p0", "counts", "cleanup", "limitations"), "test")
            summary.update(featureOverview="test", caseCount=0, executedCount=0, passedCount=0,
                           incompleteCases=[], executor="", executedAt="2026-11-05T00:00:00+00:00")
            result = publish(snapshot, {"schemaVersion": 1, "runId": run_id, "summary": summary, "bugs": []}, delivery_date="20261105", feature_name="test")
            self.assertEqual(Path(result["runTable"]).parent.parent, Path(sources["projectDir"]))



class ConcurrencyConfigTests(unittest.TestCase):
    def test_generation_concurrency_is_a_positive_integer(self):
        for validate in (project_settings, runtime_overrides):
            execution = {"generationConcurrency": 3}
            self.assertEqual(validate({"execution": execution})["execution"], execution)
            for value in (True, 0, -1, 1.5, "2", None):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    validate({"execution": {"generationConcurrency": value}})


class RunLifecycleTests(unittest.TestCase):
    def test_save_and_doctor_never_create_runs_or_sessions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            code, report = cli(root, "doctor", session="config-only-session")
            self.assertEqual(code, 0, report)
            self.assertIsNone(report["configWritten"])
            self.assertFalse((root / "runtime" / "argus-model.json").exists())
            self.assertFalse((root / "state").exists())
            code, report = cli(root, "doctor", "--overrides", '{"schemaVersion": 1}')
            self.assertEqual(report["reason"], "doctor is read-only; use save for overrides")
            code, report = cli(root, "save", session="config-only-session")
            self.assertEqual(code, 0, report)
            self.assertEqual(report, {"schemaVersion": 1, "status": "SAVED", "projectId": "project",
                                      "configWritten": str((root / "runtime" / "argus-model.json").resolve())})
            self.assertTrue((root / "runtime" / "argus-model.json").is_file())
            self.assertFalse((root / "state" / "projects" / "project" / "runs").exists())
            self.assertFalse((root / "state" / "projects" / "project" / ".sessions").exists())

    def test_new_run_auto_prunes_stale_empty_runs_and_sessions(self):
        import time
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            state_dir = root / "state"
            code, first = cli(root, "ensure-run", "--stage", "cases", session="old-session")
            self.assertEqual(code, 0, first)
            old_run_dir = Path(first["workspacePath"])
            proj_dir = old_run_dir.parents[3]
            old_ts = time.time() - 200 * 3600.0
            for target in [old_run_dir, *old_run_dir.iterdir(), *(proj_dir / ".sessions").iterdir()]:
                os.utime(target, (old_ts, old_ts))

            code, report = cli(root, "ensure-run", "--stage", "cases", session="new-session")
            self.assertEqual(code, 0, report)
            self.assertFalse(old_run_dir.exists())
            self.assertTrue(Path(report["workspacePath"]).exists())
            self.assertEqual(report["autoPruned"]["runs"], 1)
            self.assertEqual(report["autoPruned"]["sessions"], 1)


class AgentSlotsTests(unittest.TestCase):
    def test_codex_slots_from_config_else_observed_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text('model = "m"\n[agents]\nmax_concurrent_threads_per_session = 6\n', encoding="utf-8")
            records = inspect_config("codex", [path])
            self.assertEqual(host_agent_slots("codex", records), {"value": 6, "source": "config"})
            path.write_text('model = "m"\n', encoding="utf-8")
            self.assertEqual(host_agent_slots("codex", inspect_config("codex", [path]))["value"], 3)
        self.assertEqual(host_agent_slots("codex", []), {"value": 3, "source": "observed-default"})
        self.assertIsNone(host_agent_slots("pi", [])["value"])


class HostConfigSourceTests(unittest.TestCase):
    def test_agy_reads_settings_beside_its_runtime_dir(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runtime = root / "gemini" / "config"
            runtime.mkdir(parents=True)
            (root / "gemini" / "settings.json").write_text('{"model": "g1"}')
            code, report = cli(root, "doctor", host="agy", runtime_dir=runtime)
            self.assertEqual(code, 0, report)
            self.assertEqual([r["model"] for r in report["configuredSources"]], ["g1"])


class ModelCatalogTests(unittest.TestCase):
    CATALOG = {"schemaVersion": 1, "models": [{"id": "m1", "efforts": ["low", "high"]}, {"id": "m2", "efforts": ["low"]}]}

    def save(self, root, overrides, session=None):
        return configure(root / "project", "claude", root / "runtime", {"schemaVersion": 1, **overrides}, save=True,
                         state_dir=root / "state", model_catalog=self.CATALOG, session=session)

    def test_save_rejects_models_and_efforts_the_host_did_not_report(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "project").mkdir()
            for overrides, reason in [
                    ({"roles": {"script_generation": {"mode": "delegate", "model": "m9"}}}, "selected model was not discovered"),
                    ({"roles": {"script_generation": {"mode": "delegate", "model": "m2", "effort": "high"}}},
                     "selected effort is unsupported for this model"),
                    ({"defaultEffort": "xhigh"}, "default effort was not discovered"),
                    ({"defaultEffort": "high"}, "default effort is not verified for every assigned model")]:
                with self.assertRaisesRegex(ValueError, "^" + reason + "$"):
                    self.save(root, overrides)
            self.assertFalse((root / "runtime" / "argus-model.json").exists())
            self.save(root, {"defaultEffort": "high"}, session={"model": "m1"})
            saved = json.loads((root / "runtime" / "argus-model.json").read_text())
            self.assertEqual(saved["defaultEffort"], "high")


class CodexSessionTests(unittest.TestCase):
    THREAD = "0199a000-0000-7000-8000-000000000001"

    def rollout(self, root, *events):
        day = root / "runtime" / "sessions" / "2026" / "11" / "20"
        day.mkdir(parents=True, exist_ok=True)
        (day / f"rollout-2026-11-20T00-00-00-{self.THREAD}.jsonl").write_text(
            "\n".join(e if isinstance(e, str) else json.dumps(e) for e in events) + "\n")

    def test_doctor_reads_last_turn_context_of_the_verified_thread(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.rollout(root, {"type": "session_meta", "payload": {"id": self.THREAD}},
                         {"type": "turn_context", "payload": {"model": "gpt-a", "effort": "low"}}, "{truncated",
                         {"type": "turn_context", "payload": {"model": "gpt-b", "effort": "high"}})
            code, report = cli(root, "doctor", session=self.THREAD)
            self.assertEqual(code, 0, report)
            session = report["sessionEffective"]
            self.assertEqual((session["model"], session["effort"], session["source"]),
                             ("gpt-b", "high", "codex-last-recorded-turn-context"))
            code, report = cli(root, "doctor", "--session-effort", "medium", session=self.THREAD)
            self.assertEqual(report["sessionEffective"]["sources"],
                             {"model": "codex-last-recorded-turn-context", "effort": "caller-supplied-session-metadata"})

    def test_unverified_rollout_is_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.rollout(root, {"type": "session_meta", "payload": {"id": "someone-else"}},
                         {"type": "turn_context", "payload": {"model": "gpt-b", "effort": "high"}})
            code, report = cli(root, "doctor", session=self.THREAD)
            self.assertEqual((report["sessionEffective"]["model"], report["sessionEffective"]["sources"]), ("unknown", {}))


class MappingMarkdownTests(unittest.TestCase):
    def run_markdown(self, root, command, *extra, host="cursor"):
        result = subprocess.run(
            [sys.executable, "-B", SCRIPT, command, "--host", host,
             "--project", str(root / "project"), "--runtime-dir", str(root / "runtime"),
             "--state-dir", str(root / "state"), "--format", "markdown", *extra],
            capture_output=True, text=True,
        )
        return result.returncode, result.stdout

    def test_all_default_roles_collapse_to_summary_without_table(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            code, out = self.run_markdown(root, "doctor")
            self.assertEqual(code, 0, out)
            self.assertIn("辅助模型（全部默认，共 5 项）", out)
            self.assertIn("`unknown`", out)
            self.assertIn("--verbose", out)
            self.assertNotIn("| --- |", out)

    def test_unknown_session_with_catalog_stays_collapsed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            catalog = root / "catalog.json"
            catalog.write_text(json.dumps({
                "schemaVersion": 1,
                "models": [{"id": "gpt-5", "provider": "openai", "efforts": ["low", "high"],
                            "modes": ["delegate"], "capabilities": ["image-input"]}],
            }))
            code, out = self.run_markdown(root, "doctor", "--model-catalog", str(catalog))
            self.assertEqual(code, 0, out)
            self.assertIn("辅助模型（全部默认，共 5 项）", out)
            self.assertIn("gpt-5", out)
            self.assertNotIn("| --- |", out)

    def test_role_override_and_conflict_render_three_column_table(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            catalog = root / "catalog.json"
            catalog.write_text(json.dumps({
                "schemaVersion": 1,
                "models": [
                    {"id": "gpt-5", "provider": "openai", "efforts": ["low", "high"],
                     "modes": ["delegate"], "capabilities": []},
                ],
            }))
            overrides = json.dumps({
                "schemaVersion": 1,
                "roles": {
                    "script_generation": {"mode": "delegate", "model": "gpt-5", "effort": "high"},
                },
            })
            code, out = self.run_markdown(
                root, "save", "--overrides", overrides, "--model-catalog", str(catalog),
                "--session-model", "gpt-5", "--session-effort", "high",
            )
            self.assertEqual(code, 0, out)
            self.assertIn("| 分工 | 使用模型 / 思考深度 | 状态 |", out)
            self.assertIn("自动化脚本生成", out)
            self.assertIn("已单独指定", out)
            self.assertIn("截图视觉检查", out)
            self.assertIn("不支持图片", out)
            self.assertIn("其余 3 项分工默认跟随当前对话", out)

    def test_unsupported_model_and_effort_render_reselect_warning(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runtime = root / "runtime"
            runtime.mkdir(parents=True)
            (runtime / "argus-model.json").write_text(json.dumps({
                "schemaVersion": 1,
                "defaultEffort": "high",
                "roles": {
                    "case_review": {"mode": "delegate", "model": "retired-model", "effort": "high"},
                    "db_assertion": {"mode": "delegate", "model": "gpt-5", "effort": "xhigh"},
                },
            }))
            catalog = root / "catalog.json"
            catalog.write_text(json.dumps({
                "schemaVersion": 1,
                "models": [
                    {"id": "gpt-5", "provider": "openai", "efforts": ["low", "high"],
                     "modes": ["delegate"], "capabilities": ["image-input"]},
                ],
            }))
            code, out = self.run_markdown(
                root, "doctor", "--model-catalog", str(catalog),
                "--session-model", "gpt-5", "--session-effort", "high",
            )
            self.assertEqual(code, 0, out)
            self.assertIn("需重选（模型不可用）", out)
            self.assertIn("需重选（强度不支持）", out)
            self.assertIn("其余 3 项分工默认跟随当前对话", out)

    def test_verbose_flag_renders_full_eight_column_table(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            code, out = self.run_markdown(root, "doctor", "--verbose")
            self.assertEqual(code, 0, out)
            self.assertIn("| 角色 | 职责 | 配置模型 | 解析后的目标模型 | 推理强度（配置 → 解析） | 执行方式 | 来源 | 待处理 |", out)
            for role in ("case_review", "page_exploration", "script_generation", "db_assertion", "vision"):
                self.assertIn(f"| {role} |", out)


if __name__ == "__main__":
    unittest.main()
