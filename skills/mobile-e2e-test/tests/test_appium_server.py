import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/appium_server.py"
FAKE = """#!{python}
import http.server, sys
args = sys.argv[1:]
port = int(args[args.index("--port") + 1])
log = open(args[args.index("--log") + 1], "a")
if {fail}:
    log.write("cannot start: driver missing\\n"); log.flush(); sys.exit(1)
class Status(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        log.write("GET " + self.path + "\\n"); log.flush()
        self.send_response(200); self.end_headers(); self.wfile.write(b'{{"value": {{"ready": true}}}}')
    def log_message(self, *a): pass
http.server.HTTPServer(("127.0.0.1", port), Status).serve_forever()
"""


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class AppiumServerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.run_dir = self.root / "run"
        self.run_dir.mkdir()
        self.port = free_port()
        self.config = self.root / "mobile-private.json"
        self.config.write_text(json.dumps({"appium": {"serverUrl": f"http://127.0.0.1:{self.port}"}}))

    def fake(self, fail=False):
        path = self.root / ("appium-fail" if fail else "appium")
        path.write_text(FAKE.format(python=sys.executable, fail=fail))
        path.chmod(0o755)
        return path

    def call(self, *args, env=None):
        result = subprocess.run([sys.executable, "-B", str(SCRIPT), *args], capture_output=True, text=True,
                                timeout=60, env=env)
        return result.returncode, json.loads(result.stdout)

    def test_start_records_log_evidence_and_stop_only_kills_own_server(self):
        code, report = self.call("start", str(self.config), str(self.run_dir), "--appium", str(self.fake()))
        self.addCleanup(self.call, "stop", str(self.run_dir))
        self.assertEqual((code, report["status"]), (0, "STARTED"), report)
        self.assertEqual(report["logRef"], "evidence/appium/server.log")
        self.assertIn("GET /status", (self.run_dir / report["logRef"]).read_text())
        code, again = self.call("start", str(self.config), str(self.run_dir), "--appium", str(self.fake()))
        self.assertEqual(again["status"], "REUSED")
        code, stopped = self.call("stop", str(self.run_dir))
        self.assertEqual((code, stopped["status"]), (0, "STOPPED"))
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", self.port), timeout=1).close()
        self.assertEqual(self.call("stop", str(self.run_dir))[1]["status"], "NOT_RUNNING")

    def test_failed_start_is_blocked_with_log_ref(self):
        code, report = self.call("start", str(self.config), str(self.run_dir), "--appium", str(self.fake(True)),
                                 "--timeout", "5")
        self.assertEqual((code, report["status"]), (2, "BLOCKED"))
        self.assertIn("driver missing", (self.run_dir / report["logRef"]).read_text())

    def test_missing_appium_binary_is_blocked(self):
        code, report = self.call("start", str(self.config), str(self.run_dir), "--appium", str(self.root / "none"))
        self.assertEqual((code, report["status"]), (2, "BLOCKED"))
        self.assertIn("appium not found", report["reason"])

    def test_android_target_without_android_sdk_env_is_blocked_before_start(self):
        import os

        android_cfg = self.root / "android-private.json"
        android_cfg.write_text(json.dumps({
            "appium": {"serverUrl": f"http://127.0.0.1:{self.port}"},
            "targets": [{"platform": "android", "deviceId": "A1", "appId": "com.example.app"}],
        }))
        clean_env = {k: v for k, v in os.environ.items() if k not in ("ANDROID_HOME", "ANDROID_SDK_ROOT")}
        code, report = self.call("start", str(android_cfg), str(self.run_dir), "--appium", str(self.fake()),
                                 env=clean_env)
        self.assertEqual((code, report["status"]), (2, "BLOCKED"))
        self.assertIn("ANDROID_HOME", report["reason"])
        self.assertIn("ANDROID_SDK_ROOT", report["reason"])
        self.assertFalse((self.run_dir / "evidence/appium/server.json").exists())

        for key in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
            with self.subTest(env_key=key):
                env_with_sdk = {**clean_env, key: "/fake/android/sdk"}
                code, started = self.call("start", str(android_cfg), str(self.run_dir), "--appium", str(self.fake()),
                                          env=env_with_sdk)
                self.addCleanup(self.call, "stop", str(self.run_dir))
                self.assertEqual((code, started["status"]), (0, "STARTED"), started)
                self.assertEqual(self.call("stop", str(self.run_dir))[0], 0)

        ios_cfg = self.root / "ios-private.json"
        ios_cfg.write_text(json.dumps({
            "appium": {"serverUrl": f"http://127.0.0.1:{self.port}"},
            "targets": [{"platform": "ios", "deviceId": "U1", "appId": "com.example.ios"}],
        }))
        code, ios_started = self.call("start", str(ios_cfg), str(self.run_dir), "--appium", str(self.fake()),
                                      env=clean_env)
        self.addCleanup(self.call, "stop", str(self.run_dir))
        self.assertEqual((code, ios_started["status"]), (0, "STARTED"), ios_started)


if __name__ == "__main__":
    unittest.main()
