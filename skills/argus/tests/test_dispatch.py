import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "dispatch.py"
sys.path.insert(0, str(SCRIPT.parent))
import dispatch


def snapshot(model="inherit-parent", effort="session", session_effort="high",
             host=None, session_model="unknown", session_provider="unknown",
             binding_provider=None):
    binding = {"mode": "delegate", "model": model, "effort": effort}
    if binding_provider:
        binding["provider"] = binding_provider
    frozen = {"runId": "run-1",
              "config": {"defaultEffort": "session", "roles": {"script_generation": binding}},
              "sessionEffective": {"model": session_model, "provider": session_provider,
                                  "effort": session_effort}}
    if host:
        frozen["host"] = host
    return frozen


def adjustment(revision, previous, digest, overrides, **extra):
    entry = {"revision": revision, "previousRevision": previous, "baseConfigHash": digest,
             "requestedAt": "2026-11-12T00:00:00Z", "requestRef": "chat-1",
             "decisionRef": "decisions/1.json", "capabilityEvidenceRef": "doctor.md",
             "effectiveFrom": f"revision-{revision}", "overrides": overrides}
    entry.update(extra)
    return entry


class DispatchTests(unittest.TestCase):
    def test_inherited_role_omits_model_and_agent_type(self):
        card = dispatch.resolve_role(snapshot(), "script_generation")
        self.assertEqual(card, {"role": "script_generation", "modelParameter": None,
                                "effortParameter": "high", "resolvedEffort": "high",
                                "agentType": None})

    def test_explicit_model_is_passed_through_and_aliases_are_rejected(self):
        card = dispatch.resolve_role(snapshot(model="grok-4", effort="xhigh"), "script_generation")
        self.assertEqual(card["modelParameter"], "grok-4")
        self.assertEqual(card["effortParameter"], "xhigh")
        self.assertIsNone(card["agentType"])
        with self.assertRaisesRegex(ValueError, "model"):
            dispatch.resolve_role(snapshot(model="https://example.test/m"), "script_generation")
        with self.assertRaisesRegex(ValueError, "effort"):
            dispatch.resolve_role(snapshot(effort="not an effort"), "script_generation")

    def test_pi_encodes_effort_as_a_model_suffix_and_drops_the_effort_argument(self):
        card = dispatch.resolve_role(
            snapshot(host="pi", effort="low", session_model="deepseek/model-a",
                     session_provider="UniToken"), "script_generation")
        self.assertEqual(card, {"role": "script_generation",
                                "modelParameter": "UniToken/deepseek/model-a:low",
                                "effortParameter": None, "resolvedEffort": "low",
                                "agentType": None})
        explicit = dispatch.resolve_role(
            snapshot(host="pi", model="vendor/model-b", effort="medium"), "script_generation")
        self.assertEqual(explicit["modelParameter"], "vendor/model-b:medium")
        self.assertIsNone(explicit["effortParameter"])
        qualified = dispatch.resolve_role(
            snapshot(host="pi", model="model-b", effort="medium", binding_provider="vendor"),
            "script_generation")
        self.assertEqual(qualified["modelParameter"], "vendor/model-b:medium")

    def test_pi_keeps_an_already_qualified_model(self):
        card = dispatch.resolve_role(
            snapshot(host="pi", model="vendor/model-b", effort="low",
                     binding_provider="vendor"), "script_generation")
        self.assertEqual(card["modelParameter"], "vendor/model-b:low")

    def test_pi_blocks_when_the_inherited_model_was_never_recorded(self):
        with self.assertRaisesRegex(ValueError, "session model is unknown"):
            dispatch.resolve_role(snapshot(host="pi", effort="medium"), "script_generation")

    def test_pi_leaves_an_unset_level_alone(self):
        card = dispatch.resolve_role(snapshot(host="pi", effort="model-default",
                                              model="vendor/model-b"), "script_generation")
        self.assertEqual(card["modelParameter"], "vendor/model-b")
        self.assertIsNone(card["effortParameter"])

    def test_cli_blocks_a_missing_role_binding(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "argus-model.json"
            path.write_text(json.dumps({"config": {"roles": {}}}), encoding="utf-8")
            result = subprocess.run([sys.executable, str(SCRIPT), str(path), "script_generation"],
                                    capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout)["status"], "BLOCKED")
        self.assertIn("reconfigure setup-argus", json.loads(result.stdout)["reason"])
        self.assertIn("--new-task", json.loads(result.stdout)["reason"])

    def test_every_task_role_can_be_dispatched(self):
        frozen = snapshot()
        frozen["config"]["roles"] = {
            role: {"mode": "delegate", "model": f"vendor/model-{index}",
                   "effort": "low" if index % 2 else "high"}
            for index, role in enumerate(dispatch.ROLE_PURPOSES)}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "argus-model.json"
            path.write_text(json.dumps(frozen), encoding="utf-8")
            for role, binding in frozen["config"]["roles"].items():
                with self.subTest(role=role):
                    result = subprocess.run([sys.executable, str(SCRIPT), str(path), role],
                                            capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stdout)
                    card = json.loads(result.stdout)
                    self.assertEqual(card["role"], role)
                    self.assertEqual(card["modelParameter"], binding["model"])
                    self.assertEqual(card["effortParameter"], binding["effort"])
                    self.assertEqual(card["permissions"], {
                        "targetRepo": "read-only",
                        "allowAppBuild": False,
                        "writeScope": str(Path(tmp).resolve()),
                    })
                    if role == "case_review":
                        self.assertEqual(card.get("forkTurns"), "none")
                    else:
                        self.assertNotIn("forkTurns", card)

    def test_old_frozen_snapshot_is_not_migrated_or_silently_inherited(self):
        frozen = snapshot()
        frozen["config"]["roles"] = {"generation": {"mode": "delegate", "model": "old-model"}}
        with self.assertRaisesRegex(ValueError, "start a new run"):
            dispatch.resolve_role(frozen, "script_generation")
        self.assertEqual(list(frozen["config"]["roles"]), ["generation"])

    def test_cli_does_not_accept_retired_roles(self):
        for role in ("reasoning", "generation", "exploration", "bug_analysis", "case_generation", "code_exploration"):
            with self.subTest(role=role):
                result = subprocess.run([sys.executable, str(SCRIPT), "unused.json", role],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 2)
                self.assertIn("invalid choice", result.stderr)

    def test_case_review_dispatch_requires_lint_clean_cases_and_locks_baseline(self):
        frozen = snapshot()
        frozen["config"]["roles"]["case_review"] = {"mode": "delegate", "model": "vendor/reviewer", "effort": "high"}
        doc = {
            "feature": "退款", "version": "V1.0", "source": "prd.md",
            "rules": [{"id": "R1", "ref": "2.1", "text": "重试与回调并发时只退款一次"}],
            "cases": [{"id": "C-FV-1", "group": "并发", "title": "正向-重试与回调并发", "priority": "P0",
                       "rules": ["R1"], "preconditions": ["订单已支付"],
                       "steps": ["触发重试", "同时回调"], "expected": ["仅退款一次"]}],
            "codeSurvey": {"skipped": "独立新功能，不改动既有行为"},
        }
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            cfg = run_dir / "argus-model.json"
            cfg.write_text(json.dumps(frozen), encoding="utf-8")
            (run_dir / "manifest.json").write_text(json.dumps({"runId": "run-1"}), encoding="utf-8")

            missing = subprocess.run([sys.executable, str(SCRIPT), str(cfg), "case_review"],
                                     capture_output=True, text=True)
            self.assertEqual(missing.returncode, 2)
            self.assertIn("cases/cases.json", json.loads(missing.stdout)["reason"])

            cases_path = run_dir / "cases/cases.json"
            cases_path.parent.mkdir(parents=True)
            cases_path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            h1 = hashlib.sha256(cases_path.read_bytes()).hexdigest()

            first = subprocess.run([sys.executable, str(SCRIPT), str(cfg), "case_review"],
                                   capture_output=True, text=True)
            self.assertEqual(first.returncode, 0, first.stdout)
            card = json.loads(first.stdout)
            self.assertEqual(card["baselineRef"], "evidence/case-review-baseline.json")
            self.assertEqual(card["casesHashBeforeReview"], h1)
            baseline = json.loads((run_dir / "evidence/case-review-baseline.json").read_text(encoding="utf-8"))
            self.assertEqual(baseline["casesHashBeforeReview"], h1)
            pre_review = run_dir / "evidence/case-review-baseline-cases.json"
            self.assertEqual(hashlib.sha256(pre_review.read_bytes()).hexdigest(), h1)

            # Mid-review edit must not clobber the locked pre-review hash on accidental re-dispatch
            doc["cases"][0]["title"] = "正向-修订后的标题"
            cases_path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            h2 = hashlib.sha256(cases_path.read_bytes()).hexdigest()
            second = subprocess.run([sys.executable, str(SCRIPT), str(cfg), "case_review"],
                                    capture_output=True, text=True)
            self.assertEqual(second.returncode, 0, second.stdout)
            self.assertEqual(json.loads(second.stdout)["casesHashBeforeReview"], h1)

            # Explicit --refresh-baseline updates the baseline hash
            refreshed = subprocess.run([sys.executable, str(SCRIPT), str(cfg), "case_review", "--refresh-baseline"],
                                       capture_output=True, text=True)
            self.assertEqual(refreshed.returncode, 0, refreshed.stdout)
            self.assertEqual(json.loads(refreshed.stdout)["casesHashBeforeReview"], h2)
            self.assertEqual(hashlib.sha256(pre_review.read_bytes()).hexdigest(), h2)

            # After a completed round's receipt exists, editing cases again automatically starts a fresh baseline
            (run_dir / "evidence/case-review-receipt.json").write_text(
                json.dumps({"casesHashAfterReview": h2}), encoding="utf-8")
            doc["cases"][0]["title"] = "正向-第二轮修改标题"
            cases_path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            h3 = hashlib.sha256(cases_path.read_bytes()).hexdigest()
            round2 = subprocess.run([sys.executable, str(SCRIPT), str(cfg), "case_review"],
                                    capture_output=True, text=True)
            self.assertEqual(round2.returncode, 0, round2.stdout)
            self.assertEqual(json.loads(round2.stdout)["casesHashBeforeReview"], h3)


class AdjustmentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.path = self.dir / "argus-model.json"
        self.frozen = snapshot()
        self.raw = json.dumps(self.frozen).encode("utf-8")
        self.path.write_bytes(self.raw)
        self.digest = hashlib.sha256(self.raw).hexdigest()

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, entries, **extra):
        document = {"schemaVersion": 1, "runId": "run-1", "adjustments": entries, **extra}
        (self.dir / "model-adjustments.json").write_text(
            json.dumps(document), encoding="utf-8")

    def card(self):
        result = subprocess.run([sys.executable, str(SCRIPT), str(self.path), "script_generation"],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout)
        return json.loads(result.stdout)

    def test_absent_adjustments_keep_the_frozen_revision(self):
        card = self.card()
        self.assertEqual(card["configRevision"], 0)
        self.assertNotIn("adjustmentRejection", card)

    def test_verified_adjustments_replace_whole_bindings_in_order(self):
        self.write([
            adjustment(1, 0, self.digest,
                       {"roles": {"script_generation": {"mode": "delegate",
                                                 "model": "vendor/m1", "effort": "low"}}}),
            adjustment(2, 1, self.digest,
                       {"roles": {"script_generation": {"mode": "delegate",
                                                 "model": "inherit-parent", "effort": "high"}},
                        "defaultEffort": "low"}),
        ])
        card = self.card()
        self.assertEqual(card["configRevision"], 2)
        self.assertEqual(card["resolvedEffort"], "high")
        self.assertIsNone(card["modelParameter"])

    def test_stale_base_hash_stops_the_chain_at_the_last_verified_revision(self):
        self.write([
            adjustment(1, 0, self.digest,
                       {"roles": {"script_generation": {"mode": "delegate",
                                                 "model": "vendor/m1", "effort": "low"}}}),
            adjustment(2, 1, "0" * 64,
                       {"roles": {"script_generation": {"mode": "delegate",
                                                 "model": "vendor/m2", "effort": "high"}}}),
        ])
        card = self.card()
        self.assertEqual(card["configRevision"], 1)
        self.assertEqual(card["modelParameter"], "vendor/m1")
        self.assertIn("baseConfigHash", card["adjustmentRejection"])

    def test_unverified_entries_are_rejected(self):
        cases = {
            "not consecutive": ([adjustment(2, 0, self.digest, {})], {}),
            "belongs to a different run": ([], {"runId": "run-2"}),
            "missing decisionRef": ([adjustment(1, 0, self.digest, {}, decisionRef=" ")], {}),
            "may only change roles and defaultEffort": (
                [adjustment(1, 0, self.digest, {"decision": {"maxCallsPerRun": 5}})], {}),
            "not a frozen role": (
                [adjustment(1, 0, self.digest, {"roles": {"case_review": {"model": "m"}}})], {}),
            "not a supported role": (
                [adjustment(1, 0, self.digest, {"roles": {"generation": {"model": "m"}}})], {}),
            "unknown fields": ([adjustment(1, 0, self.digest, {}, extraField=1)], {}),
        }
        for expected, (entries, extra) in cases.items():
            with self.subTest(expected):
                self.write(entries, **extra)
                card = self.card()
                self.assertEqual(card["configRevision"], 0)
                self.assertIn(expected, card["adjustmentRejection"])

    def test_unreadable_document_falls_back_to_the_frozen_snapshot(self):
        (self.dir / "model-adjustments.json").write_text("{", encoding="utf-8")
        card = self.card()
        self.assertEqual(card["configRevision"], 0)
        self.assertIn("unreadable", card["adjustmentRejection"])


if __name__ == "__main__":
    unittest.main()
