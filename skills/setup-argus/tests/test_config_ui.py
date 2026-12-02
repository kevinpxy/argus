import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import config_ui
from workspace import workspace_paths


class ConfigUiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.project = self.root / "app"
        self.project.mkdir()
        (self.project / ".git").mkdir()
        self.runtime_dir = self.root / "runtime"
        self.state_dir = self.root / "state"
        self.project_dir = workspace_paths(
            self.project, "claude", self.runtime_dir, self.state_dir, allocate=True
        )["projectDir"]

    def tearDown(self):
        self.tmp.cleanup()

    def test_web_form_csrf_security_password_preservation_and_0600_save(self):
        web_file = self.project_dir / "web-private.json"
        web_file.write_text(json.dumps({
            "baseUrl": "https://old.example",
            "accounts": {"default": {"username": "alice", "password": "SUPER_SECRET_PASSWORD"}},
            "accountPools": {"admin": {"": [{"username": "pool1", "password": "p1"}]}},
        }))
        web_file.chmod(0o600)

        app = config_ui.WebFormApp(
            self.project, "claude", "execute", "web",
            self.runtime_dir, self.state_dir, skills=("web", "performance", "security"),
            available_channels=["wecom_cli"], port=43210,
        )
        token = app.token
        base = "http://127.0.0.1:43210"

        code, _, _, _ = app.handle("GET", "/api/state", {})
        self.assertEqual(code, 403)
        code, _, _, _ = app.handle("GET", "/api/state?token=wrong", {})
        self.assertEqual(code, 403)

        code, headers, html_bytes, _ = app.handle("GET", f"/?token={token}", {})
        self.assertEqual(code, 200)
        self.assertEqual(headers.get("X-Frame-Options"), "DENY")
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        self.assertIn("Argus 本机配置", html_bytes.decode("utf-8"))

        code, _, state_bytes, _ = app.handle("GET", f"/api/state?token={token}", {})
        self.assertEqual(code, 200)
        body = state_bytes.decode("utf-8")
        self.assertNotIn("SUPER_SECRET_PASSWORD", body)
        state = json.loads(body)
        self.assertTrue(state["privateData"]["web"]["accounts"]["default"]["hasPassword"])
        self.assertEqual(state["detectedChannels"], ["wecom_cli"])

        code, _, _, _ = app.handle(
            "POST", f"/api/save?token={token}",
            {"Origin": "https://evil.example"}, b"{}",
        )
        self.assertEqual(code, 403)

        bad_payload = json.dumps({"privateData": {"web": {"baseUrl": "https://user:pass@bad.example", "accounts": {}}}}).encode()
        bad_code, _, bad_bytes, _ = app.handle(
            "POST", f"/api/save?token={token}",
            {"Origin": base}, bad_payload,
        )
        self.assertEqual(bad_code, 400)
        self.assertIn("baseUrl", bad_bytes.decode("utf-8"))

        payload = {
            "prefs": {
                "viewInProject": True,
                "caseFormat": "xmind",
                "requireHumanCaseReview": True,
                "parallelEnabled": False,
                "modelMode": "inherit",
                "deliveryMode": "local",
                "localFormat": "xlsx",
            },
            "privateData": {
                "web": {
                    "baseUrl": "https://staging.example",
                    "allowedHosts": ["sso.example"],
                    "accounts": {
                        "default": {"username": "alice", "password": "", "keepExistingPassword": True},
                        "admin": {"username": "bob", "password": "NEW_ADMIN_SECRET", "keepExistingPassword": False},
                    },
                },
                "performance": {
                    "targetHost": "https://perf.example",
                    "nonProductionConfirmed": True,
                    "maxVUs": 20,
                    "maxDuration": "120s",
                    "window": "2026-12-02 14:00-16:00 +08:00",
                },
                "security": {
                    "allowedHosts": ["staging.example"],
                    "excludePaths": ["/logout"],
                    "scanMode": "passive",
                    "activeScanAuthorized": False,
                    "validWindow": "2026-12-02 14:00-16:00 +08:00",
                    "maxRequestsPerSecond": 5,
                },
            },
        }
        code, _, saved_bytes, shutdown = app.handle(
            "POST", f"/api/save?token={token}",
            {"Origin": base, "X-Argus-Token": token},
            json.dumps(payload).encode("utf-8"),
        )
        self.assertEqual(code, 200, saved_bytes.decode("utf-8"))
        self.assertTrue(shutdown)
        self.assertTrue(app.done.is_set())
        saved_body = saved_bytes.decode("utf-8")
        self.assertNotIn("SUPER_SECRET_PASSWORD", saved_body)
        self.assertNotIn("NEW_ADMIN_SECRET", saved_body)
        self.assertEqual(app.receipt["status"], "SAVED")

        saved_web = json.loads(web_file.read_text())
        self.assertEqual(web_file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(saved_web["baseUrl"], "https://staging.example")
        self.assertEqual(saved_web["accounts"]["default"]["password"], "SUPER_SECRET_PASSWORD")
        self.assertEqual(saved_web["accounts"]["admin"]["password"], "NEW_ADMIN_SECRET")
        self.assertIn("accountPools", saved_web)
        self.assertEqual((self.project_dir / "performance-private.json").stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.project_dir / "security-private.json").stat().st_mode & 0o777, 0o600)
        saved_cfg = json.loads((self.runtime_dir / "argus-model.json").read_text())
        self.assertEqual(saved_cfg["projects"]["app"]["caseFormat"], "xmind")

    def test_web_form_cancel_sets_cancelled_receipt_and_shutdown(self):
        app = config_ui.WebFormApp(
            self.project, "claude", "cases", None,
            self.runtime_dir, self.state_dir, port=43211,
        )
        code, _, _, shutdown = app.handle(
            "POST", f"/api/cancel?token={app.token}",
            {"Origin": "http://127.0.0.1:43211"}, b"{}",
        )
        self.assertEqual((code, shutdown, app.receipt["status"]), (200, True, "CANCELLED"))

    def test_apply_submission_preserves_extra_fields_and_validates_online_bug_urls(self):
        with self.assertRaises(config_ui.ConfigError):
            config_ui.apply_submission(
                self.project, "claude", "publish", None,
                {"prefs": {"deliveryMode": "online", "onlineProvider": "feishu",
                           "tableAction": "existing", "targetUrl": "not-a-url"}},
                self.runtime_dir, self.state_dir,
            )
        receipt = config_ui.apply_submission(
            self.project, "claude", "execute", "web",
            {"prefs": {"deliveryMode": "local", "localFormat": "xlsx", "modelMode": "custom",
                       "defaultEffort": "high", "roles": {"case_review": {"model": "m1", "effort": "medium"}}},
             "privateData": {"web": {"baseUrl": "https://test.example", "accounts": {}}}},
            self.runtime_dir, self.state_dir,
        )
        self.assertEqual(receipt["status"], "SAVED")
        self.assertEqual(receipt["privateFiles"][0]["status"], "FILLED")
        cfg = json.loads((self.runtime_dir / "argus-model.json").read_text())
        self.assertEqual(cfg["roles"]["case_review"], {"mode": "delegate", "model": "m1", "effort": "medium"})

    def test_wizard_saves_0600_and_preserves_password_on_blank_enter(self):
        web_file = self.project_dir / "web-private.json"
        web_file.write_text(json.dumps({
            "baseUrl": "https://old.example",
            "accounts": {"default": {"username": "alice", "password": "KEEP_ME"}},
        }))
        web_file.chmod(0o600)

        answers = iter([
            "y",                        # use_defaults
            "https://new.example",      # baseUrl
            "n",                        # public_only
            "alice",                    # username
            "n",                        # enable mysql
        ])
        passwords = iter([""])

        class _Sink:
            def write(self, _):
                pass
            def flush(self):
                pass

        receipt = config_ui.run_wizard(
            self.project, "claude", "execute", "web",
            self.runtime_dir, self.state_dir,
            input_fn=lambda: next(answers),
            getpass_fn=lambda _: next(passwords),
            out_stream=_Sink(),
        )
        self.assertEqual(receipt["status"], "SAVED")
        self.assertEqual(receipt["mode"], "wizard")
        self.assertNotIn("KEEP_ME", json.dumps(receipt))
        saved = json.loads(web_file.read_text())
        self.assertEqual(saved["baseUrl"], "https://new.example")
        self.assertEqual(saved["accounts"]["default"]["password"], "KEEP_ME")
        self.assertEqual(web_file.stat().st_mode & 0o777, 0o600)

    def test_web_form_fallback_required_when_port_bind_denied_in_non_tty(self):
        with mock.patch.object(config_ui, "create_web_server", side_effect=PermissionError("sandbox")):
            with mock.patch.object(sys.stdin, "isatty", return_value=False):
                code, report = config_ui.run_web_form(
                    self.project, "claude", "execute", "web",
                    self.runtime_dir, self.state_dir, open_browser=False,
                )
        self.assertEqual(code, 3)
        self.assertEqual(report["status"], "FALLBACK_REQUIRED")
        self.assertIn("web-form", report["configUi"]["webFormCommand"])
        self.assertIn("wizard", report["configUi"]["wizardCommand"])

    def test_web_form_fails_fast_before_starting_server_on_invalid_project_id(self):
        with mock.patch.object(config_ui, "create_web_server") as mocked_server:
            with self.assertRaises(config_ui.ConfigError):
                config_ui.run_web_form(
                    self.project, "claude", "execute", "web",
                    self.runtime_dir, self.state_dir, project_id="nonexistent-proj",
                    open_browser=False,
                )
        mocked_server.assert_not_called()

    def test_config_ui_page_disables_save_until_state_loaded_and_guards_null_state(self):
        html = config_ui.PAGE_FILE.read_text(encoding="utf-8")
        self.assertRegex(html, r'id="btnSave"[^>]*disabled')
        self.assertRegex(html, r'id="btnDefaults"[^>]*disabled')
        self.assertIn("if (!STATE)", html)
        self.assertIn("配置加载失败", html)
        self.assertIn("XMind（推荐）", html)
        self.assertNotIn('data-val="both"', html)
        self.assertIn("/api/pick-file", html)

    def test_state_exposes_local_project_dir_xmind_default_and_pick_file_endpoint(self):
        app = config_ui.WebFormApp(
            self.project, "claude", "execute", "mobile",
            self.runtime_dir, self.state_dir, port=43212,
        )
        token = app.token
        base = "http://127.0.0.1:43212"

        code, _, state_bytes, _ = app.handle("GET", f"/api/state?token={token}", {})
        self.assertEqual(code, 200)
        state = json.loads(state_bytes.decode("utf-8"))
        self.assertEqual(state["projectDir"], str(self.project_dir))
        self.assertEqual(state["prefs"]["caseFormat"], "xmind")

        code, _, _, _ = app.handle(
            "POST", f"/api/pick-file?token={token}",
            {"Origin": "https://evil.example"}, b'{"kind":"app"}',
        )
        self.assertEqual(code, 403)

        code, _, _, _ = app.handle(
            "POST", f"/api/pick-file?token={token}",
            {"Origin": base}, b'{"kind":"invalid"}',
        )
        self.assertEqual(code, 400)

        with mock.patch.object(config_ui, "pick_local_file", return_value={"ok": True, "path": "/tmp/demo.apk"}) as mocked_pick:
            code, _, body, _ = app.handle(
                "POST", f"/api/pick-file?token={token}",
                {"Origin": base}, b'{"kind":"app"}',
            )
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body.decode("utf-8")), {"ok": True, "path": "/tmp/demo.apk"})
        mocked_pick.assert_called_once_with("app")


if __name__ == "__main__":
    unittest.main()
