import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/wda.py"
FAKE_IOS = """#!{python}
import http.server, sys, time
args = sys.argv[1:]
open({calls!r}, "a").write(" ".join(args) + "\\n")
if args[0] == "runwda":
    print("runwda " + ("failed: developer mode disabled" if {fail} else "started"), flush=True)
    sys.exit(1) if {fail} else time.sleep(600)
if args[0] == "forward" and not {fail}:
    class Status(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200); self.end_headers(); self.wfile.write(b'{{"value": {{"ready": true}}}}')
        def log_message(self, *a): pass
    http.server.HTTPServer(("127.0.0.1", int(args[-2])), Status).serve_forever()
time.sleep(600)
"""


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class WdaTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.run_dir = self.root / "run"
        self.run_dir.mkdir()
        self.port = free_port()
        self.calls = self.root / "calls.txt"
        self.config = self.root / "mobile-private.json"
        self.config.write_text(json.dumps({"targets": [
            {"platform": "ios", "deviceId": "U1", "wdaLocalPort": self.port, "prebuiltWDABundleId": "com.corp.wda"},
            {"platform": "ios", "deviceId": "U2", "wdaLocalPort": free_port(), "derivedDataPath": "/wda"}]}))

    def fake(self, fail=False):
        path = self.root / "ios"
        path.write_text(FAKE_IOS.format(python=sys.executable, calls=str(self.calls), fail=fail))
        path.chmod(0o755)
        return str(path)

    def call(self, *args):
        result = subprocess.run([sys.executable, "-B", str(SCRIPT), *args], capture_output=True, text=True, timeout=60)
        return result.returncode, json.loads(result.stdout)

    def test_start_launches_prebuilt_wda_and_stop_releases_it(self):
        code, report = self.call("start", str(self.config), str(self.run_dir), "--device", "U1", "--ios", self.fake())
        self.addCleanup(self.call, "stop", str(self.run_dir), "--device", "U1")
        self.assertEqual((code, report["status"]), (0, "STARTED"), report)
        self.assertEqual(report["webDriverAgentUrl"], f"http://127.0.0.1:{self.port}")
        calls = self.calls.read_text()
        self.assertIn("runwda --bundleid=com.corp.wda --testrunnerbundleid=com.corp.wda "
                      "--xctestconfig=WebDriverAgentRunner.xctest --udid=U1", calls)
        self.assertIn(f"forward --udid=U1 {self.port} 8100", calls)
        self.assertIn("runwda started", (self.run_dir / report["logRef"]).read_text())
        self.assertEqual(self.call("start", str(self.config), str(self.run_dir), "--device", "U1",
                                   "--ios", self.fake())[1]["status"], "REUSED")
        code, stopped = self.call("stop", str(self.run_dir), "--device", "U1")
        self.assertEqual((code, stopped["status"]), (0, "STOPPED"))
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", self.port), timeout=1).close()
        self.assertEqual(self.call("stop", str(self.run_dir), "--device", "U1")[1]["status"], "NOT_RUNNING")

    def test_failed_wda_is_blocked_with_log_and_hints(self):
        code, report = self.call("start", str(self.config), str(self.run_dir), "--device", "U1",
                                 "--ios", self.fake(fail=True), "--timeout", "3")
        self.assertEqual((code, report["status"]), (2, "BLOCKED"))
        self.assertIn("developer mode disabled", (self.run_dir / report["logRef"]).read_text())
        self.assertTrue(any("tunnel" in hint for hint in report["hints"]))
        self.assertFalse((self.run_dir / "evidence/wda/U1.json").exists())

    def test_only_prebuilt_targets_and_installed_go_ios(self):
        code, report = self.call("start", str(self.config), str(self.run_dir), "--device", "U2", "--ios", self.fake())
        self.assertEqual((code, report["status"]), (2, "BLOCKED"))
        self.assertIn("prebuiltWDABundleId", report["reason"])
        code, report = self.call("start", str(self.config), str(self.run_dir), "--device", "U1",
                                 "--ios", str(self.root / "none"))
        self.assertEqual((code, report["status"]), (2, "BLOCKED"))
        self.assertIn("go-ios not found", report["reason"])


if __name__ == "__main__":
    unittest.main()
