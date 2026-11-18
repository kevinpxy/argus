import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "scripts"))
import decisions
import jev


class FormalRoutingTest(unittest.TestCase):
    @staticmethod
    def request(evidence, instance="formal_verification"):
        return {
            "state": {"subjects": {instance: {
                "evidence": evidence, "evidenceHash": jev.evidence_hash(evidence)}}},
            "questions": {instance: {"questionId": "formal_verification", "subject": "S1"}},
        }

    evidence = {
        "scenarioId": "S1", "acceptance": "One entry per submitted request",
        "stateAndOperations": "A pending request can be returned or resubmitted.",
        "concurrentActors": "The contract does not specify whether reviewers can act simultaneously.",
        "retriesAndDuplicates": "The contract does not specify any retry trigger or count.",
        "outOfOrderOrLateEvents": "The protocol rejects updates for closed tasks.",
        "failureRecovery": "A failed save keeps the task pending.",
        "sourceRef": "PRD 4.2 and workflow contract 3.1",
    }

    def test_probability_boundaries(self):
        question = decisions.DEFINITIONS["questions"]["formal_verification"]
        for value, expected in [(0, "no"), (.2, "no"), (.2001, "host-analysis"),
                                (.5, "host-analysis"), (.7999, "host-analysis"),
                                (.8, "yes"), (1, "yes")]:
            with self.subTest(value=value):
                self.assertEqual(decisions.route(
                    {"noul": value, "probabilityKind": "calibrated"}, question
                )["route"], expected)
        self.assertEqual(decisions.route({"noul": 1}, question)["route"], "host-analysis")
        for value in [float("nan"), -1, 2, True]:
            with self.assertRaises(ValueError):
                decisions.route({"noul": value, "probabilityKind": "calibrated"}, question)

    def test_payload_uses_registered_criteria(self):
        question = decisions.DEFINITIONS["questions"]["formal_verification"]
        payload, _ = jev.build_request(self.request(self.evidence))
        sent = payload["questions"]["formal_verification"]
        self.assertEqual(sent["type"], "noul")
        self.assertEqual(sent["criteria"], question["criteria"])
        self.assertIn("S1", sent["instructions"])

    def test_missing_interleaving_evidence_is_rejected_before_send(self):
        for field in ("concurrentActors", "retriesAndDuplicates",
                      "outOfOrderOrLateEvents", "failureRecovery"):
            with self.subTest(field=field):
                evidence = dict(self.evidence)
                del evidence[field]
                with self.assertRaisesRegex(ValueError, field):
                    jev.build_request(self.request(evidence, "formal-S1"))

    def test_cli_rejects_stale_or_missing_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "input.json"
            for version, answer in [("1.3.0", {"noul": .9}),
                                    (decisions.DEFINITIONS["questionSetVersion"], {})]:
                source.write_text(json.dumps({"schemaVersion": 1,
                    "questionSetVersion": version,
                    "answers": {"formal_verification": {**answer, "probabilityKind": "calibrated"}}}))
                result = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/decisions.py"),
                                         str(source)], capture_output=True, text=True)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(json.loads(result.stdout)["status"], "BLOCKED")


if __name__ == "__main__":
    unittest.main()
