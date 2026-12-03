import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import appium_server  # noqa: E402
import devicenet  # noqa: E402
import iossettings  # noqa: E402
import netproxy  # noqa: E402
from test_iossettings import FakeSettingsDevice  # noqa: E402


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
        self.ios = {"platform": "ios", "deviceId": "U1", "wdaLocalPort": 8100}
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
        for mode in ("offline", "online", "airplane", "online"):
            devicenet.network(self.run_dir, self.android, mode, adb)
        shells = [" ".join(c[4:]) for c in adb.calls]
        self.assertEqual(shells, ["svc wifi disable", "svc data disable", "cmd connectivity airplane-mode disable",
                                  "cmd connectivity airplane-mode disable", "svc wifi enable", "svc data enable",
                                  "cmd connectivity airplane-mode enable",
                                  "cmd connectivity airplane-mode disable", "svc wifi enable", "svc data enable"])

    def ios_device(self, reaches_proxy=True, trusts_ca=True, **state):
        device = FakeSettingsDevice(**state)

        def proxy_sees(url):
            if url.startswith("https://") and not trusts_ca:
                return
            if reaches_proxy and device.proxy["mode"] == "manual":
                path = self.run_dir / netproxy.probes_ref(self.run_dir)
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("a") as out:
                    out.write(json.dumps({"token": url.rsplit("/", 1)[1]}) + "\n")

        device.on_url = proxy_sees
        return device, (lambda target: iossettings.Wda(target["wdaLocalPort"], request=device))

    def test_ios_proxy_is_set_through_settings_and_proven_by_safari_probe(self):
        device, wda = self.ios_device()
        report = devicenet.set_proxy(self.run_dir, self.ios, self.proxy, None, tcp_check=lambda *_: True, wda=wda)
        self.assertEqual((report["status"], report["readback"]), ("SET", "manual"), report)
        self.assertEqual(device.proxy, {"mode": "manual", "host": "192.0.2.10", "port": "8080"})
        self.assertEqual(device.opened, [f"http://{netproxy.PROBE_HOST}/{report['probe']}",
                                         f"https://{netproxy.PROBE_HOST}/{report['tlsProbe']}"])
        self.assertEqual(self.capabilities(), ["network-fault", "network-observe"])

        again = devicenet.set_proxy(self.run_dir, self.ios, self.proxy, None, tcp_check=lambda *_: True, wda=wda)
        self.assertEqual(again["status"], "SET")
        restored = devicenet.clear_proxy(self.run_dir, self.ios, None, wda=wda)
        self.assertEqual((restored["status"], device.proxy["mode"]), ("RESTORED", "off"))
        self.assertEqual(self.capabilities(), [])

    def test_ios_proxy_blocks_when_probe_never_reaches_proxy(self):
        device, wda = self.ios_device(reaches_proxy=False)
        report = devicenet.set_proxy(self.run_dir, self.ios, self.proxy, None, tcp_check=lambda *_: True, wda=wda,
                                     probe_wait=0.1)
        self.assertEqual(report["status"], "BLOCKED")
        self.assertIn("probe", report["reason"])
        self.assertEqual(self.capabilities(), [])
        self.assertTrue((self.run_dir / devicenet.record_ref(self.run_dir)).is_file(), "record kept so clear-proxy can restore")
        devicenet.clear_proxy(self.run_dir, self.ios, None, wda=wda)
        self.assertEqual(device.proxy["mode"], "off")

    def test_ios_proxy_blocks_and_guides_ca_install_when_https_probe_is_untrusted(self):
        device, wda = self.ios_device(trusts_ca=False)
        report = devicenet.set_proxy(self.run_dir, self.ios, self.proxy, None, tcp_check=lambda *_: True, wda=wda,
                                     probe_wait=0.1)
        self.assertEqual(report["status"], "BLOCKED")
        self.assertIn("does not trust the mitmproxy CA", report["reason"])
        self.assertEqual(report["userActionRequired"], devicenet.IOS_CA_STEPS)
        self.assertEqual(device.opened[-1], devicenet.CA_DOWNLOAD_URL)
        self.assertEqual(device.proxy["mode"], "manual", "proxy stays set so the probe host can serve the profile")
        self.assertEqual(self.capabilities(), [])
        self.assertTrue((self.run_dir / devicenet.record_ref(self.run_dir)).is_file(), "record kept so clear-proxy can restore")

    def test_ios_proxy_blocks_when_wda_is_down(self):
        class Down:
            def ready(self):
                return False

        report = devicenet.set_proxy(self.run_dir, self.ios, self.proxy, None, tcp_check=lambda *_: True,
                                     wda=lambda target: Down())
        self.assertEqual(report["status"], "BLOCKED")
        self.assertIn("wda.py start", report["reason"])

    def test_ios_airplane_and_offline_return_online(self):
        device, wda = self.ios_device()
        spawned = []

        def spawn(cmd, log):
            spawned.append(cmd)
            return subprocess.Popen(["sleep", "30"], start_new_session=True).pid

        listing = lambda cmd: (0, json.dumps(["SlowNetworkCondition", "SlowNetwork100PctLoss"]))
        self.assertEqual(devicenet.network(self.run_dir, self.ios, "airplane", listing, wda=wda)["status"], "SET")
        self.assertEqual(device.airplane, "1")
        self.assertEqual(devicenet.network(self.run_dir, self.ios, "online", listing, wda=wda)["status"], "SET")
        self.assertEqual(device.airplane, "0")

        offline = devicenet.network(self.run_dir, self.ios, "offline", listing, wda=wda, spawn_process=spawn)
        self.assertEqual(offline["status"], "SET")
        self.assertEqual(spawned, [["ios", "devicestate", "enable", "SlowNetworkCondition", "SlowNetwork100PctLoss",
                                    "--udid=U1"]])
        state = self.run_dir / devicenet.ios_network_ref(self.run_dir, "U1")
        pid = json.loads(state.read_text())["conditionPid"]
        devicenet.network(self.run_dir, self.ios, "online", listing, wda=wda)
        self.assertFalse(appium_server.pid_alive(pid))
        self.assertFalse(state.exists())

    def test_ios_offline_blocks_when_loss_profile_missing(self):
        _, wda = self.ios_device()
        report = devicenet.network(self.run_dir, self.ios, "offline", lambda cmd: (0, "[]"), wda=wda,
                                   spawn_process=lambda *a: self.fail("must not spawn"))
        self.assertEqual(report["status"], "BLOCKED")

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
