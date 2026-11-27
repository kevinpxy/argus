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


if __name__ == "__main__":
    unittest.main()
