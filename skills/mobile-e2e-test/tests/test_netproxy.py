import json
from pathlib import Path
import subprocess
import sys
import tempfile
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
    ],
    "redact": {"keys": ["memberNo"], "patterns": ["SN-\\d+"]},
}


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

    def test_rules_reject_fault_without_case_scope_or_effect(self):
        bad = dict(RULES, faults=[{"match": {"host": "h", "path": "/"}, "status": 500}])
        path = self.run_dir / "bad.json"
        path.write_text(json.dumps(bad))
        with self.assertRaisesRegex(ValueError, "faults\\[0\\].cases"):
            netproxy.load_rules(path)
        path.write_text(json.dumps(dict(RULES, faults=[{"match": {"host": "h", "path": "/"}, "cases": ["C"]}])))
        with self.assertRaisesRegex(ValueError, "faults\\[0\\]: exactly one of"):
            netproxy.load_rules(path)

    def test_fault_applies_only_to_listed_case_and_full_path_match(self):
        self.assertEqual(netproxy.fault_for(self.rules, "C-2", "GET", "api.example.test", "/v1/items")["status"], 503)
        self.assertIsNone(netproxy.fault_for(self.rules, "C-1", "GET", "api.example.test", "/v1/items"))
        self.assertIsNone(netproxy.fault_for(self.rules, "C-2", "GET", "api.example.test", "/v1/items/extra"))
        self.assertEqual(netproxy.fault_for(self.rules, "C-3", "POST", "api.example.test", "/v1/items/7")["delayMs"], 2000)

    def test_redaction_covers_default_and_configured_keys_and_patterns(self):
        clean = netproxy.redact(exchange(), self.rules["redact"])
        text = json.dumps(clean)
        for secret in ("abc", "Bearer x", "M9", "SN-123", "13800001111"):
            self.assertNotIn(secret, text)
        self.assertEqual(clean["query"]["page"], "1")
        self.assertEqual(clean["requestHeaders"]["Accept"], "json")

    def test_record_and_summary_by_case(self):
        netproxy.record(self.run_dir, self.rules, "C-1", exchange())
        netproxy.record(self.run_dir, self.rules, "C-1", exchange(query={"page": "2"}, startedAt=101.0, endedAt=101.5))
        netproxy.record(self.run_dir, self.rules, "C-1", exchange(path="/v1/other"))
        netproxy.record(self.run_dir, self.rules, "", exchange())
        lines = (self.run_dir / "evidence/network/C-1.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 3)
        self.assertNotIn("abc", "".join(lines))
        summary = netproxy.summary(self.run_dir, "C-1")
        self.assertEqual(summary["list"]["count"], 2)
        self.assertEqual(summary["list"]["durationsMs"], [250, 500])
        self.assertEqual([q["page"] for q in summary["list"]["queries"]], ["1", "2"])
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


if __name__ == "__main__":
    unittest.main()
