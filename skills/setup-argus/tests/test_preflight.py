import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = str(Path(__file__).resolve().parents[1] / "scripts" / "host_config.py")


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.project = self.root / "app"
        self.project.mkdir()
        self.runtime_dir = self.root / "runtime"
        self.state_dir = self.root / "state"

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        cmd = [sys.executable, SCRIPT, *args, "--host", "claude", "--project", str(self.project),
               "--runtime-dir", str(self.runtime_dir), "--state-dir", str(self.state_dir)]
        res = subprocess.run(cmd, capture_output=True, text=True)
        return res.returncode, json.loads(res.stdout)

    def test_preflight_is_read_only_and_prefers_ask_user_for_lightweight_cases_stage(self):
        code, report = self.run_cli("preflight", "--stage", "cases")
        self.assertEqual(code, 0, report)
        self.assertEqual(report["status"], "NEEDS_INPUT")
        self.assertEqual(report["recommendedAction"]["mode"], "ask-user")
        self.assertEqual(report["settings"]["allMissingIds"], ["model_mapping", "case_format"])
        self.assertFalse(self.runtime_dir.exists())
        self.assertFalse(self.state_dir.exists())

    def test_preflight_recommends_web_form_for_execute_web_with_missing_private_file(self):
        code, report = self.run_cli("preflight", "--stage", "execute", "--platform", "web",
                                    "--detected-channels", "")
        self.assertEqual(code, 0, report)
        self.assertEqual(report["status"], "NEEDS_INPUT")
        self.assertEqual(report["recommendedAction"]["mode"], "web-form")
        self.assertGreaterEqual(report["summary"]["missingSettingsCount"], 3)
        self.assertEqual(report["summary"]["incompletePrivateFilesCount"], 1)
        self.assertEqual(report["detectedCapabilities"]["onlineBugChannels"], [])
        self.assertIn("web-form", report["recommendedAction"]["webFormCommand"])
        self.assertIn("wizard", report["recommendedAction"]["wizardCommand"])
        self.assertNotIn("--project-id", report["recommendedAction"]["webFormCommand"])
        self.assertNotIn("--project-id", report["recommendedAction"]["wizardCommand"])
        self.assertFalse(self.state_dir.exists())

    def test_preflight_web_form_command_loads_state_on_unallocated_project(self):
        import shlex
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
        import config_ui

        code, report = self.run_cli("preflight", "--stage", "execute", "--platform", "web",
                                    "--detected-channels", "")
        self.assertEqual(code, 0, report)
        self.assertFalse(self.state_dir.exists())

        tokens = shlex.split(report["recommendedAction"]["webFormCommand"])
        cli_args = tokens[2:]
        p = config_ui.argparse.ArgumentParser()
        p.add_argument("mode")
        p.add_argument("--host")
        p.add_argument("--project", type=Path)
        p.add_argument("--stage")
        p.add_argument("--platform")
        p.add_argument("--project-id")
        p.add_argument("--runtime-dir", type=Path)
        p.add_argument("--state-dir", type=Path)
        p.add_argument("--skills", default="")
        parsed = p.parse_args(cli_args)
        skills = tuple(s.strip() for s in parsed.skills.split(",") if s.strip())

        app = config_ui.WebFormApp(
            parsed.project, parsed.host, parsed.stage, parsed.platform,
            parsed.runtime_dir, parsed.state_dir, parsed.project_id, skills,
        )
        status, _, body, _ = app.handle("GET", f"/api/state?token={app.token}", {})
        self.assertEqual(status, 200, body.decode("utf-8"))
        state = json.loads(body.decode("utf-8"))
        self.assertEqual(state["projectId"], report["projectId"])
        self.assertTrue(state["sections"]["web"])

    def test_preflight_reports_performance_and_security_private_authorizations(self):
        code, report = self.run_cli("preflight", "--stage", "execute", "--platform", "api",
                                    "--skills", "performance,security")
        self.assertEqual(code, 0, report)
        files = {f["file"]: f for f in report["privateFiles"]}
        self.assertIn("performance-private.json", files)
        self.assertIn("nonProductionConfirmed", files["performance-private.json"]["missingFields"])
        self.assertIn("security-private.json", files)
        self.assertIn("allowedHosts", files["security-private.json"]["missingFields"])
        self.assertEqual(report["recommendedAction"]["mode"], "web-form")

    def test_preflight_returns_ready_when_settings_and_private_files_are_complete(self):
        code, _ = self.run_cli("ensure-run", "--stage", "cases", "--config-only",
                               "--answers", '{"model_mapping": "inherit", "case_format": "xlsx"}')
        self.assertEqual(code, 0)
        code, report = self.run_cli("preflight", "--stage", "cases")
        self.assertEqual((code, report["status"]), (0, "READY"))
        self.assertEqual(report["recommendedAction"]["mode"], "ready")
        self.assertIn("--project-id", report["configUi"]["webFormCommand"])


if __name__ == "__main__":
    unittest.main()
