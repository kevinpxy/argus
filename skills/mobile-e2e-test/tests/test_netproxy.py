import asyncio
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import netproxy  # noqa: E402

RULES = {
    "schemaVersion": 1,
    "observe": [{"name": "list", "host": "api.example.test", "path": "/v1/items", "method": "GET"}],
    "faults": [
        {"match": {"host": "api.example.test", "path": "/v1/items"}, "cases": ["C-2"], "status": 503, "body": "busy"},
        {"match": {"host": "api.example.test", "path": "/v1/items/\\d+"}, "cases": ["C-3"], "delayMs": 2000},
        {"match": {"host": "api.example.test", "path": "/v1/items"}, "cases": ["C-4"], "onRequests": [1], "status": 503},
        {"match": {"host": "api.example.test", "path": "/v1/items"}, "cases": ["C-5"], "onRequests": [2], "status": 500},
    ],
    "redact": {"keys": ["memberNo"], "patterns": ["SN-\\d+"]},
}

FAKE_MITMDUMP = """#!{python}
import signal, sys, time
print("fake mitmdump started:", " ".join(sys.argv[1:]), flush=True)
if {fail}:
    print("startup failed", flush=True)
    sys.exit(1)
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
while True:
    time.sleep(0.1)
"""


def exchange(**overrides):
    base = {"method": "GET", "host": "api.example.test", "path": "/v1/items", "query": {"page": "1", "token": "abc"},
            "requestHeaders": {"Authorization": "Bearer x", "Accept": "json"},
            "requestBody": {"keyword": "SN-123 call 13800001111", "memberNo": "M9"},
            "status": 200, "startedAt": 100.0, "endedAt": 100.25}
    base.update(overrides)
    return base


class NetproxyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run_dir = Path(tmp.name)
        (self.run_dir / "network-rules.json").write_text(json.dumps(RULES))
        self.rules = netproxy.load_rules(self.run_dir / "network-rules.json")

    def fake_mitmdump(self, fail=False):
        path = self.run_dir / ("mitmdump-fail" if fail else "mitmdump-ok")
        path.write_text(FAKE_MITMDUMP.format(python=sys.executable, fail=fail))
        path.chmod(0o755)
        return path

    def test_rules_reject_fault_without_case_scope_or_effect(self):
        bad = dict(RULES, faults=[{"match": {"host": "h", "path": "/"}, "status": 500}])
        path = self.run_dir / "bad.json"
        path.write_text(json.dumps(bad))
        with self.assertRaisesRegex(ValueError, "faults\\[0\\].cases"):
            netproxy.load_rules(path)
        path.write_text(json.dumps(dict(RULES, faults=[{"match": {"host": "h", "path": "/"}, "cases": ["C"]}])))
        with self.assertRaisesRegex(ValueError, "faults\\[0\\]: exactly one of"):
            netproxy.load_rules(path)
        for bad_reqs in ([], [0], ["1"]):
            path.write_text(json.dumps(dict(RULES, faults=[
                {"match": {"host": "h", "path": "/"}, "cases": ["C"], "status": 503, "onRequests": bad_reqs}])))
            with self.assertRaisesRegex(ValueError, "faults\\[0\\].onRequests"):
                netproxy.load_rules(path)

    def test_fault_applies_only_to_listed_case_and_full_path_match(self):
        self.assertEqual(netproxy.fault_for(self.rules, "C-2", "GET", "api.example.test", "/v1/items")["status"], 503)
        self.assertIsNone(netproxy.fault_for(self.rules, "C-1", "GET", "api.example.test", "/v1/items"))
        self.assertIsNone(netproxy.fault_for(self.rules, "C-2", "GET", "api.example.test", "/v1/items/extra"))
        self.assertEqual(netproxy.fault_for(self.rules, "C-3", "POST", "api.example.test", "/v1/items/7")["delayMs"], 2000)

    def test_fault_on_requests_supports_fail_then_recover_and_succeed_then_fail(self):
        counts_retry = {}
        first = netproxy.fault_for(self.rules, "C-4", "GET", "api.example.test", "/v1/items", counts_retry)
        second = netproxy.fault_for(self.rules, "C-4", "GET", "api.example.test", "/v1/items", counts_retry)
        self.assertEqual(first["status"], 503)
        self.assertIsNone(second)

        counts_second = {}
        first = netproxy.fault_for(self.rules, "C-5", "GET", "api.example.test", "/v1/items", counts_second)
        second = netproxy.fault_for(self.rules, "C-5", "GET", "api.example.test", "/v1/items", counts_second)
        third = netproxy.fault_for(self.rules, "C-5", "GET", "api.example.test", "/v1/items", counts_second)
        self.assertIsNone(first)
        self.assertEqual(second["status"], 500)
        self.assertIsNone(third)

    def test_addon_resets_request_counts_when_case_marker_changes(self):
        addon = netproxy.ArgusNetwork()
        addon.run_dir = self.run_dir
        addon.rules = self.rules
        addon._last_marker = ("", None)
        addon._case_counts = {("api.example.test", "/v1/items", ""): 2}
        marker = self.run_dir / "evidence/network/current-case"
        marker.parent.mkdir(parents=True)
        marker.write_text("C-4")
        self.assertEqual(addon._active_case(), "C-4")
        self.assertEqual(addon._case_counts, {})
        addon._case_counts[("api.example.test", "/v1/items", "")] = 1
        self.assertEqual(addon._active_case(), "C-4")
        self.assertEqual(addon._case_counts[("api.example.test", "/v1/items", "")], 1)
        marker.write_text("")
        self.assertEqual(addon._active_case(), "")
        self.assertEqual(addon._case_counts, {})

    def test_addon_serves_ca_on_plain_http_probe_host(self):
        # iOS Safari upgrades http://mitm.it to HTTPS, which bypasses the proxy; the probe host stays plain HTTP.
        class Response:
            @staticmethod
            def make(status, content=b"", headers=None):
                return types.SimpleNamespace(status_code=status, content=content, headers=headers or {})

        mitmproxy = types.ModuleType("mitmproxy")
        mitmproxy.http = types.SimpleNamespace(Response=Response)
        self.addCleanup(sys.modules.pop, "mitmproxy", None)
        sys.modules["mitmproxy"] = mitmproxy
        addon = netproxy.ArgusNetwork()
        addon.run_dir = self.run_dir
        addon.ca_cert = self.run_dir / "mitmproxy-ca-cert.pem"
        addon.ca_cert.write_bytes(b"-----BEGIN CERTIFICATE-----")
        flow = types.SimpleNamespace(metadata={}, response=None,
                                     request=types.SimpleNamespace(pretty_host=netproxy.PROBE_HOST, path=netproxy.CA_PATH))
        asyncio.run(addon.request(flow))
        self.assertEqual((flow.response.status_code, flow.response.content), (200, b"-----BEGIN CERTIFICATE-----"))
        self.assertEqual(flow.response.headers["Content-Type"], "application/x-x509-ca-cert")
        self.assertTrue(flow.metadata["argus_probe"], "certificate download stays out of case evidence")
        self.assertFalse((self.run_dir / netproxy.probes_ref(self.run_dir)).exists(), "certificate download is not a probe token")

    def test_redaction_covers_default_and_configured_keys_and_patterns(self):
        clean = netproxy.redact(exchange(), self.rules["redact"])
        text = json.dumps(clean)
        for secret in ("abc", "Bearer x", "M9", "SN-123", "13800001111"):
            self.assertNotIn(secret, text)
        self.assertEqual(clean["query"]["page"], "1")
        self.assertEqual(clean["requestHeaders"]["Accept"], "json")

    def test_record_and_summary_by_case_including_tls_errors(self):
        netproxy.record(self.run_dir, self.rules, "C-1", exchange())
        netproxy.record(self.run_dir, self.rules, "C-1", exchange(query={"page": "2"}, startedAt=101.0, endedAt=101.5))
        netproxy.record(self.run_dir, self.rules, "C-1", exchange(path="/v1/other"))
        netproxy.record(self.run_dir, self.rules, "", exchange())
        netproxy.record_tls_error(self.run_dir, "C-1", "api.example.test", "certificate unknown")
        lines = (self.run_dir / "evidence/network/C-1.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 4)
        self.assertNotIn("abc", "".join(lines))
        summary = netproxy.summary(self.run_dir, "C-1")
        self.assertEqual(summary["list"]["count"], 2)
        self.assertEqual(summary["list"]["durationsMs"], [250, 500])
        self.assertEqual([q["page"] for q in summary["list"]["queries"]], ["1", "2"])
        self.assertEqual(summary["_tlsErrors"], [{"host": "api.example.test", "error": "certificate unknown"}])
        self.assertTrue((self.run_dir / "evidence/network/_unassigned.jsonl").is_file())

    def test_summary_cli(self):
        netproxy.record(self.run_dir, self.rules, "C-1", exchange())
        result = subprocess.run([sys.executable, "-B", str(SCRIPTS / "netproxy.py"), "summary", str(self.run_dir), "C-1"],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["list"]["count"], 1)

    def test_current_case_comes_from_harness_marker(self):
        self.assertEqual(netproxy.current_case(self.run_dir), "")
        (self.run_dir / "evidence/network").mkdir(parents=True)
        (self.run_dir / "evidence/network/current-case").write_text("C-9")
        self.assertEqual(netproxy.current_case(self.run_dir), "C-9")

    def test_start_and_stop_lifecycle_and_blockers(self):
        config = self.run_dir / "mobile-private.json"
        config.write_text(json.dumps({"proxy": {"host": "127.0.0.1", "port": 18080, "caInstalled": True}}))

        # Missing network-rules.json blocks before spawning.
        (self.run_dir / "network-rules.json").unlink()
        code, report = netproxy.start(config, self.run_dir, binary=str(self.fake_mitmdump()), check_tcp=lambda *_: False)
        self.assertEqual((code, report["status"]), (2, "BLOCKED"))
        self.assertIn("network-rules.json", report["reason"])
        (self.run_dir / "network-rules.json").write_text(json.dumps(RULES))

        # Port occupied by unknown process blocks.
        code, report = netproxy.start(config, self.run_dir, binary=str(self.fake_mitmdump()), check_tcp=lambda *_: True)
        self.assertEqual((code, report["status"]), (2, "BLOCKED"))
        self.assertIn("already in use", report["reason"])

        # Missing binary blocks.
        code, report = netproxy.start(config, self.run_dir, binary=str(self.run_dir / "missing"), check_tcp=lambda *_: False)
        self.assertEqual((code, report["status"]), (2, "BLOCKED"))
        self.assertIn("mitmdump not found", report["reason"])

        # Start, reuse, and stop cleanly.
        log_path = self.run_dir / netproxy.log_ref(self.run_dir)
        tcp_up = lambda h, p: log_path.is_file() and "fake mitmdump started:" in log_path.read_text()
        code, started = netproxy.start(config, self.run_dir, binary=str(self.fake_mitmdump()), timeout=5, check_tcp=tcp_up)
        self.addCleanup(netproxy.stop, self.run_dir, check_tcp=lambda *_: False)
        self.assertEqual((code, started["status"]), (0, "STARTED"), started)
        self.assertEqual(started["logRef"], netproxy.log_ref(self.run_dir))
        self.assertEqual(started["allowHosts"], ["api.example.test"])
        log_text = log_path.read_text()
        self.assertIn(f"argus_run={self.run_dir.resolve()}", log_text)
        self.assertIn("--allow-hosts (?i)^api\\.example\\.test(:\\d+)?$", log_text)

        code, reused = netproxy.start(config, self.run_dir, binary=str(self.fake_mitmdump()), timeout=5, check_tcp=lambda *_: True)
        self.assertEqual((code, reused["status"]), (0, "REUSED"))
        self.assertEqual(reused["allowHosts"], ["api.example.test"])

        # Updating rule hosts restarts the run-owned proxy with the new allow-hosts scope.
        updated = dict(RULES, observe=RULES["observe"] + [{"name": "auth", "host": "sso.example.test", "path": "/login"}])
        (self.run_dir / "network-rules.json").write_text(json.dumps(updated))
        old_pid = json.loads((self.run_dir / netproxy.state_ref(self.run_dir)).read_text())["pid"]
        tcp_state = {"calls": 0}
        def restart_tcp(h, p):
            tcp_state["calls"] += 1
            return tcp_state["calls"] == 1 or "sso\\.example\\.test" in log_path.read_text()
        code, restarted = netproxy.start(config, self.run_dir, binary=str(self.fake_mitmdump()), timeout=5, check_tcp=restart_tcp)
        self.assertEqual((code, restarted["status"]), (0, "STARTED"), restarted)
        self.assertEqual(restarted["allowHosts"], ["api.example.test", "sso.example.test"])
        self.assertFalse(netproxy._pid_alive(old_pid))
        self.assertIn("--allow-hosts (?i)^sso\\.example\\.test(:\\d+)?$", log_path.read_text())

        pid = json.loads((self.run_dir / netproxy.state_ref(self.run_dir)).read_text())["pid"]
        code, stopped = netproxy.stop(self.run_dir, check_tcp=lambda *_: False)
        self.assertEqual((code, stopped["status"]), (0, "STOPPED"))
        self.assertFalse((self.run_dir / netproxy.state_ref(self.run_dir)).exists())
        self.assertFalse(netproxy._pid_alive(pid))
        self.assertEqual(netproxy.stop(self.run_dir, check_tcp=lambda *_: False)[1]["status"], "NOT_RUNNING")

        # Immediate process crash blocks with logRef.
        code, crashed = netproxy.start(config, self.run_dir, binary=str(self.fake_mitmdump(fail=True)), timeout=3,
                                       check_tcp=lambda *_: False)
        self.assertEqual((code, crashed["status"]), (2, "BLOCKED"))
        self.assertEqual(crashed["logRef"], netproxy.log_ref(self.run_dir))
        self.assertIn("startup failed", log_path.read_text())

    def test_allow_host_patterns_match_only_rule_hosts(self):
        import re
        rules = dict(RULES, faults=[{"match": {"host": "fault.example.test", "path": "/x"}, "cases": ["C-1"], "status": 503}])
        patterns = [re.compile(p) for p in netproxy.allow_host_patterns(rules)]
        matches = lambda target: any(p.search(target) for p in patterns)
        for allowed in ("api.example.test", "api.example.test:443", "API.EXAMPLE.TEST:8443", "fault.example.test:443"):
            self.assertTrue(matches(allowed), allowed)
        for ignored in ("heytapmobi.com:443", "evil-api.example.test:443", "api.example.test.evil.com:443"):
            self.assertFalse(matches(ignored), ignored)


if __name__ == "__main__":
    unittest.main()
