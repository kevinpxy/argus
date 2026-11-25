import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from config_schema import ConfigError, ROLE_PURPOSES, agent_settings, initial_config, runtime_overrides
from discovery import model_mapping
from ensure_run import INHERIT_ROLES, SETTINGS
from workspace import configure


class AgentRoleTests(unittest.TestCase):
    def test_defaults_discovery_and_single_question_share_task_roles(self):
        expected = {"case_review": "独立用例评审", "page_exploration": "页面探针与地图",
                    "script_generation": "自动化脚本生成", "db_assertion": "数据库断言核验",
                    "vision": "截图视觉检查"}
        self.assertEqual(list(ROLE_PURPOSES.items()), list(expected.items()))
        config = initial_config()
        self.assertEqual(config["roles"], INHERIT_ROLES)
        self.assertEqual(list(config["roles"]), list(expected))
        for role, binding in config["roles"].items():
            self.assertEqual(binding["mode"], "delegate")
            self.assertEqual(binding["model"], "inherit-parent")
            self.assertEqual(binding.get("requires", []), ["image-input"] if role == "vision" else [])
        rows = model_mapping(config, {"model": "host-model", "effort": "high"})
        self.assertEqual([(row["role"], row["purpose"]) for row in rows], list(expected.items()))
        self.assertTrue(all(row["resolvedModel"] == "host-model" for row in rows))
        questions = [setting for setting in SETTINGS if setting["id"] == "model_mapping"]
        self.assertEqual(len(questions), 1)
        inherit = questions[0]["options"][0]
        self.assertEqual(inherit["patch"]["roles"], config["roles"])
        for purpose in expected.values():
            self.assertIn(purpose, inherit["description"])

    def test_saved_legacy_roles_migrate_without_overwriting_explicit_roles(self):
        binding = lambda model: {"mode": "delegate", "model": model, "effort": "high"}
        saved = {"schemaVersion": 1, "defaultEffort": "low", "roles": {
            "generation": binding("generated"), "reasoning": binding("reasoned"),
            "exploration": binding("explored"), "bug_analysis": {"mode": "api"},
            "case_generation": binding("removed-writer"), "code_exploration": binding("removed-explorer"),
            "script_generation": binding("explicit"), "vision": binding("visual")},
            "execution": {"workers": 2},
            "projects": {"app": {"schemaVersion": 1, "caseFormat": "csv"}}}
        original = copy.deepcopy(saved)
        migrated = agent_settings(saved)
        self.assertEqual(saved, original)
        self.assertEqual(migrated["roles"], {
            "script_generation": binding("explicit"),
            "case_review": binding("reasoned"), "db_assertion": binding("reasoned"),
            "page_exploration": binding("explored"),
            "vision": binding("visual")})
        for key in ("defaultEffort", "execution", "projects"):
            self.assertEqual(migrated[key], saved[key])

    def test_legacy_settings_are_only_persisted_on_save_and_new_binding_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            runtime = root / "runtime"
            runtime.mkdir()
            path = runtime / "argus-model.json"
            path.write_text(json.dumps({"schemaVersion": 1, "roles": {
                "generation": {"mode": "delegate", "model": "legacy-model"},
                "case_generation": {"mode": "delegate", "model": "removed-writer"},
                "code_exploration": {"mode": "delegate", "model": "removed-explorer"}},
                "projects": {"app": {"schemaVersion": 1, "caseFormat": "csv"},
                             "other": {"schemaVersion": 1, "caseFormat": "xmind"}}}))
            original = path.read_bytes()
            options = dict(runtime_dir=runtime, state_dir=root / "state")
            preview = configure(root / "app", "codex", **options)[0]
            self.assertEqual(preview["roles"]["script_generation"]["model"], "legacy-model")
            self.assertEqual(path.read_bytes(), original)
            configure(root / "app", "codex", **options, save=True, overrides={
                "schemaVersion": 1, "roles": {
                    "case_review": {"mode": "delegate", "model": "new-model"}}})
            saved = json.loads(path.read_text())
            self.assertEqual(saved["roles"]["case_review"]["model"], "new-model")
            self.assertEqual(saved["roles"]["script_generation"]["model"], "legacy-model")
            self.assertTrue({"generation", "case_generation", "code_exploration"}.isdisjoint(saved["roles"]))
            self.assertEqual(saved["projects"]["app"]["caseFormat"], "csv")
            self.assertEqual(saved["projects"]["other"]["caseFormat"], "xmind")

    def test_new_overrides_reject_every_retired_role(self):
        for role in ("reasoning", "generation", "exploration", "bug_analysis", "case_generation", "code_exploration"):
            with self.subTest(role=role), self.assertRaisesRegex(ConfigError, "invalid role binding"):
                runtime_overrides({"schemaVersion": 1, "roles": {
                    role: {"mode": "delegate", "model": "inherit-parent"}}})


if __name__ == "__main__":
    unittest.main()
