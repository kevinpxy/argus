import json
import plistlib
import subprocess
import sys
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/ipa_check.py"
FUTURE = datetime.now() + timedelta(days=30)


class IpaCheckTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def ipa(self, profile=None, wda=False):
        path = self.root / "a.ipa"
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("Payload/A.app/Info.plist", plistlib.dumps(
                {"CFBundleIdentifier": "com.x", "CFBundleShortVersionString": "1.0", "CFBundleVersion": "3"}))
            if profile is not None:
                z.writestr("Payload/A.app/embedded.mobileprovision",
                           b"CMS-header" + plistlib.dumps({"ExpirationDate": FUTURE, **profile}) + b"sig")
            if wda:
                z.writestr("Payload/A.app/PlugIns/WebDriverAgentRunner.xctest/Info.plist", b"")
        return path

    def check(self, path, *args):
        done = subprocess.run([sys.executable, "-I", str(SCRIPT), str(path), *args], capture_output=True, text=True)
        return done.returncode, json.loads(done.stdout)

    def test_signing_types_decide_installability(self):
        cases = [({"ProvisionsAllDevices": True}, "enterprise", 0),
                 ({"ProvisionedDevices": ["U1"]}, "ad-hoc", 0),
                 ({"ProvisionedDevices": ["U1"], "Entitlements": {"get-task-allow": True}}, "development", 0),
                 ({}, "app-store", 2), (None, "unsigned", 2)]
        for profile, signing, code in cases:
            result, report = self.check(self.ipa(profile), "--udid", "U1")
            self.assertEqual((result, report["signing"]), (code, signing), report)
        self.assertEqual(report["version"], ["1.0", "3"])

    def test_unregistered_udid_expired_profile_and_wda_flag(self):
        code, report = self.check(self.ipa({"ProvisionedDevices": ["U1"]}), "--udid", "U2")
        self.assertEqual(code, 2)
        self.assertIn("UDID not in provisioning profile", report["reasons"][0])
        code, report = self.check(self.ipa({"ProvisionsAllDevices": True,
                                            "ExpirationDate": datetime(2020, 1, 1)}, wda=True))
        self.assertEqual((code, report["reasons"], report["isWDA"]), (2, ["provisioning profile expired"], True))


if __name__ == "__main__":
    unittest.main()
