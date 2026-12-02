import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import validate_config


class ValidateConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.apk = self.root / "app.apk"
        self.apk.write_bytes(b"apk")
        self.path = self.root / "mobile-private.json"

    def android(self, **extra):
        return {"platform": "android", "deviceId": "serial-1", "appId": "com.example.app",
                "appPath": str(self.apk), "systemPort": 8200, **extra}

    def ios(self, **extra):
        return {"platform": "ios", "deviceId": "udid-1", "appId": "com.example.app", "appPath": str(self.apk),
                "wdaLocalPort": 8100, "derivedDataPath": str(self.root / "wda"),
                "xcodeOrgId": "TEAM123", "xcodeSigningId": "Apple Development",
                "updatedWDABundleId": "com.example.wda", **extra}

    def config(self, *targets, **extra):
        return {"schemaVersion": 1, "appium": {"serverUrl": "http://127.0.0.1:4723"},
                "targets": list(targets) or [self.android()],
                "service": {"baseUrl": "https://test.example"}, **extra}

    def issues(self, data, mode=0o600):
        self.path.write_text(json.dumps(data))
        self.path.chmod(mode)
        return validate_config.issues(self.path)

    def test_valid_android_and_ios_configs(self):
        self.assertEqual(self.issues(self.config(self.android(), self.ios())), [])
        self.assertEqual(self.issues(self.config(self.ios(virtualDevice=True, xcodeOrgId=None))), [])
        proxied = self.config(proxy={"host": "192.168.1.10", "port": 8080, "caInstalled": False})
        self.assertEqual(self.issues(proxied), [])

    def test_permissions_must_be_0600(self):
        self.assertEqual(self.issues(self.config(), mode=0o644), ["config permissions must be 0600"])

    def test_missing_fields_are_named_without_values(self):
        data = self.config(self.android(systemPort=None, appId=""))
        del data["appium"]
        data["service"]["baseUrl"] = ""
        found = self.issues(data)
        self.assertIn("appium.serverUrl: required", found)
        self.assertIn("targets[0].appId: required", found)
        self.assertIn("targets[0].systemPort: required", found)
        self.assertIn("service.baseUrl: required", found)
        self.assertNotIn("com.example.app", "\n".join(found))

    def test_ios_physical_device_requires_wda_signing(self):
        target = self.ios(xcodeOrgId="", updatedWDABundleId=None)
        found = self.issues(self.config(target))
        self.assertIn("targets[0].xcodeOrgId: required", found)
        self.assertIn("targets[0].updatedWDABundleId: required", found)

    def prebuilt(self, **extra):
        target = self.ios(prebuiltWDABundleId="com.corp.WebDriverAgentRunner.xctrunner")
        for key in ("derivedDataPath", "xcodeOrgId", "xcodeSigningId", "updatedWDABundleId"):
            target.pop(key)
        return {**target, **extra}

    def test_prebuilt_wda_needs_no_xcode_signing_or_derived_data(self):
        self.assertEqual(self.issues(self.config(self.prebuilt())), [])
        self.assertIn("targets[0].wdaLocalPort: required", self.issues(self.config(self.prebuilt(wdaLocalPort=None))))

    def test_app_path_is_optional_and_validated_when_present(self):
        ios_testflight = self.prebuilt()
        ios_testflight.pop("appPath")
        self.assertEqual(self.issues(self.config(ios_testflight)), [])
        self.assertEqual(self.issues(self.config(self.android(appPath=""))), [])
        self.assertEqual(self.issues(self.config(self.android(appPath=None))), [])
        self.assertIn("targets[0].appPath: must be text", self.issues(self.config(self.android(appPath="   "))))
        self.assertIn("targets[0].appPath: must be absolute", self.issues(self.config(self.android(appPath="app.ipa"))))
        self.assertIn("targets[0].appPath: file not found",
                      self.issues(self.config(self.android(appPath=str(self.root / "missing.ipa")))))

    def test_prebuilt_wda_rejects_xcode_fields_and_simulators(self):
        found = self.issues(self.config(self.prebuilt(xcodeOrgId="TEAM123", derivedDataPath="/wda")))
        self.assertIn("targets[0].xcodeOrgId: not used with prebuiltWDABundleId", found)
        self.assertIn("targets[0].derivedDataPath: not used with prebuiltWDABundleId", found)
        found = self.issues(self.config(self.prebuilt(virtualDevice=True)))
        self.assertIn("targets[0].prebuiltWDABundleId: physical devices only", found)
        self.assertIn("targets[0].prebuiltWDABundleId: unsupported field",
                      self.issues(self.config(self.android(prebuiltWDABundleId="x"))))

    def test_ports_must_be_valid_and_unique(self):
        found = self.issues(self.config(self.android(systemPort=4723),
                                        self.android(deviceId="serial-2", systemPort=70000)))
        self.assertIn("targets[0].systemPort: port already used", found)
        self.assertIn("targets[1].systemPort: must be a port number", found)
        proxy = self.config(proxy={"host": "h", "port": 8200, "caInstalled": True})
        self.assertIn("targets[0].systemPort: port already used", self.issues(proxy))

    def test_cli_prints_field_names_only(self):
        self.path.write_text(json.dumps(self.config(self.android(appPath=str(self.root / "missing.apk")))))
        self.path.chmod(0o600)
        result = subprocess.run([sys.executable, "-B", str(SCRIPTS / "validate_config.py"), str(self.path)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("ask the user to provide or fill these fields locally", result.stderr)
        self.assertIn("APK/IPA must be user-provided", result.stderr)
        self.assertIn("targets[0].appPath: file not found", result.stderr)
        self.assertNotIn(str(self.root), result.stderr)
        self.issues(self.config())
        result = subprocess.run([sys.executable, "-B", str(SCRIPTS / "validate_config.py"), str(self.path)],
                                capture_output=True, text=True)
        self.assertEqual((result.returncode, result.stdout.strip()), (0, "mobile config valid"))

    def test_missing_app_path_uses_installed_app_unless_install_required(self):
        import io
        from contextlib import redirect_stdout

        missing = self.config(self.android(appPath=str(self.root / "missing.apk")))
        self.path.write_text(json.dumps(missing))
        self.path.chmod(0o600)

        found, notes = validate_config.inspect(self.path, installed_checker=lambda t: True)
        self.assertEqual(found, [])
        self.assertEqual(notes, ["targets[0].appPath: 未使用失效安装包"])

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = validate_config.main([str(self.path)], installed_checker=lambda t: True)
        self.assertEqual(code, 0)
        self.assertIn("mobile config valid", buf.getvalue())
        self.assertIn("未使用失效安装包", buf.getvalue())

        found_req, notes_req = validate_config.inspect(
            self.path, installed_checker=lambda t: True, require_app_path=True,
        )
        self.assertEqual(found_req, ["targets[0].appPath: file not found"])
        self.assertEqual(notes_req, [])

        found_absent, _ = validate_config.inspect(self.path, installed_checker=lambda t: False)
        self.assertEqual(found_absent, ["targets[0].appPath: file not found"])

    def test_app_installed_on_device_checks_android_and_ios(self):
        android_target = self.android(deviceId="A1", appId="com.example.app")
        installed_shell = lambda cmd: (
            (0, "List of devices attached\nA1\tdevice\n")
            if cmd[:2] == ["adb", "devices"]
            else (0, "Packages:\n  Package [com.example.app]\n    versionCode=39\n    versionName=1.1.0\n")
        )
        absent_shell = lambda cmd: (
            (0, "List of devices attached\nA1\tdevice\n")
            if cmd[:2] == ["adb", "devices"]
            else (0, "Packages:\n")
        )
        self.assertTrue(validate_config.app_installed_on_device(android_target, shell=installed_shell))
        self.assertFalse(validate_config.app_installed_on_device(android_target, shell=absent_shell))

        ios_target = self.prebuilt(deviceId="U1", appId="com.example.ios")
        ios_shell = lambda cmd: (
            (0, json.dumps({"deviceList": ["U1"]}))
            if cmd[:2] == ["ios", "list"]
            else (0, json.dumps([
                {"CFBundleIdentifier": "com.example.ios", "CFBundleShortVersionString": "1.1.0", "CFBundleVersion": "39"},
                {"CFBundleIdentifier": ios_target["prebuiltWDABundleId"], "CFBundleShortVersionString": "1.0", "CFBundleVersion": "1"},
            ]))
        )
        self.assertTrue(validate_config.app_installed_on_device(ios_target, shell=ios_shell, which=lambda n: "/bin/" + n))


if __name__ == "__main__":
    unittest.main()
