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
            self.runtime_dir, self.state_dir, port=43210,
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
        rows = state["privateData"]["web"]["accounts"]
        self.assertEqual([(r["role"], r["tenant"], r["username"], r["hasPassword"], r["ref"]) for r in rows],
                         [("default", "", "alice", True, ["accounts", "default"]),
                          ("admin", "", "pool1", True, ["accountPools", "admin", "", 0])])
        self.assertEqual(set(state["sections"]), {"web", "mobile", "mysql"})
        self.assertEqual(state["defaults"], {"caseFormat": "xmind", "requireHumanCaseReview": True})
        self.assertNotIn("prefs", state)

        code, _, _, _ = app.handle(
            "POST", f"/api/save?token={token}",
            {"Origin": "https://evil.example"}, b"{}",
        )
        self.assertEqual(code, 403)

        bad_payload = json.dumps({"privateData": {"web": {"baseUrl": "https://user:pass@bad.example", "accounts": []}}}).encode()
        bad_code, _, bad_bytes, _ = app.handle(
            "POST", f"/api/save?token={token}",
            {"Origin": base}, bad_payload,
        )
        self.assertEqual(bad_code, 400)
        self.assertIn("baseUrl", bad_bytes.decode("utf-8"))

        payload = {
            "privateData": {
                "web": {
                    "baseUrl": "https://staging.example",
                    "allowedHosts": ["sso.example"],
                    "accounts": [
                        {"role": "default", "username": "alice", "password": "", "keepExistingPassword": True,
                         "ref": ["accounts", "default"]},
                        {"role": "admin", "username": "pool1", "password": "", "keepExistingPassword": True,
                         "ref": ["accountPools", "admin", "", 0]},
                        {"role": "admin", "username": "bob", "password": "NEW_ADMIN_SECRET"},
                        {"role": "auditor", "tenant": "t1", "username": "carol", "password": "C"},
                    ],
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
        self.assertEqual(saved_web["accounts"], {
            "default": {"username": "alice", "password": "SUPER_SECRET_PASSWORD"},
            "auditor": {"username": "carol", "password": "C", "tenant": "t1"}})
        self.assertEqual(saved_web["accountPools"], {"admin": {"": [
            {"username": "pool1", "password": "p1"}, {"username": "bob", "password": "NEW_ADMIN_SECRET"}]}},
            "同角色多行写入账号池，已有行按 ref 保留原密码")
        self.assertFalse((self.runtime_dir / "argus-model.json").exists(), "配置页只写私有文件，不写偏好")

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

    def test_apply_submission_saves_private_file_and_ignores_preferences(self):
        receipt = config_ui.apply_submission(
            self.project, "claude", "execute", "web",
            {"prefs": {"caseFormat": "csv"},
             "privateData": {"web": {"baseUrl": "https://test.example", "accounts": []}}},
            self.runtime_dir, self.state_dir,
        )
        self.assertEqual(receipt["status"], "SAVED")
        self.assertEqual(receipt["privateFiles"][0]["status"], "FILLED")
        self.assertFalse((self.runtime_dir / "argus-model.json").exists())

    def test_wizard_saves_0600_and_preserves_password_on_blank_enter(self):
        web_file = self.project_dir / "web-private.json"
        web_file.write_text(json.dumps({
            "baseUrl": "https://old.example",
            "accounts": {"default": {"username": "alice", "password": "KEEP_ME"},
                         "admin": {"username": "bob", "password": "ADMIN", "principalId": "u-2"}},
        }))
        web_file.chmod(0o600)

        answers = iter([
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
        self.assertEqual(saved["accounts"]["admin"], {"username": "bob", "password": "ADMIN", "principalId": "u-2"},
                         "向导只改默认账号，其他角色原样保留")
        self.assertEqual(web_file.stat().st_mode & 0o777, 0o600)

    def test_wizard_edits_first_default_when_default_has_several_accounts(self):
        web_file = self.project_dir / "web-private.json"
        web_file.write_text(json.dumps({
            "baseUrl": "https://w.example", "accounts": {},
            "accountPools": {"default": {"": [{"username": "d1", "password": "P1"}, {"username": "d2", "password": "P2"}]}},
        }))
        web_file.chmod(0o600)
        answers = iter(["https://w.example", "n", "d1-new", "n"])

        class _Sink:
            def write(self, _):
                pass
            def flush(self):
                pass

        config_ui.run_wizard(self.project, "claude", "execute", "web", self.runtime_dir, self.state_dir,
                             input_fn=lambda: next(answers), getpass_fn=lambda _: "", out_stream=_Sink())
        saved = json.loads(web_file.read_text())
        self.assertEqual(saved["accountPools"]["default"][""],
                         [{"username": "d1-new", "password": "P1"}, {"username": "d2", "password": "P2"}])

    def test_mobile_roles_are_listed_and_kept_on_save(self):
        mobile_file = self.project_dir / "mobile-private.json"
        mobile_file.write_text(json.dumps({
            "service": {"baseUrl": "https://api.example"}, "targets": [],
            "accounts": {"default": {"username": "u", "password": "P0"}},
            "accountPools": {"approver": {"": [{"username": "a1", "password": "P1"}, {"username": "a2", "password": "P2"}]}},
        }))
        mobile_file.chmod(0o600)
        state = config_ui.load_form_state(self.project, "claude", "execute", "mobile", self.runtime_dir, self.state_dir)
        rows = state["privateData"]["mobile"]["accounts"]
        self.assertEqual([(r["role"], r["username"]) for r in rows], [("default", "u"), ("approver", "a1"), ("approver", "a2")])
        keep = [{**r, "password": "", "keepExistingPassword": True} for r in rows]
        config_ui.apply_submission(self.project, "claude", "execute", "mobile",
                                   {"privateData": {"mobile": {"service": {"baseUrl": "https://api.example"},
                                                               "targets": [], "accounts": keep}}},
                                   self.runtime_dir, self.state_dir)
        saved = json.loads(mobile_file.read_text())
        self.assertEqual(saved["accounts"], {"default": {"username": "u", "password": "P0"}})
        self.assertEqual(saved["accountPools"]["approver"][""][1], {"username": "a2", "password": "P2"})

        config_ui.apply_submission(self.project, "claude", "execute", "mobile",
                                   {"privateData": {"mobile": {"service": {"baseUrl": "https://api.example"},
                                                               "targets": [], "accounts": keep[:2]}}},
                                   self.runtime_dir, self.state_dir)
        saved = json.loads(mobile_file.read_text())
        self.assertNotIn("accountPools", saved, "删到只剩一个时回到 accounts")
        self.assertEqual(saved["accounts"]["approver"], {"username": "a1", "password": "P1"})

    def test_wizard_reasks_invalid_mysql_port(self):
        answers = iter(["https://new.example", "y", "y", "db.test", "abc", "70000", "3307", "app", "ro"])
        prompts = []

        class _Sink:
            def write(self, text):
                prompts.append(text)
            def flush(self):
                pass

        config_ui.run_wizard(self.project, "claude", "execute", "web", self.runtime_dir, self.state_dir,
                             input_fn=lambda: next(answers), getpass_fn=lambda _: "pw", out_stream=_Sink())
        saved = json.loads((self.project_dir / "mysql-private.json").read_text())
        self.assertEqual((saved["host"], saved["port"], saved["database"]), ("db.test", 3307, "app"))
        self.assertEqual(sum("端口需为 1-65535 的整数" in p for p in prompts), 2)

    def test_disabling_mysql_removes_saved_config_and_verification(self):
        for name in ("mysql-private.json", "mysql-verification.json"):
            (self.project_dir / name).write_text(json.dumps({"host": "db"}))
        receipt = config_ui.apply_submission(self.project, "claude", "execute", "web",
                                             {"privateData": {"mysql": {"enabled": False}}},
                                             self.runtime_dir, self.state_dir)
        self.assertEqual(receipt["removedPrivateFiles"], ["mysql-private.json", "mysql-verification.json"])
        self.assertFalse((self.project_dir / "mysql-private.json").exists())
        self.assertFalse((self.project_dir / "mysql-verification.json").exists())
        html = config_ui.PAGE_FILE.read_text(encoding="utf-8")
        self.assertIn("{ enabled: false }", html)
        self.assertIn('id="mysqlDisableHint"', html)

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
        self.assertIn("if (!STATE)", html)
        self.assertIn("配置加载失败", html)
        self.assertIn("/api/pick-file", html)
        for retired in ("secPrefs", "secPerf", "secSec", "caseFormat\"", "parallel"):
            self.assertNotIn(retired, html)

    def test_mysql_probe_uses_saved_password_and_never_puts_it_in_argv(self):
        (self.project_dir / "mysql-private.json").write_text(json.dumps({"password": "SAVED_SECRET"}))
        app = config_ui.WebFormApp(self.project, "claude", "execute", "web",
                                   self.runtime_dir, self.state_dir, port=43211)
        form = {"host": "db.test", "port": 3306, "database": "app", "username": "ro", "password": "",
                "keepExistingPassword": True, "tls": {"enabled": True, "caFile": "/ca.pem"}}

        def probe(payload):
            code, _, body, _ = app.handle("POST", f"/api/probe?token={app.token}",
                                          {"Origin": "http://127.0.0.1:43211"},
                                          json.dumps({"kind": "mysql", "mysql": payload}).encode())
            self.assertEqual(code, 200)
            return json.loads(body)

        self.assertEqual(probe({**form, "keepExistingPassword": False})["status"], "NOT_CONFIGURED")
        with mock.patch.object(config_ui.shutil, "which", return_value=None):
            self.assertEqual(probe(form)["status"], "UNAVAILABLE")
        done = mock.Mock(returncode=0, stdout="1\n", stderr="")
        with mock.patch.object(config_ui.shutil, "which", return_value="/usr/bin/mysql"), \
                mock.patch.object(config_ui.subprocess, "run", return_value=done) as run:
            self.assertEqual(probe(form), {"ok": True, "status": "READY"})
        argv, env = run.call_args.args[0], run.call_args.kwargs["env"]
        self.assertNotIn("SAVED_SECRET", " ".join(argv))
        self.assertEqual(env["MYSQL_PWD"], "SAVED_SECRET")
        self.assertIn("--ssl-mode=VERIFY_IDENTITY", argv)
        self.assertIn("--ssl-ca=/ca.pem", argv)
        denied = mock.Mock(returncode=1, stdout="", stderr="ERROR 1045 (28000): Access denied for user 'ro'\n")
        with mock.patch.object(config_ui.shutil, "which", return_value="/usr/bin/mysql"), \
                mock.patch.object(config_ui.subprocess, "run", return_value=denied):
            self.assertEqual(probe(form), {"ok": False, "status": "ERROR",
                                           "error": "ERROR 1045 (28000): Access denied for user 'ro'"})

    def test_config_ui_page_requires_mysql_fields_when_enabled(self):
        html = config_ui.PAGE_FILE.read_text(encoding="utf-8")
        self.assertIn('id="btnProbeMysql"', html)
        self.assertIn('kind: "mysql"', html)
        for field in ("mysqlHost", "mysqlDb", "mysqlUser", "mysqlPass", "mysqlPort"):
            self.assertIn(f'mark("{field}"', html)

    def test_config_ui_page_clears_device_hint_when_target_removed(self):
        html = config_ui.PAGE_FILE.read_text(encoding="utf-8")
        self.assertIn("function clearDeviceHint()", html)
        self.assertRegex(html, r"div\.remove\(\);\s*clearDeviceHint\(\);")
        self.assertIn("if (!div.isConnected) return;", html)

    def test_probe_devices_filters_network_ios_and_deduplicates_entries(self):
        adb_out = (
            "List of devices attached\n"
            "LNVKPNTWTG6TBMJJ       device usb:2-1 model:PKB110\n"
            "LNVKPNTWTG6TBMJJ       device usb:2-1 model:PKB110\n"
            "OFFLINE123             offline\n"
        )
        ios_out = json.dumps({
            "deviceList": [
                {"Udid": "00008120-00025C520247C01E", "ConnectionType": "Network"},
                {"Udid": "00008120-USB-CONNECTED", "ConnectionType": "USB"},
                {"Udid": "00008120-USB-CONNECTED", "ConnectionType": "USB"},
                {"Udid": "  ", "ConnectionType": "USB"},
            ]
        })

        seen_cmds = []

        def fake_run(cmd, **_kwargs):
            seen_cmds.append(cmd)
            stdout = adb_out if cmd[0] == "adb" else ios_out
            return mock.Mock(stdout=stdout, stderr="", returncode=0)

        with mock.patch.object(config_ui.shutil, "which", side_effect=lambda name: f"/usr/bin/{name}"):
            with mock.patch.object(config_ui.subprocess, "run", side_effect=fake_run):
                devices = config_ui.probe_devices()

        self.assertIn(["ios", "list", "--details"], seen_cmds)
        self.assertEqual(devices, [
            {"platform": "android", "deviceId": "LNVKPNTWTG6TBMJJ"},
            {"platform": "ios", "deviceId": "00008120-USB-CONNECTED"},
        ])

    def test_config_ui_page_auto_fills_all_detected_devices(self):
        html = config_ui.PAGE_FILE.read_text(encoding="utf-8")
        self.assertIn("function applyDetectedDevices(triggerRow, devices)", html)
        self.assertIn("已全部填入", html)
        self.assertNotIn("已填第一台", html)

    def test_config_ui_page_multi_role_cards_and_validation_guards(self):
        html = config_ui.PAGE_FILE.read_text(encoding="utf-8")
        for marker in (
            'id="webRolesCount"',
            'id="mobileRolesCount"',
            'id="webPublicRolesHint"',
            'data-act="toggle-tenant"',
            "function syncRoleCard(card)",
            "function syncWebPublicUI()",
            "同角色多实例必须使用不同账号",
            "缺少角色名",
            "details.open = true",
        ):
            self.assertIn(marker, html)
        self.assertNotIn("visibility: hidden", html)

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
        self.assertEqual(state["defaults"]["caseFormat"], "xmind")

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
