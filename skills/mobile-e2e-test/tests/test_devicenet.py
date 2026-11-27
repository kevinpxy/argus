import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import devicenet  # noqa: E402


class FakeAdb:
    def __init__(self, readback=None):
        self.proxy = ":0"
        self.readback = readback
        self.calls = []

    def __call__(self, cmd):
        self.calls.append(cmd)
        if cmd[4:7] == ["settings", "put", "global"]:
            self.proxy = cmd[-1]
        if cmd[4:7] == ["settings", "get", "global"]:
            return 0, (self.readback or self.proxy) + "\n"
        return 0, ""


class DeviceNetTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run_dir = Path(tmp.name)
        self.android = {"platform": "android", "deviceId": "A1"}
        self.proxy = {"host": "192.0.2.10", "port": 8080, "caInstalled": True}

    def capabilities(self):
        path = self.run_dir / "capabilities.json"
        return json.loads(path.read_text())["available"] if path.is_file() else []

    def test_set_proxy_reads_back_and_enables_network_capabilities(self):
        adb = FakeAdb()
        report = devicenet.set_proxy(self.run_dir, self.android, self.proxy, adb)
        self.assertEqual(report["status"], "SET")
        self.assertEqual(adb.proxy, "192.0.2.10:8080")
        self.assertEqual(self.capabilities(), ["network-fault", "network-observe"])
        record = json.loads((self.run_dir / "evidence/network/device-proxy.json").read_text())
        self.assertEqual((record["previous"], record["readback"]), (":0", "192.0.2.10:8080"))

    def test_without_ca_only_plain_http_observation_is_unproven(self):
        report = devicenet.set_proxy(self.run_dir, self.android, dict(self.proxy, caInstalled=False), FakeAdb())
        self.assertEqual(report["status"], "SET")
        self.assertEqual(self.capabilities(), [])
        self.assertIn("CA certificate not installed", report["warnings"][0])

    def test_readback_mismatch_blocks(self):
        report = devicenet.set_proxy(self.run_dir, self.android, self.proxy, FakeAdb(readback="other:1"))
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(self.capabilities(), [])

    def test_clear_restores_previous_setting_and_drops_capabilities(self):
        adb = FakeAdb()
        devicenet.set_proxy(self.run_dir, self.android, self.proxy, adb)
        (self.run_dir / "capabilities.json").write_text(json.dumps({"available": ["ui", "network-observe", "network-fault"]}))
        report = devicenet.clear_proxy(self.run_dir, self.android, adb)
        self.assertEqual((report["status"], adb.proxy), ("RESTORED", ":0"))
        self.assertEqual(self.capabilities(), ["ui"])

    def test_network_modes_map_to_adb_and_restore(self):
        adb = FakeAdb()
        devicenet.network(self.android, "offline", adb)
        devicenet.network(self.android, "online", adb)
        devicenet.network(self.android, "airplane", adb)
        devicenet.network(self.android, "online", adb)
        shells = [" ".join(c[4:]) for c in adb.calls]
        self.assertEqual(shells, ["svc wifi disable", "svc data disable", "cmd connectivity airplane-mode disable",
                                  "cmd connectivity airplane-mode disable", "svc wifi enable", "svc data enable",
                                  "cmd connectivity airplane-mode enable",
                                  "cmd connectivity airplane-mode disable", "svc wifi enable", "svc data enable"])

    def test_ios_is_manual(self):
        ios = {"platform": "ios", "deviceId": "U1"}
        self.assertEqual(devicenet.set_proxy(self.run_dir, ios, self.proxy, FakeAdb())["status"], "MANUAL")
        self.assertEqual(devicenet.network(ios, "offline", FakeAdb())["status"], "MANUAL")

    def test_cli_requires_user_consent(self):
        config = self.run_dir / "mobile-private.json"
        config.write_text(json.dumps({"targets": [self.android], "proxy": self.proxy}))
        self.assertEqual(devicenet.main(["set-proxy", str(config), str(self.run_dir), "--device", "A1"],
                                        FakeAdb(), tcp_check=lambda *_: True), 2)
        self.assertEqual(devicenet.main(["set-proxy", str(config), str(self.run_dir), "--device", "A1",
                                         "--user-consented"], FakeAdb(), tcp_check=lambda *_: True), 0)

    def test_set_proxy_blocks_when_proxy_not_listening_or_unconfigured(self):
        adb = FakeAdb()
        report = devicenet.set_proxy(self.run_dir, self.android, self.proxy, adb, tcp_check=lambda *_: False)
        self.assertEqual(report["status"], "BLOCKED")
        self.assertIn("not listening", report["reason"])
        self.assertEqual(adb.calls, [])
        self.assertEqual(self.capabilities(), [])

        missing = devicenet.set_proxy(self.run_dir, self.android, None, adb, tcp_check=lambda *_: True)
        self.assertEqual(missing["status"], "BLOCKED")
        self.assertIn("not configured", missing["reason"])

    def test_set_proxy_blocks_android_7_apk_without_user_ca_trust(self):
        apk = self.run_dir / "app.apk"
        apk.write_bytes(b"apk")
        manifest = ("      E: uses-sdk (line=7)\n"
                    "        A: http://schemas.android.com/apk/res/android:targetSdkVersion(0x01010270)=36\n"
                    "      E: application (line=114)\n")
        target = {**self.android, "appPath": str(apk)}
        config = self.run_dir / "mobile-private.json"
        config.write_text(json.dumps({"targets": [target], "proxy": self.proxy,
                                      "service": {"baseUrl": "https://api.example.test"}}))

        class AdbAndAapt(FakeAdb):
            def __call__(self, cmd):
                if cmd[0] == "aapt2":
                    self.calls.append(cmd)
                    return 0, manifest
                return super().__call__(cmd)

        shell = AdbAndAapt()
        code = devicenet.main(["set-proxy", str(config), str(self.run_dir), "--device", "A1", "--user-consented"],
                              shell=shell, tcp_check=lambda *_: True, aapt="aapt2")
        self.assertEqual(code, 2)
        self.assertEqual(shell.proxy, ":0")
        self.assertEqual(self.capabilities(), [])

        # --system-ca overrides the user-CA APK block on rooted devices.
        code = devicenet.main(["set-proxy", str(config), str(self.run_dir), "--device", "A1",
                               "--user-consented", "--system-ca"],
                              shell=shell, tcp_check=lambda *_: True, aapt="aapt2")
        self.assertEqual(code, 0)
        self.assertEqual(self.capabilities(), ["network-fault", "network-observe"])


if __name__ == "__main__":
    unittest.main()
