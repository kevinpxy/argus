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

from config_schema import load_override, project_settings, runtime_overrides
from discovery import host_agent_slots, inspect_config
from workspace import configure, workspace_paths


class RunIdTests(unittest.TestCase):
    def test_generated_ids_are_unique_with_concurrent_runs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "项目 name"
            project.mkdir()
            options = dict(runtime_dir=root / "runtime", state_dir=root / "state", initialize=True)
            with ThreadPoolExecutor(max_workers=4) as executor:
                runs = list(executor.map(lambda _: configure(project, "codex", **options), range(4)))
            self.assertEqual(len({run[4] for run in runs}), 4)
            self.assertTrue(all(uuid.UUID(run[4]).version == 4 for run in runs))
            self.assertEqual({run[1]["projectId"] for run in runs}, {"项目-name"})
            self.assertTrue(all(run[3].is_file() for run in runs))
            self.assertEqual(configure(project, "codex", run_id=runs[0][4], **options)[4], runs[0][4])

    def test_cli_reuses_session_run_and_preserves_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = {**os.environ, "CODEX_THREAD_ID": "test-session"}
            command = [sys.executable, str(Path(__file__).with_name("host_config.py")), "--host", "codex", "--project", str(root / "project"), "--runtime-dir", str(root / "runtime"), "--state-dir", str(root / "state")]
            first = subprocess.run([*command, "--init"], env=env, capture_output=True, text=True)
            self.assertEqual(first.returncode, 0, first.stdout)
            report = json.loads(first.stdout)
            snapshot = Path(report["runConfigPath"])
            before = snapshot.read_bytes()
            second = subprocess.run([*command, "--run-id", str(uuid.uuid4())], env=env, capture_output=True, text=True)
            self.assertEqual(second.returncode, 0, second.stdout)
            self.assertEqual(json.loads(second.stdout)["runId"], report["runId"])
            self.assertTrue(json.loads(second.stdout)["sessionRunReused"])
            self.assertEqual(snapshot.read_bytes(), before)
            self.assertEqual(len(list(snapshot.parent.parent.iterdir())), 1)
            changed = subprocess.run([*command, "--init", "--overrides", json.dumps({"schemaVersion": 1, "defaultEffort": "high"})], env=env, capture_output=True, text=True)
            self.assertNotEqual(changed.returncode, 0)
            self.assertIn("config change route", changed.stdout)
            failed = subprocess.run([*command, "--init", "--new-task", "--overrides", json.dumps({"schemaVersion": 1, "defaultEffort": 123})], env=env, capture_output=True, text=True)
            self.assertNotEqual(failed.returncode, 0)
            resumed = subprocess.run([*command, "--init"], env=env, capture_output=True, text=True)
            self.assertEqual(json.loads(resumed.stdout)["runId"], report["runId"])
            self.assertEqual(snapshot.read_bytes(), before)
            new = subprocess.run([*command, "--init", "--new-task"], env=env, capture_output=True, text=True)
            self.assertEqual(new.returncode, 0, new.stdout)
            self.assertNotEqual(json.loads(new.stdout)["runId"], report["runId"])

    def test_missing_existing_snapshot_is_not_recreated(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = {**os.environ, "CODEX_THREAD_ID": "missing-snapshot"}
            command = [sys.executable, str(Path(__file__).with_name("host_config.py")), "--host", "codex", "--project", str(root / "project"), "--runtime-dir", str(root / "runtime"), "--state-dir", str(root / "state"), "--init"]
            first = subprocess.run(command, env=env, capture_output=True, text=True)
            self.assertEqual(first.returncode, 0, first.stdout)
            snapshot = Path(json.loads(first.stdout)["runConfigPath"])
            (snapshot.parent / "manifest.json").write_text("{}")
            snapshot.unlink()
            retried = subprocess.run(command, env=env, capture_output=True, text=True)
            self.assertNotEqual(retried.returncode, 0)
            self.assertIn("snapshot is missing", retried.stdout)
            self.assertFalse(snapshot.exists())

    def test_parallel_cli_calls_share_session_run(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = {**os.environ, "CODEX_THREAD_ID": "concurrent-session"}
            command = [sys.executable, str(Path(__file__).with_name("host_config.py")), "--host", "codex", "--project", str(root / "project"), "--runtime-dir", str(root / "runtime"), "--state-dir", str(root / "state"), "--init"]
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(lambda _: subprocess.run(command, env=env, capture_output=True, text=True), range(4)))
            self.assertTrue(all(result.returncode == 0 for result in results), [r.stdout for r in results])
            reports = [json.loads(result.stdout) for result in results]
            self.assertEqual(len({report["runId"] for report in reports}), 1)
            self.assertEqual(sum(not report["sessionRunReused"] for report in reports), 1)

    def test_same_name_projects_and_legacy_reuse(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first, second = root / "a" / "app", root / "b" / "app"
            first.mkdir(parents=True)
            second.mkdir(parents=True)
            options = dict(runtime_dir=root / "runtime", state_dir=root / "state", initialize=True)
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
            expected, sources, config_path, old_snapshot, _ = configure(
                root / "project", "codex", **options, initialize=True,
                overrides={"schemaVersion": 1, "execution": {"requireHumanCaseReview": False}},
                project_overrides={"schemaVersion": 1, "delivery": {"mode": "local"},
                                   "bugPublisher": {"method": "local", "localFormat": "csv"}})
            project_dir = Path(sources["projectDir"])
            private_files = [project_dir / name for name in ("web-private.json", "mysql-private.json")]
            for path in private_files:
                path.write_text(json.dumps({"password": "private-test-secret"}))
                path.chmod(0o600)
            protected = [config_path, old_snapshot, *private_files]
            before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in protected}
            command = [sys.executable, "-B", str(Path(__file__).with_name("host_config.py")),
                       "--host", "codex", "--project", str(root / "new-chat-directory"),
                       "--runtime-dir", str(root / "runtime"), "--state-dir", str(root / "state"),
                       "--project-id", sources["projectId"]]
            snapshots = []
            for _ in range(2):
                run_id = str(uuid.uuid4())
                result = subprocess.run([*command, "--run-id", run_id, "--new-task"], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                report = json.loads(result.stdout)
                self.assertIsNone(report["configWritten"])
                self.assertEqual(report["projectId"], sources["projectId"])
                self.assertEqual(report["integrationStatus"], "NOT_VERIFIED")
                snapshot = Path(report["runConfigPath"])
                data = json.loads(snapshot.read_text())
                self.assertEqual(data["config"], expected)
                self.assertEqual(data["runId"], run_id)
                self.assertEqual(snapshot.parent.parent, project_dir / "runs")
                self.assertEqual(list(snapshot.parent.iterdir()), [snapshot])
                self.assertNotIn("private-test-secret", snapshot.read_text() + result.stdout)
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
            configure(project, "codex", **options, initialize=True)
            _, _, config_path, snapshot, _ = configure(project, "codex", **options, run_id="new-run")
            before = snapshot.read_bytes(), config_path.read_bytes()
            with self.assertRaises(FileExistsError):
                configure(project, "codex", **options, run_id="new-run", overrides={
                    "schemaVersion": 1, "execution": {"requireHumanCaseReview": False}})
            self.assertEqual((snapshot.read_bytes(), config_path.read_bytes()), before)

    def test_cli_accepts_confirmed_inline_overrides_and_freezes_them(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            command = [sys.executable, str(Path(__file__).with_name("host_config.py")),
                       "--host", "codex", "--project", str(project), "--runtime-dir", str(root / "runtime"),
                       "--state-dir", str(root / "state"), "--init",
                       "--overrides", json.dumps({"schemaVersion": 1, "execution": {"requireHumanCaseReview": True}}),
                       "--project-overrides", json.dumps({"schemaVersion": 1, "delivery": {"mode": "local"},
                           "bugPublisher": {"method": "local", "localFormat": "csv"}})]
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout)
            report = json.loads(result.stdout)
            snapshot = json.loads(Path(report["runConfigPath"]).read_text())
            self.assertEqual(report["runConfigHash"], hashlib.sha256(Path(report["runConfigPath"]).read_bytes()).hexdigest())
            self.assertEqual(snapshot["config"]["delivery"]["mode"], "local")
            self.assertTrue(snapshot["config"]["execution"]["requireHumanCaseReview"])
            self.assertEqual(list((root / "state").rglob("*.csv")), [])
            self.assertEqual(list((root / "state").rglob("*.xlsx")), [])

    def test_file_override_remains_supported(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "override.json"
            data = {"schemaVersion": 1, "execution": {"webAssistant": "none"}}
            path.write_text(json.dumps(data))
            self.assertEqual(load_override(str(path)), data)

    def test_rejects_mistyped_delivery_keys(self):
        with self.assertRaises(ValueError):
            project_settings({"schemaVersion": 1, "delivery": {"channel": "local", "format": "csv"}})


class SetupArtifactTests(unittest.TestCase):
    def test_initialization_does_not_create_or_change_tables(self):
        for mode, publisher in (("local", {"method": "local", "localFormat": "csv"}),
                                ("local", {"method": "local", "localFormat": "xlsx"}),
                                ("online", {"method": "auto"})):
            with self.subTest(mode=mode, publisher=publisher), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                project = root / "project"
                project.mkdir()
                state = root / "state"
                existing = state / "projects" / "existing" / "tables" / "bugs.csv"
                existing.parent.mkdir(parents=True)
                existing.write_text("historical data\n")
                before = {p.relative_to(state): p.read_bytes() for p in state.rglob("*") if p.is_file()}
                configure(project, "codex", runtime_dir=root / "runtime", state_dir=state,
                          initialize=True, project_overrides={"schemaVersion": 1,
                          "delivery": {"mode": mode}, "bugPublisher": publisher})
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

            def run(run_id, **options):
                return configure(project, "codex", runtime_dir=runtime,
                                 state_dir=root / "state", run_id=run_id, **options)

            config, _, _, snapshot, _ = run("default")
            self.assertIs(config["execution"]["requireHumanCaseReview"], True)
            original_snapshot = snapshot.read_bytes()
            config, _, _, _, _ = run("disabled", initialize=True, overrides={
                "schemaVersion": 1, "execution": {"requireHumanCaseReview": False}
            })
            self.assertIs(config["execution"]["requireHumanCaseReview"], False)
            self.assertEqual(config["execution"]["workers"], 3)
            self.assertIs(run("persisted")[0]["execution"]["requireHumanCaseReview"], False)
            self.assertEqual(snapshot.read_bytes(), original_snapshot)
            config, _, _, _, _ = run("enabled", overrides={
                "schemaVersion": 1, "execution": {"requireHumanCaseReview": True}
            })
            self.assertIs(config["execution"]["requireHumanCaseReview"], True)
            self.assertIs(run("still-disabled")[0]["execution"]["requireHumanCaseReview"], False)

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

    def test_switch_rejects_non_booleans(self):
        for validate in (project_settings, runtime_overrides):
            for value in ("false", "true", 0, 1, None, [], {}):
                with self.subTest(validator=validate.__name__, value=value):
                    with self.assertRaisesRegex(ValueError, "must be a boolean"):
                        validate({"schemaVersion": 1, "execution": {
                            "requireHumanCaseReview": value}})





class WebAssistantConfigTests(unittest.TestCase):
    def test_values_and_invalid_inputs(self):
        for validate in (project_settings, runtime_overrides):
            for value in ("none", "ego"):
                data = {"schemaVersion": 1, "execution": {"webAssistant": value}}
                self.assertEqual(validate(data)["execution"]["webAssistant"], value)
            for value in (True, None, [], {}, "chrome", ""):
                with self.assertRaises(ValueError):
                    validate({"schemaVersion": 1, "execution": {"webAssistant": value}})

    def test_persist_and_freeze(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            options = dict(runtime_dir=root / "runtime", state_dir=root / "state")
            config, _, _, snapshot, _ = configure(project, "codex", **options,
                initialize=True, run_id="ego", project_overrides={
                    "schemaVersion": 1, "execution": {"webAssistant": "ego"}})
            self.assertEqual(config["execution"]["webAssistant"], "ego")
            frozen = snapshot.read_bytes()
            self.assertEqual(configure(project, "codex", **options)[0]["execution"]["webAssistant"], "ego")
            changed = configure(project, "codex", **options, run_id="none", overrides={
                "schemaVersion": 1, "execution": {"webAssistant": "none"}})[0]
            self.assertEqual(changed["execution"]["webAssistant"], "none")
            self.assertEqual(snapshot.read_bytes(), frozen)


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
            options = dict(runtime_dir=root / "runtime", state_dir=root / "state", initialize=True)
            first = configure(root / "todo-app", "codex", **options)
            self.assertEqual(first[1]["projectId"], "todo-app")
            self.assertEqual(configure(root / "todo-app", "codex", **options)[1]["projectId"], "todo-app")

    def test_local_publisher_accepts_named_project(self):
        publish = runpy.run_path(str(Path(__file__).resolve().parents[2] / "bug-reporter/scripts/local_table.py"))["publish"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _, sources, _, snapshot, run_id = configure(root / "todo-app", "codex", runtime_dir=root / "runtime",
                state_dir=root / "state", initialize=True, project_overrides={"schemaVersion": 1,
                    "delivery": {"mode": "local"}, "bugPublisher": {"method": "local"}})
            summary = dict.fromkeys(("status", "scope", "coverage", "p0", "counts", "cleanup", "limitations"), "test")
            summary.update(featureOverview="test", caseCount=0, executedCount=0, passedCount=0,
                           incompleteCases=[], executor="", executedAt="2026-11-05T00:00:00+00:00")
            result = publish(snapshot, {"schemaVersion": 1, "runId": run_id, "summary": summary, "bugs": []}, delivery_date="20261105", feature_name="test")
            self.assertEqual(Path(result["runTable"]).parent.parent, Path(sources["projectDir"]))



class ConcurrencyConfigTests(unittest.TestCase):
    def test_independent_limits_and_legacy_workers(self):
        for validate in (project_settings, runtime_overrides):
            execution = {"generationConcurrency": 3, "executionConcurrency": 1, "workers": 2}
            self.assertEqual(validate({"execution": execution})["execution"], execution)
            for key in ("generationConcurrency", "executionConcurrency"):
                for value in (True, 0, -1, 1.5, "2", None):
                    with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                        validate({"execution": {key: value}})


class ParallelConfigTests(unittest.TestCase):
    def test_parallel_settings_validation(self):
        for validator in (project_settings, runtime_overrides):
            for field, value in [('parallelEnabled', 'true'), ('parallelEnabled', 1),
                                 ('maxConcurrency', 0), ('maxConcurrency', True), ('workers', -1)]:
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    validator({'schemaVersion': 1, 'execution': {field: value}})
            good = {'schemaVersion': 1, 'execution': {'parallelEnabled': True, 'maxConcurrency': 3}}
            self.assertEqual(validator(good)['execution'], good['execution'])

    def test_no_implicit_workers_and_override_precedence(self):
        from config_schema import initial_config
        self.assertNotIn('workers', initial_config()['execution'])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / 'project'
            project.mkdir()
            result = configure(project, 'codex', runtime_dir=root / 'runtime', state_dir=root / 'state',
                run_id='parallel', overrides={'schemaVersion': 1, 'execution': {'parallelEnabled': False}},
                project_overrides={'schemaVersion': 1, 'execution': {'parallelEnabled': True, 'maxConcurrency': 3}})
            self.assertFalse(result[0]['execution']['parallelEnabled'])
            self.assertEqual(result[0]['execution']['maxConcurrency'], 3)

    def test_config_only_saves_settings_without_creating_run_or_session(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            env = {**os.environ, "CODEX_THREAD_ID": "config-only-session"}
            command = [
                sys.executable,
                str(Path(__file__).with_name("host_config.py")),
                "--host", "codex",
                "--project", str(project),
                "--runtime-dir", str(root / "runtime"),
                "--state-dir", str(root / "state"),
                "--init",
                "--config-only",
            ]
            res = subprocess.run(command, env=env, capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stdout)
            report = json.loads(res.stdout)
            self.assertIsNone(report["runId"])
            self.assertIsNone(report["runConfigPath"])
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
            base_cmd = [
                sys.executable,
                str(Path(__file__).with_name("host_config.py")),
                "--host", "codex",
                "--project", str(project),
                "--runtime-dir", str(root / "runtime"),
                "--state-dir", str(state_dir),
            ]
            first = subprocess.run([*base_cmd, "--init"], env={**os.environ, "CODEX_THREAD_ID": "old-session"}, capture_output=True, text=True)
            self.assertEqual(first.returncode, 0, first.stdout)
            old_run_dir = Path(json.loads(first.stdout)["workspacePath"])
            proj_dir = old_run_dir.parent.parent
            old_ts = time.time() - 200 * 3600.0
            for target in [old_run_dir, old_run_dir / "argus-model.json", * (proj_dir / ".sessions").iterdir()]:
                os.utime(target, (old_ts, old_ts))

            second = subprocess.run([*base_cmd, "--run-id", str(uuid.uuid4())], env={**os.environ, "CODEX_THREAD_ID": "new-session"}, capture_output=True, text=True)
            self.assertEqual(second.returncode, 0, second.stdout)
            report = json.loads(second.stdout)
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


if __name__ == "__main__":
    unittest.main()
