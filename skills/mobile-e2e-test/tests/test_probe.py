import json
from pathlib import Path
import plistlib
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS.parents[1] / "argus/scripts"))
import probe  # noqa: E402
import execution  # noqa: E402


class FakeShell:
    """Maps a command prefix to (returncode, stdout); json-output commands write their file."""

    def __init__(self, table):
        self.table = table
        self.calls = []

    def __call__(self, cmd):
        self.calls.append(cmd)
        for prefix, (code, out) in self.table.items():
            if tuple(cmd[:len(prefix)]) == prefix:
                if "--json-output" in cmd:
                    Path(cmd[cmd.index("--json-output") + 1]).write_text(json.dumps(out))
                    return code, ""
                return code, out
        return 127, ""


ADB_ONLINE = "List of devices attached\nA1\tdevice\nA2\toffline\n"
DUMPSYS = "Packages:\n  Package [com.example.app]\n    versionCode=12 minSdk=24\n    versionName=1.2.0\n"
BADGING = "package: name='com.example.app' versionCode='12' versionName='1.2.0'\n"
MANIFEST_NO_NSC = """      E: uses-sdk (line=7)
        A: http://schemas.android.com/apk/res/android:targetSdkVersion(0x01010270)=36
      E: application (line=114)
        A: http://schemas.android.com/apk/res/android:usesCleartextTraffic(0x010104ec)=true
"""
MANIFEST_WITH_NSC = """      E: uses-sdk (line=7)
        A: http://schemas.android.com/apk/res/android:targetSdkVersion(0x01010270)=36
      E: application (line=114)
        A: http://schemas.android.com/apk/res/android:debuggable(0x0101000f)={debuggable}
        A: http://schemas.android.com/apk/res/android:networkSecurityConfig(0x01010527)=@0x7f140001
"""
RESOURCES_NSC = """  resource 0x7f140001 xml/network_security_config
    () (file) res/xml/network_security_config.xml type=XML
"""
NSC_BASE_USER = """E: network-security-config
  E: base-config
    E: trust-anchors
      E: certificates
        A: src="user" (Raw: "user")
"""
NSC_DEBUG_ONLY = """E: network-security-config
  E: debug-overrides
    E: trust-anchors
      E: certificates
        A: src="user" (Raw: "user")
"""


class ProbeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.apk = self.root / "app.apk"
        self.apk.touch()
        self.android = {"platform": "android", "deviceId": "A1", "appId": "com.example.app",
                        "appPath": str(self.apk), "systemPort": 8200}
        self.private = {"appium": {"serverUrl": "http://127.0.0.1:4723"}, "targets": [self.android]}

    def shell(self, overrides=None):
        table = {("adb", "devices"): (0, ADB_ONLINE),
                 ("adb", "-s", "A1", "shell", "dumpsys", "package"): (0, DUMPSYS),
                 ("aapt2", "dump", "badging"): (0, BADGING)}
        table.update(overrides or {})
        return FakeShell(table)

    def probe(self, shell, authorized=("A1",)):
        return probe.probe(self.private, shell, authorized=set(authorized), aapt="aapt2")

    def test_ready_android_route_is_accepted_by_execution_freeze(self):
        evidence, inventory = self.probe(self.shell())
        self.assertEqual(evidence["targets"][0]["status"], "READY", evidence)
        route = inventory["mobile"][0]
        self.assertEqual(route["resources"], ["device:A1", "port:127.0.0.1:8200"])
        self.assertEqual(inventory["hostSlots"], ["local"])
        plan = {"runId": "r", "tasks": [{"taskId": "t", "kind": "execution", "platform": "mobile",
                                          "requiresLogin": False}]}
        frozen = execution.freeze(plan, {"execution": {}}, inventory, {})
        self.assertIn("device:A1", frozen["tasks"][0]["bindings"][0]["resources"])

    def test_offline_device_blocks_with_reason(self):
        self.android["deviceId"] = "A2"
        evidence, inventory = self.probe(self.shell(), authorized=("A2",))
        target = evidence["targets"][0]
        self.assertEqual(target["status"], "BLOCKED")
        self.assertIn("device not online (offline)", target["reasons"])
        self.assertFalse(inventory["mobile"][0]["ready"])

    def test_not_installed_blocks_and_asks_consent(self):
        shell = self.shell({("adb", "-s", "A1", "shell", "dumpsys", "package"): (0, "Packages:\n")})
        target = self.probe(shell)[0]["targets"][0]
        self.assertEqual(target["status"], "BLOCKED")
        self.assertIn("app not installed; installing needs user consent", target["reasons"])

    def test_version_mismatch_blocks(self):
        other = "package: name='com.example.app' versionCode='13' versionName='1.3.0'\n"
        target = self.probe(self.shell({("aapt2", "dump", "badging"): (0, other)}))[0]["targets"][0]
        self.assertEqual(target["status"], "BLOCKED")
        self.assertIn("installed version 1.2.0 (12) differs from appPath 1.3.0 (13)", target["reasons"])

    def test_unreadable_artifact_version_and_unauthorized_device_block(self):
        evidence, inventory = probe.probe(self.private, self.shell(), authorized=set(), aapt=None)
        target = evidence["targets"][0]
        self.assertIn("appPath version unreadable: aapt2 not found", target["reasons"])
        self.assertFalse(inventory["mobile"][0]["authorized"])

    def test_ios_physical_and_simulator(self):
        app = self.root / "Example.app"
        app.mkdir()
        (app / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "com.example.ios",
                                                         "CFBundleShortVersionString": "2.0", "CFBundleVersion": "7"}))
        phone = {"platform": "ios", "deviceId": "U1", "appId": "com.example.ios", "appPath": str(app),
                 "wdaLocalPort": 8100, "mjpegServerPort": 9100}
        sim = {**phone, "deviceId": "S1", "virtualDevice": True, "wdaLocalPort": 8101, "mjpegServerPort": 9101}
        self.private["targets"] = [phone, sim]
        self.private["proxy"] = {"host": "127.0.0.1", "port": 8080, "caInstalled": False}
        container = self.root / "container"
        container.mkdir()
        (container / "Info.plist").write_bytes((app / "Info.plist").read_bytes())
        shell = FakeShell({
            ("xcrun", "devicectl", "list", "devices"): (0, {"result": {"devices": [
                {"hardwareProperties": {"udid": "U1"}, "connectionProperties": {"tunnelState": "connected"}}]}}),
            ("xcrun", "devicectl", "device", "info", "apps"): (0, {"result": {"apps": [
                {"bundleIdentifier": "com.example.ios", "version": "2.0", "bundleVersion": "6"}]}}),
            ("xcrun", "simctl", "list", "devices"): (0, json.dumps({"devices": {"rt": [{"udid": "S1", "state": "Booted"}]}})),
            ("xcrun", "simctl", "get_app_container"): (0, str(container) + "\n")})
        evidence, inventory = probe.probe(self.private, shell, authorized={"U1", "S1"}, aapt=None)
        physical, simulator = evidence["targets"]
        self.assertIn("installed version 2.0 (6) differs from appPath 2.0 (7)", physical["reasons"])
        self.assertEqual(simulator["status"], "READY", simulator)
        self.assertEqual(inventory["mobile"][1]["resources"],
                         ["device:S1", "port:127.0.0.1:8101", "port:127.0.0.1:9101", "port:127.0.0.1:8080"])

    def prebuilt_phone(self):
        app = self.root / "Example.app"
        app.mkdir()
        (app / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "com.example.ios",
                                                         "CFBundleShortVersionString": "2.0", "CFBundleVersion": "7"}))
        phone = {"platform": "ios", "deviceId": "U1", "appId": "com.example.ios", "appPath": str(app),
                 "wdaLocalPort": 8100, "prebuiltWDABundleId": "com.corp.wda.xctrunner"}
        self.private["targets"] = [phone]
        return phone

    def test_ios_prebuilt_wda_probes_with_go_ios_instead_of_xcode(self):
        self.prebuilt_phone()
        app = {"CFBundleIdentifier": "com.example.ios", "CFBundleShortVersionString": "2.0", "CFBundleVersion": "7"}
        wda = {"CFBundleIdentifier": "com.corp.wda.xctrunner", "CFBundleShortVersionString": "1.0", "CFBundleVersion": "1"}
        shell = FakeShell({("ios", "list"): (0, json.dumps({"deviceList": ["U1"]})),
                           ("ios", "apps"): (0, json.dumps([app, wda]))})
        evidence, _ = probe.probe(self.private, shell, authorized={"U1"}, aapt=None, which=lambda name: "/bin/" + name)
        self.assertEqual(evidence["targets"][0]["status"], "READY", evidence["targets"][0])
        self.assertIn(["ios", "apps", "--udid=U1"], shell.calls)
        self.assertFalse(any(call[0] == "xcrun" for call in shell.calls))

        shell = FakeShell({("ios", "list"): (0, json.dumps({"deviceList": ["U1"]})),
                           ("ios", "apps"): (0, json.dumps([app]))})
        evidence, _ = probe.probe(self.private, shell, authorized={"U1"}, aapt=None, which=lambda name: "/bin/" + name)
        self.assertIn("prebuilt WDA com.corp.wda.xctrunner not installed; installing needs user consent",
                      evidence["targets"][0]["reasons"])

        shell = FakeShell({("ios", "list"): (0, json.dumps({"deviceList": []}))})
        evidence, _ = probe.probe(self.private, shell, authorized={"U1"}, aapt=None, which=lambda name: "/bin/" + name)
        self.assertEqual(evidence["targets"][0]["reasons"], ["device not found by go-ios"])

    def test_ios_prebuilt_wda_without_go_ios_is_blocked(self):
        self.prebuilt_phone()
        evidence, _ = probe.probe(self.private, FakeShell({}), authorized={"U1"}, aapt=None,
                                  which=lambda name: None)
        self.assertEqual(evidence["targets"][0]["reasons"],
                         ["device not reachable: go-ios not found; install it with user consent"])

    def test_ios_testflight_installed_app_is_ready_without_app_path(self):
        phone = self.prebuilt_phone()
        phone.pop("appPath")
        app = {"CFBundleIdentifier": "com.example.ios", "CFBundleShortVersionString": "2.0", "CFBundleVersion": "7"}
        wda = {"CFBundleIdentifier": "com.corp.wda.xctrunner", "CFBundleShortVersionString": "1.0", "CFBundleVersion": "1"}
        shell = FakeShell({("ios", "list"): (0, json.dumps({"deviceList": ["U1"]})),
                           ("ios", "apps"): (0, json.dumps([app, wda]))})
        evidence, inventory = probe.probe(self.private, shell, authorized={"U1"}, aapt=None,
                                          which=lambda name: "/bin/" + name)
        target = evidence["targets"][0]
        self.assertEqual(target["status"], "READY", target)
        self.assertEqual(target["installedVersion"], ["2.0", "7"])
        self.assertIsNone(target["appPathVersion"])
        self.assertTrue(inventory["mobile"][0]["ready"])

        missing_shell = FakeShell({("ios", "list"): (0, json.dumps({"deviceList": ["U1"]})),
                                   ("ios", "apps"): (0, json.dumps([wda]))})
        evidence, _ = probe.probe(self.private, missing_shell, authorized={"U1"}, aapt=None,
                                  which=lambda name: "/bin/" + name)
        target = evidence["targets"][0]
        self.assertEqual(target["status"], "BLOCKED")
        self.assertTrue(any("TestFlight" in r for r in target["reasons"]))
        actions = probe.collect_user_actions(evidence["targets"], evidence["network"])
        self.assertTrue(any("TestFlight" in a and "never edit" in a for a in actions))

    def test_android_installed_app_is_ready_without_app_path_or_aapt(self):
        self.android.pop("appPath")
        evidence, inventory = probe.probe(self.private, self.shell(), authorized={"A1"}, aapt=None)
        target = evidence["targets"][0]
        self.assertEqual(target["status"], "READY", target)
        self.assertEqual(target["installedVersion"], ["1.2.0", "12"])
        self.assertIsNone(target["appPathVersion"])
        self.assertTrue(inventory["mobile"][0]["ready"])

    def test_cli_writes_evidence_and_inventory_without_secrets(self):
        run = self.root / "run"
        run.mkdir()
        config = self.root / "mobile-private.json"
        self.private["accounts"] = {"default": {"username": "u", "password": "TOP-SECRET"}}
        config.write_text(json.dumps(self.private))
        result = probe.main([str(config), str(run), "--authorize", "A1"], shell=self.shell(), aapt="aapt2")
        self.assertEqual(result, 0)
        evidence = (run / "evidence/probe.json").read_text()
        self.assertNotIn("TOP-SECRET", evidence)
        self.assertIn("probedAt", json.loads(evidence))
        self.assertTrue(json.loads((run / "evidence/mobile-inventory.json").read_text())["mobile"][0]["ready"])

    def test_network_cases_trigger_proactive_proxy_and_apk_tls_checks(self):
        run = self.root / "run-net"
        (run / "cases").mkdir(parents=True)
        (run / "cases/cases.json").write_text(json.dumps({
            "cases": [
                {"id": "TC-001", "title": "正向-进入页面", "preconditions": [], "steps": ["点击入口"], "expected": ["打开页面"]},
                {"id": "TC-013", "title": "边界-请求中重复点击只发起一次查询",
                 "preconditions": ["查询接口处于慢响应或弱网状态"], "steps": ["连续点击搜索"], "expected": ["本次操作只发送一个查询请求"]},
                {"id": "TC-033", "title": "异常-查询超时显示失败反馈",
                 "preconditions": ["查重接口触发超时"], "steps": ["点击搜索"], "expected": ["显示查询超时，请重试"]},
                {"id": "TC-035", "title": "正向-失败后重试成功",
                 "preconditions": ["搜索失败后页面显示失败反馈"], "steps": ["再次点击搜索"], "expected": ["替换失败态"]},
            ]
        }, ensure_ascii=False))
        self.private["service"] = {"baseUrl": "https://api.example.test"}
        config = self.root / "mobile-private-net.json"
        config.write_text(json.dumps(self.private))
        shell = self.shell({
            ("aapt2", "dump", "xmltree", str(self.apk), "--file", "AndroidManifest.xml"): (0, MANIFEST_NO_NSC),
        })
        code = probe.main([str(config), str(run), "--authorize", "A1"], shell=shell, aapt="aapt2",
                          which=lambda b: "/opt/homebrew/bin/mitmdump" if b == "mitmdump" else None,
                          lan_ip=lambda: "192.168.1.50", free_port=lambda used: 8080)
        self.assertEqual(code, 2)
        ev = json.loads((run / "evidence/probe.json").read_text())
        self.assertEqual(ev["network"]["status"], "NEEDS_PROXY")
        self.assertEqual(ev["network"]["cases"], ["TC-013", "TC-033", "TC-035"])
        self.assertEqual(ev["network"]["suggestedProxy"], {"host": "192.168.1.50", "port": 8080, "caInstalled": False})
        self.assertFalse(ev["network"]["apkTls"]["A1"]["trustsUserCa"])
        self.assertTrue(any("networkSecurityConfig" in r for r in ev["network"]["reasons"]))

        # Explicit opt-out unblocks probe while recording SKIPPED_BY_USER.
        code = probe.main([str(config), str(run), "--authorize", "A1", "--allow-missing-proxy"], shell=shell, aapt="aapt2",
                          which=lambda b: "/opt/homebrew/bin/mitmdump" if b == "mitmdump" else None,
                          lan_ip=lambda: "192.168.1.50", free_port=lambda used: 8080)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads((run / "evidence/probe.json").read_text())["network"]["status"], "SKIPPED_BY_USER")

        # Configured proxy + system CA unblocks even without APK networkSecurityConfig.
        self.private["proxy"] = {"host": "192.168.1.50", "port": 8080, "caInstalled": True}
        config.write_text(json.dumps(self.private))
        code = probe.main([str(config), str(run), "--authorize", "A1", "--system-ca"], shell=shell, aapt="aapt2",
                          which=lambda b: "/opt/homebrew/bin/mitmdump" if b == "mitmdump" else None)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads((run / "evidence/probe.json").read_text())["network"]["status"], "READY")

    def test_android_apk_tls_parses_base_config_and_debug_overrides(self):
        base_shell = FakeShell({
            ("aapt2", "dump", "xmltree", str(self.apk), "--file", "AndroidManifest.xml"):
                (0, MANIFEST_WITH_NSC.format(debuggable="false")),
            ("aapt2", "dump", "resources", str(self.apk)): (0, RESOURCES_NSC),
            ("aapt2", "dump", "xmltree", str(self.apk), "--file", "res/xml/network_security_config.xml"):
                (0, NSC_BASE_USER),
        })
        self.assertTrue(probe.inspect_android_apk_tls(self.apk, "https://api.example.test", base_shell, "aapt2")["trustsUserCa"])

        debug_false_shell = FakeShell({
            ("aapt2", "dump", "xmltree", str(self.apk), "--file", "AndroidManifest.xml"):
                (0, MANIFEST_WITH_NSC.format(debuggable="false")),
            ("aapt2", "dump", "resources", str(self.apk)): (0, RESOURCES_NSC),
            ("aapt2", "dump", "xmltree", str(self.apk), "--file", "res/xml/network_security_config.xml"):
                (0, NSC_DEBUG_ONLY),
        })
        res = probe.inspect_android_apk_tls(self.apk, "https://api.example.test", debug_false_shell, "aapt2")
        self.assertFalse(res["trustsUserCa"])
        self.assertIn("debug-overrides", res["reason"])

        debug_true_shell = FakeShell({
            ("aapt2", "dump", "xmltree", str(self.apk), "--file", "AndroidManifest.xml"):
                (0, MANIFEST_WITH_NSC.format(debuggable="true")),
            ("aapt2", "dump", "resources", str(self.apk)): (0, RESOURCES_NSC),
            ("aapt2", "dump", "xmltree", str(self.apk), "--file", "res/xml/network_security_config.xml"):
                (0, NSC_DEBUG_ONLY),
        })
        self.assertTrue(probe.inspect_android_apk_tls(self.apk, "https://api.example.test", debug_true_shell, "aapt2")["trustsUserCa"])
        self.assertEqual(probe.inspect_android_apk_tls(self.apk, "http://api.example.test", base_shell, "aapt2")["trustsUserCa"],
                         "not_needed")

    def test_blocked_probe_emits_read_only_boundary_and_user_action_without_building(self):
        import io
        from contextlib import redirect_stdout

        run = self.root / "run-missing"
        run.mkdir()
        self.android["appPath"] = str(self.root / "missing.apk")
        config = self.root / "mobile-private-missing.json"
        config.write_text(json.dumps(self.private))

        # When appId is NOT installed on the device, missing appPath blocks with read-only boundary.
        uninstalled_shell = self.shell({("adb", "-s", "A1", "shell", "dumpsys", "package"): (0, "Packages:\n")})
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = probe.main([str(config), str(run), "--authorize", "A1"], shell=uninstalled_shell, aapt="aapt2",
                              env={"ANDROID_HOME": "/sdk"})
        self.assertEqual(code, 2)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["readOnlyBoundary"], {
            "targetRepo": "read-only",
            "allowAppBuild": False,
            "packageSource": "user-provided-only",
        })
        self.assertTrue(any("never build or package" in r for r in payload["targets"][0]["reasons"]))
        self.assertTrue(any("ask the user to provide a valid local APK/IPA path" in a for a in payload["userActionRequired"]))

        # When appId IS already installed, missing appPath stays READY and records 「未使用失效安装包」.
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = probe.main([str(config), str(run), "--authorize", "A1"], shell=self.shell(), aapt="aapt2",
                              env={"ANDROID_HOME": "/sdk"})
        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["status"], "READY")
        self.assertIn("未使用失效安装包", payload["targets"][0]["notes"])
        ev = json.loads((run / "evidence/probe.json").read_text())
        self.assertEqual(ev["targets"][0]["installedVersion"], ["1.2.0", "12"])
        self.assertIsNone(ev["targets"][0]["appPathVersion"])
        self.assertIn("未使用失效安装包", ev["targets"][0]["notes"])

        # When --require-app-path is set (installing a new package), missing appPath still blocks.
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = probe.main([str(config), str(run), "--authorize", "A1", "--require-app-path"],
                              shell=self.shell(), aapt="aapt2", env={"ANDROID_HOME": "/sdk"})
        self.assertEqual(code, 2)
        payload = json.loads(buf.getvalue())
        self.assertTrue(any("appPath not found" in r for r in payload["targets"][0]["reasons"]))

        # Android target without ANDROID_HOME or ANDROID_SDK_ROOT surfaces a note during probe.
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = probe.main([str(config), str(run), "--authorize", "A1"], shell=self.shell(), aapt="aapt2", env={})
        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        self.assertTrue(any("ANDROID_HOME" in n for n in payload["targets"][0]["notes"]))

    def test_apk_tls_block_instructs_asking_user_never_rebuilding(self):
        shell = FakeShell({
            ("aapt2", "dump", "xmltree", str(self.apk), "--file", "AndroidManifest.xml"): (0, MANIFEST_NO_NSC),
        })
        res = probe.inspect_android_apk_tls(self.apk, "https://api.example.test", shell, "aapt2")
        self.assertFalse(res["trustsUserCa"])
        self.assertIn("Ask the user to provide a test APK", res["reason"])
        self.assertIn("do not edit, prebuild, build, or repackage", res["reason"])


if __name__ == "__main__":
    unittest.main()
