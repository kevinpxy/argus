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

    def test_restart_terminates_orphaned_forward_after_runwda_dies(self):
        orphan = subprocess.Popen(
            [sys.executable, "-c",
             f"import socket, time; s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); "
             f"s.bind(('127.0.0.1', {self.port})); s.listen(1); time.sleep(600)"],
            start_new_session=True,
        )
        self.addCleanup(lambda: orphan.poll() is None and orphan.kill())
        # Wait until orphan is listening on self.port (accepts TCP, never serves /status 200).
        import time
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.5):
                    break
            except OSError:
                time.sleep(0.05)
        state = self.run_dir / "evidence/wda/U1.json"
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps({
            "pids": [999999, orphan.pid],
            "webDriverAgentUrl": f"http://127.0.0.1:{self.port}",
            "logRef": "evidence/wda/U1.log",
        }))
        code, report = self.call("start", str(self.config), str(self.run_dir), "--device", "U1",
                                 "--ios", self.fake(), "--settle", "0.2")
        self.addCleanup(self.call, "stop", str(self.run_dir), "--device", "U1")
        self.assertEqual((code, report["status"]), (0, "STARTED"), report)
        orphan.wait(timeout=5)
        self.assertIsNotNone(orphan.poll())

    def test_transient_status_then_drop_blocks_with_usb_unstable_diagnosis(self):
        script = self.root / "ios-usb-drop"
        state_file = self.root / "probe-count.txt"
        script.write_text(f"""#!{sys.executable}
import http.server, json, sys, time
from pathlib import Path
args = sys.argv[1:]
if args[:1] == ["list"]:
    p = Path({str(state_file)!r})
    n = int(p.read_text()) if p.exists() else 0
    p.write_text(str(n + 1))
    print(json.dumps({{"deviceList": ["U1"] if n == 0 else []}}))
    sys.exit(0)
if args[:2] == ["tunnel", "ls"]:
    print("[]")
    sys.exit(0)
if args[:1] == ["runwda"]:
    time.sleep(0.4)
    print(json.dumps({{"level": "ERROR", "msg": "Failed running WDA",
                      "error": "lost connection to testmanagerd. the test-runner may have been killed"}}), flush=True)
    sys.exit(1)
if args[:1] == ["forward"]:
    class Status(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200); self.end_headers(); self.wfile.write(b'{{"value": {{"ready": true}}}}')
        def log_message(self, *a): pass
    http.server.HTTPServer(("127.0.0.1", int(args[-2])), Status).serve_forever()
""")
        script.chmod(0o755)
        code, report = self.call("start", str(self.config), str(self.run_dir), "--device", "U1",
                                 "--ios", str(script), "--timeout", "5", "--settle", "1.0",
                                 "--diag-interval", "0.05")
        self.assertEqual((code, report["status"]), (2, "BLOCKED"), report)
        self.assertEqual(report.get("diagnosis", {}).get("kind"), "usb_unstable", report)
        self.assertIn("USB", report["reason"])
        self.assertFalse((self.run_dir / "evidence/wda/U1.json").exists())

    def test_flapping_tunnel_with_stable_usb_diagnoses_tunnel_unstable(self):
        script = self.root / "ios-tun-flap"
        state_file = self.root / "tun-count.txt"
        script.write_text(f"""#!{sys.executable}
import json, sys
from pathlib import Path
args = sys.argv[1:]
if args[:1] == ["list"]:
    print(json.dumps({{"deviceList": ["U1"]}}))
    sys.exit(0)
if args[:2] == ["tunnel", "ls"]:
    p = Path({str(state_file)!r})
    n = int(p.read_text()) if p.exists() else 0
    p.write_text(str(n + 1))
    samples = [
        [{{"udid": "U1", "address": "fd00::1", "rsdPort": 54001}}],
        [],
        [{{"udid": "U1", "address": "fd00::2", "rsdPort": 54002}}],
    ]
    print(json.dumps(samples[n % len(samples)]))
    sys.exit(0)
if args[:1] == ["runwda"]:
    print(json.dumps({{"level": "ERROR", "msg": "Failed running WDA", "error": "lost connection to testmanagerd"}}),
          flush=True)
    sys.exit(1)
""")
        script.chmod(0o755)
        code, report = self.call("start", str(self.config), str(self.run_dir), "--device", "U1",
                                 "--ios", str(script), "--timeout", "3", "--settle", "0.1",
                                 "--diag-interval", "0.05")
        self.assertEqual((code, report["status"]), (2, "BLOCKED"), report)
        self.assertEqual(report.get("diagnosis", {}).get("kind"), "tunnel_unstable", report)
        self.assertIn("tunnel", report["reason"].lower())

    def test_missing_tunnel_log_diagnoses_tunnel_missing_without_sampling(self):
        script = self.root / "ios-no-tun"
        script.write_text(f"""#!{sys.executable}
import json, sys
args = sys.argv[1:]
if args[:1] == ["runwda"]:
    print(json.dumps({{"level": "ERROR", "msg": "Failed running WDA",
                      "error": "missing tunnel address and RSD port. To start the tunnel, run `ios tunnel start`"}}),
          flush=True)
    sys.exit(1)
""")
        script.chmod(0o755)
        code, report = self.call("start", str(self.config), str(self.run_dir), "--device", "U1",
                                 "--ios", str(script), "--timeout", "3")
        self.assertEqual((code, report["status"]), (2, "BLOCKED"), report)
        self.assertEqual(report.get("diagnosis", {}).get("kind"), "tunnel_missing", report)

    def test_start_strips_proxy_env_for_go_ios_subprocesses(self):
        import os

        seen = self.root / "env-seen.txt"
        script = self.root / "ios-env-check"
        script.write_text(f"""#!{sys.executable}
import http.server, os, sys, time
from pathlib import Path
args = sys.argv[1:]
leaked = [k for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy") if k in os.environ]
with Path({str(seen)!r}).open("a") as out:
    out.write(args[0] + ":" + ",".join(leaked) + "\\n")
if args[:1] == ["runwda"]:
    time.sleep(600)
if args[:1] == ["forward"]:
    class Status(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200); self.end_headers(); self.wfile.write(b'{{"value": {{"ready": true}}}}')
        def log_message(self, *a): pass
    http.server.HTTPServer(("127.0.0.1", int(args[-2])), Status).serve_forever()
""")
        script.chmod(0o755)
        env = {**os.environ, "HTTP_PROXY": "http://127.0.0.1:7897", "HTTPS_PROXY": "http://127.0.0.1:7897"}
        result = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "start", str(self.config), str(self.run_dir),
             "--device", "U1", "--ios", str(script), "--settle", "0.1"],
            capture_output=True, text=True, timeout=60, env=env,
        )
        self.addCleanup(self.call, "stop", str(self.run_dir), "--device", "U1")
        report = json.loads(result.stdout)
        self.assertEqual((result.returncode, report["status"]), (0, "STARTED"), report)
        lines = [line.strip() for line in seen.read_text().splitlines() if line.strip()]
        self.assertTrue(lines)
        for line in lines:
            self.assertTrue(line.endswith(":"), f"proxy env leaked to go-ios: {line}")


if __name__ == "__main__":
    unittest.main()
