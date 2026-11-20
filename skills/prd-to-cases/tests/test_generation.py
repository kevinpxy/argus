import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/generation.py"
sys.path.insert(0, str(SCRIPT.parent))
spec = importlib.util.spec_from_file_location("generation", SCRIPT)
generation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(generation)


class GenerationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "baseline.json").write_text('["S1", "S2"]')
        self.plan = {"schemaVersion": 1, "runId": "run-1", "inputHash": "a" * 64,
                     "baselineHash": "b" * 64, "scenarioIds": ["S1", "S2"],
                     "inputArtifacts": {"baseline.json": generation.file_hash(self.root / "baseline.json")},
                     "tasks": [{"taskId": f"G{i}", "scenarioIds": [f"S{i}"], "caseIds": [f"C{i}"],
                                "dependsOn": [], "outputFiles": ["test.py"]} for i in (1, 2)]}
        self.reset_state()

    def reset_state(self):
        self.state = {"schemaVersion": 1, "planHash": generation.digest(self.plan),
                      "attempts": {"G1": 1, "G2": 1}, "running": [], "failed": []}

    def evaluate(self):
        return generation.evaluate(self.plan, self.state, self.root)

    def complete(self, i, dependencies=None):
        tid = f"G{i}"
        attempt = self.state["attempts"][tid]
        directory = self.root / tid / str(attempt)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "test.py").write_text(f"def test_case_{i}():\n    assert True\n")
        case = {"schemaVersion": 1, "caseId": f"C{i}", "scenarioIds": [f"S{i}"],
                "title": "Submit request", "suite": "api", "priority": "P0", "fixtures": [],
                "steps": [{"id": "step1", "action": "Submit request"}],
                "assertions": [{"stepId": "step1", "expected": "Accepted"}],
                "reviewStatus": "draft", "semanticReview": "draft",
                "automationRef": f"{tid}/{attempt}/test.py:test_case_{i}"}
        receipt = {"schemaVersion": 1, "runId": "run-1", "planHash": generation.digest(self.plan),
                   "taskId": tid, "attempt": attempt, "state": "completed", "dependencyHashes": dependencies or {},
                   "files": {"test.py": generation.file_hash(directory / "test.py")}, "cases": [case],
                   "unresolvedObligations": []}
        self.write_receipt(i, receipt)
        return receipt

    def write_receipt(self, i, receipt):
        if self.plan.get("phase") == "cases":
            directory = self.root / f"G{i}" / str(self.state["attempts"][f"G{i}"])
            (directory / "test.py").unlink(missing_ok=True)
            (directory / "cases.json").write_text(json.dumps(receipt["cases"]))
            receipt["files"] = {"cases.json": generation.file_hash(directory / "cases.json")}
            receipt["reviewChecks"] = {case["caseId"]: generation.review_check(case) for case in receipt["cases"]}
            receipt["evidenceCheck"] = None
        receipt["resultHash"] = generation.digest({k: v for k, v in receipt.items() if k != "resultHash"})
        path = self.root / f"G{i}" / str(self.state["attempts"][f"G{i}"]) / "result.json"
        path.write_text(json.dumps(receipt))

    def test_draft_cache_invalidates_when_input_changes(self):
        run = self.root
        root = run / "cases/generation"
        root.mkdir(parents=True)
        matrix = run / "cases/decision-table.json"
        matrix.write_text("{}")
        with patch("verify_all.draft_gaps", return_value=[]) as check:
            generation.check_draft(run, root)
            generation.check_draft(run, root)
            self.assertEqual(check.call_count, 1)
            matrix.write_text('{"changed":true}')
            with self.assertRaisesRegex(ValueError, "draft receipt missing or stale"):
                generation.check_draft(run, root, receipt_only=True)
            generation.check_draft(run, root)
            self.assertEqual(check.call_count, 2)

    def test_live_matrix_cannot_drift_from_frozen_plan(self):
        run = self.root
        self.root = run / "cases/generation"
        (self.root / "frozen").mkdir(parents=True)
        frozen = self.root / "frozen/decision-table.json"
        frozen.write_text('{"cells":108}')
        live = run / "cases/decision-table.json"
        live.write_bytes(frozen.read_bytes())
        self.plan["inputArtifacts"] = {"frozen/decision-table.json": generation.file_hash(frozen)}
        self.reset_state()
        self.assertEqual(self.evaluate()["status"], "PENDING")
        live.write_text('{"cells":8}')
        with self.assertRaisesRegex(ValueError, "changed live baseline"):
            self.evaluate()

    def test_independent_ready_and_deterministic_merge(self):
        self.assertEqual(self.evaluate()["ready"], ["G1", "G2"])
        self.complete(2)
        self.complete(1)
        result = self.evaluate()
        self.assertEqual(result["status"], "PASSED")
        self.assertEqual([c["caseId"] for c in result["cases"]], ["C1", "C2"])

    def test_dependency_wait_and_unlock(self):
        self.plan["tasks"][1]["dependsOn"] = ["G1"]
        self.reset_state()
        self.assertEqual(self.evaluate()["ready"], ["G1"])
        receipt = self.complete(1)
        self.assertEqual(self.evaluate()["ready"], ["G2"])
        self.complete(2, {"G1": receipt["resultHash"]})
        self.assertEqual(self.evaluate()["status"], "PASSED")

    def test_cycle_unknown_dependency_and_duplicate_ownership(self):
        original = copy.deepcopy(self.plan)
        for dependencies in (["G2"], ["missing"]):
            self.plan = copy.deepcopy(original)
            self.plan["tasks"][0]["dependsOn"] = dependencies
            self.plan["tasks"][1]["dependsOn"] = ["G1"]
            self.reset_state()
            with self.assertRaises(ValueError):
                self.evaluate()
        self.plan = copy.deepcopy(original)
        self.plan["tasks"][1]["caseIds"] = ["C1"]
        self.reset_state()
        with self.assertRaisesRegex(ValueError, "ownership"):
            self.evaluate()

    def test_missing_and_failed_shards_never_pass(self):
        self.complete(1)
        self.assertEqual(self.evaluate()["pending"], ["G2"])
        self.state["failed"] = ["G2"]
        result = self.evaluate()
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["ready"], [])

    def test_running_not_dispatched_twice(self):
        self.state["running"] = ["G1"]
        self.complete(1)
        self.assertEqual(self.evaluate()["ready"], ["G2"])
        self.assertNotIn("G1", self.evaluate()["completed"])

    def test_filesystem_aliases_rejected(self):
        self.plan["tasks"][1]["taskId"] = "g1"
        with self.assertRaisesRegex(ValueError, "aliased"):
            generation.validate_plan(self.plan)
        self.plan["tasks"][1]["taskId"] = "G2"
        self.plan["tasks"][0]["outputFiles"] = ["Test.py", "test.py"]
        with self.assertRaisesRegex(ValueError, "aliased"):
            generation.validate_plan(self.plan)

    def test_retry_ignores_late_old_receipt(self):
        self.complete(1)
        self.state["attempts"]["G1"] = 2
        self.assertEqual(self.evaluate()["ready"], ["G1", "G2"])
        self.complete(1)
        (self.root / "G1/1/test.py").write_text("late obsolete write")
        self.assertIn("G1", self.evaluate()["completed"])

    def test_retry_invalidates_consumers(self):
        self.plan["tasks"][1]["dependsOn"] = ["G1"]
        self.reset_state()
        first = self.complete(1)
        self.complete(2, {"G1": first["resultHash"]})
        self.state["attempts"]["G1"] = 2
        self.complete(1)
        with self.assertRaisesRegex(ValueError, "stale dependency"):
            self.evaluate()

    def test_changed_input_and_artifact(self):
        self.complete(1)
        (self.root / "G1/1/test.py").write_text("changed")
        with self.assertRaisesRegex(ValueError, "artifact hash"):
            self.evaluate()
        self.complete(1)
        (self.root / "baseline.json").write_text("changed")
        with self.assertRaisesRegex(ValueError, "frozen input"):
            self.evaluate()

    def test_stale_receipt_and_wrong_case(self):
        receipt = self.complete(1)
        receipt["planHash"] = "c" * 64
        self.write_receipt(1, receipt)
        with self.assertRaisesRegex(ValueError, "stale"):
            self.evaluate()
        receipt = self.complete(1)
        receipt["cases"][0]["caseId"] = "C2"
        self.write_receipt(1, receipt)
        with self.assertRaisesRegex(ValueError, "assignment"):
            self.evaluate()

    def test_path_escape_symlink_and_extra_file(self):
        self.plan["tasks"][0]["outputFiles"] = ["../test.py"]
        self.reset_state()
        with self.assertRaisesRegex(ValueError, "unsafe path"):
            self.evaluate()
        self.plan["tasks"][0]["outputFiles"] = ["test.py"]
        self.reset_state()
        self.complete(1)
        (self.root / "G1/1/extra.py").write_text("extra")
        with self.assertRaisesRegex(ValueError, "unexpected"):
            self.evaluate()
        (self.root / "G1/1/extra.py").unlink()
        (self.root / "G1/1/test.py").unlink()
        (self.root / "G1/1/test.py").symlink_to(self.root / "baseline.json")
        with self.assertRaisesRegex(ValueError, "symlink"):
            self.evaluate()

    def test_draft_and_reference_contracts(self):
        for field, value, error in [("reviewStatus", "approved", "draft"),
                                    ("automationRef", "", "missing automationRef"),
                                    ("automationRef", "G2/1/test.py:other", "outside owned")]:
            receipt = self.complete(1)
            receipt["cases"][0][field] = value
            self.write_receipt(1, receipt)
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, error):
                self.evaluate()

    def test_generation_does_not_require_semantic_review_status(self):
        receipt = self.complete(1)
        receipt["cases"][0].pop("semanticReview", None)
        self.write_receipt(1, receipt)
        self.evaluate()

    def test_wording_and_fixture_notation_do_not_block_generation(self):
        receipt = self.complete(1)
        case = receipt["cases"][0]
        case["fixtures"] = ["status=REJECTED"]
        for expected in ("原记录保留", "条数增加", "从流程起点重新审批"):
            case["assertions"][0]["expected"] = expected
            self.write_receipt(1, receipt)
            self.evaluate()
        self.plan["tasks"][0]["acIds"] = ["AC-1"]
        self.reset_state()
        case["assertions"][0]["expected"] = "见 AC-6.2-13"
        receipt["planHash"] = generation.digest(self.plan)
        self.write_receipt(1, receipt)
        with self.assertRaisesRegex(ValueError, "outside"):
            self.evaluate()

    def test_business_step_without_assertion_cannot_merge(self):
        receipt = self.complete(1)
        receipt['cases'][0]['steps'].append({'id': 'empty', 'action': 'Clear content and submit'})
        self.write_receipt(1, receipt)
        with self.assertRaisesRegex(ValueError, 'empty.*assertion'):
            self.evaluate()

    def test_only_explained_setup_and_cleanup_may_omit_assertions(self):
        receipt = self.complete(1)
        step = {'id': 'prepare', 'action': 'Open the page', 'kind': 'setup',
                'assertionExemption': 'Navigation only; submit asserts the result'}
        receipt['cases'][0]['steps'].insert(0, step)
        self.write_receipt(1, receipt)
        self.assertIn('G1', self.evaluate()['completed'])
        step['kind'] = 'action'
        self.write_receipt(1, receipt)
        with self.assertRaisesRegex(ValueError, 'prepare.*assertion'):
            self.evaluate()

    def test_handoff_in_notes_cannot_close_unresolved_obligation(self):
        receipt = self.complete(1)
        receipt['unresolvedObligations'] = [{'obligationId': 'O-CC',
                                            'reason': 'Recipient editing belongs to modal group'}]
        self.write_receipt(1, receipt)
        with self.assertRaisesRegex(ValueError, 'unresolved.*O-CC'):
            self.evaluate()

    def test_missing_obligation_receipt_is_not_an_empty_gap_list(self):
        receipt = self.complete(1)
        receipt.pop('unresolvedObligations', None)
        self.write_receipt(1, receipt)
        with self.assertRaisesRegex(ValueError, 'unresolvedObligations'):
            self.evaluate()

    def test_case_only_planned_reference_and_partial_reuse(self):
        self.plan["phase"] = "cases"
        for task in self.plan["tasks"]:
            task["outputFiles"] = ["cases.json"]
        self.reset_state()
        for i in (1, 2):
            receipt = self.complete(i)
            receipt["cases"][0]["automationRef"] = f"planned:group{i}.spec.ts::case {i}"
            self.write_receipt(i, receipt)
        self.assertEqual(self.evaluate()["status"], "PASSED")
        self.state["failed"] = ["G2"]
        result = self.evaluate()
        self.assertEqual(set(result["completed"]), {"G1"})
        self.assertNotIn("G1", result["ready"])
        receipt["cases"][0]["automationRef"] = "planned:../outside.spec.ts::case 2"
        self.write_receipt(2, receipt)
        self.state["failed"] = []
        self.assertEqual(self.evaluate()["status"], "PASSED")
        del receipt["cases"][0]["automationRef"]
        self.write_receipt(2, receipt)
        self.assertEqual(self.evaluate()["status"], "PASSED")

    def test_seal_writes_the_receipt_the_worker_used_to_compose(self):
        self.plan["phase"] = "cases"
        self.plan["tasks"][0]["outputFiles"] = ["cases.json"]
        self.plan["tasks"][1]["dependsOn"] = ["G1"]
        self.plan["tasks"][1]["outputFiles"] = ["cases.json"]
        self.reset_state()
        for index in (1, 2):
            directory = self.root / f"G{index}" / "1"
            directory.mkdir(parents=True)
            case = {"schemaVersion": 1, "caseId": f"C{index}", "scenarioIds": [f"S{index}"],
                    "title": "Submit request", "suite": "api", "priority": "P0", "fixtures": [],
                    "steps": [{"id": "step1", "action": "Submit request"}],
                    "assertions": [{"stepId": "step1", "expected": "Accepted"}],
                    "reviewStatus": "draft", "semanticReview": "draft",
                    "automationRef": f"planned:group{index}.spec.ts::case {index}"}
            (directory / "cases.json").write_text(json.dumps([case]), encoding="utf-8")
        plan = self.root / "plan.json"
        state = self.root / "state.json"
        plan.write_text(json.dumps(self.plan), encoding="utf-8")
        state.write_text(json.dumps(self.state), encoding="utf-8")
        with patch("verify_all.draft_gaps", return_value=[]):
            generation.check_draft(self.root.resolve().parent.parent, self.root)
        command = [sys.executable, str(SCRIPT), str(plan), str(state), "--root", str(self.root), "--seal", "G1"]
        self.assertEqual(subprocess.run(command, capture_output=True, text=True).returncode, 0)
        self.assertEqual(subprocess.run(command[:-1] + ["G2"], capture_output=True, text=True).returncode, 0)
        self.plan = json.loads(plan.read_text())
        self.state = json.loads(state.read_text())
        self.assertEqual(self.evaluate()["status"], "PASSED")

    def test_seal_ready_seals_finished_shards_once(self):
        self.plan["phase"] = "cases"
        self.plan["tasks"][1]["dependsOn"] = ["G1"]
        for task in self.plan["tasks"]:
            task["outputFiles"] = ["cases.json"]
        self.reset_state()
        for index in (1, 2):
            directory = self.root / f"G{index}" / "1"
            directory.mkdir(parents=True)
            case = {"schemaVersion": 1, "caseId": f"C{index}", "scenarioIds": [f"S{index}"],
                    "title": "Submit request", "suite": "api", "priority": "P0", "fixtures": [],
                    "steps": [{"id": "step1", "action": "Submit request"}],
                    "assertions": [{"stepId": "step1", "expected": "Accepted"}],
                    "reviewStatus": "draft", "semanticReview": "draft",
                    "automationRef": f"planned:group{index}.spec.ts::case {index}"}
            (directory / "cases.json").write_text(json.dumps([case]), encoding="utf-8")
        (self.root / "G2" / "1" / "cases.json").unlink()
        plan = self.root / "plan.json"
        state = self.root / "state.json"
        plan.write_text(json.dumps(self.plan), encoding="utf-8")
        state.write_text(json.dumps(self.state), encoding="utf-8")
        with patch("verify_all.draft_gaps", return_value=[]):
            generation.check_draft(self.root.resolve().parent.parent, self.root)
        command = [sys.executable, str(SCRIPT), str(plan), str(state), "--root", str(self.root), "--seal-ready"]
        first = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(first.returncode, 0, first.stdout)
        self.assertEqual([item["taskId"] for item in json.loads(first.stdout)], ["G1"])
        case = json.loads((self.root / "G1" / "1" / "cases.json").read_text())
        (self.root / "G2" / "1" / "cases.json").write_text(json.dumps([{
            **case[0], "caseId": "C2", "scenarioIds": ["S2"],
            "automationRef": "planned:group2.spec.ts::case 2"}]), encoding="utf-8")
        second = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(second.returncode, 0, second.stdout)
        self.assertEqual([item["taskId"] for item in json.loads(second.stdout)], ["G2"])
        sealed = (self.root / "G1" / "1" / "result.json").read_bytes()
        third = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(json.loads(third.stdout), [])
        self.assertEqual((self.root / "G1" / "1" / "result.json").read_bytes(), sealed)
        self.plan = json.loads(plan.read_text())
        self.state = json.loads(state.read_text())
        self.assertEqual(self.evaluate()["status"], "PASSED")

    def pending_cases(self):
        self.plan["phase"] = "cases"
        for task in self.plan["tasks"]:
            task["outputFiles"] = ["cases.json"]
        self.reset_state()
        case = self.complete(1)["cases"][0]
        (self.root / "G1/1/result.json").unlink()
        return case

    def put_case(self, case):
        (self.root / "G1/1/cases.json").write_text(json.dumps([case]))

    def test_seal_enforces_review_budgets_before_writing_receipt(self):
        original = self.pending_cases()
        for field in ("title", "fixtures", "steps", "expected"):
            case = copy.deepcopy(original)
            if field == "title": case["title"] = "长" * 43
            elif field == "fixtures": case["fixtures"] = ["已登录"] * 5
            else:
                count = 6 if field == "steps" else 11
                case["steps"] = [{"id": f"s{i}", "action": "提交申请"} for i in range(count)]
                case["assertions"] = [{"stepId": f"s{i}", "expected": "申请提交成功"} for i in range(count)]
                if field == "expected":
                    case["review"] = generation.review_row(case)
                    case["review"]["steps"] = ["提交申请"]
                    case["review"]["stepSources"] = [[f"s{i}" for i in range(count)]]
            self.put_case(case)
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "review text blocked.*" + field):
                generation.seal(self.plan, self.state, self.root, "G1", [])
            self.assertFalse((self.root / "G1/1/result.json").exists())

    def test_grouped_review_sources_pass_and_tampered_checks_fail(self):
        case = self.pending_cases()
        case["steps"] = [{"id": f"s{i}", "action": "提交申请"} for i in range(6)]
        case["assertions"] = [{"stepId": f"s{i}", "expected": "申请提交成功"} for i in range(6)]
        case["review"] = {"caseId": "C1", "group": "申请", "title": "提交申请", "fixtures": [],
                          "steps": ["提交申请"], "expected": ["申请提交成功"],
                          "stepSources": [[f"s{i}" for i in range(6)]], "expectedSources": [list(range(6))]}
        original = copy.deepcopy(case["review"])
        for key, value in (("stepSources", [["missing"]]), ("expectedSources", [[0, 0]]),
                           ("steps", ["GET /orders"]), ("stepSources", [])):
            case["review"] = {**original, key: value}
            self.put_case(case)
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "review"):
                generation.seal(self.plan, self.state, self.root, "G1", [])
        case["review"] = original
        self.put_case(case)
        generation.seal(self.plan, self.state, self.root, "G1", [])
        receipt_path = self.root / "G1/1/result.json"
        receipt = json.loads(receipt_path.read_text())
        self.assertEqual(receipt["reviewChecks"]["C1"]["lines"]["steps"], {"actual": 1, "limit": 5})
        self.assertIn("G1", self.evaluate()["completed"])
        receipt["reviewChecks"]["C1"]["forbiddenText"] = "SKIPPED"
        receipt["resultHash"] = generation.digest({k: v for k, v in receipt.items() if k != "resultHash"})
        receipt_path.write_text(json.dumps(receipt))
        with self.assertRaisesRegex(ValueError, "stale review checks"):
            self.evaluate()

    def test_seal_retry_never_resigns_changed_outputs_or_inputs(self):
        case = self.pending_cases()
        first = generation.seal(self.plan, self.state, self.root, "G1", [])
        before = (self.root / "G1/1/result.json").read_bytes()
        self.assertEqual(generation.seal(self.plan, self.state, self.root, "G1", []), first)
        case["title"] = "Changed"
        self.put_case(case)
        with self.assertRaisesRegex(ValueError, "artifact hash mismatch"):
            generation.seal_ready(self.plan, self.state, self.root, {})
        self.assertEqual((self.root / "G1/1/result.json").read_bytes(), before)
        self.state["planHash"] = "f" * 64
        with self.assertRaisesRegex(ValueError, "stale generation state"):
            generation.seal_ready(self.plan, self.state, self.root, {})
        self.reset_state()
        (self.root / "baseline.json").write_text("changed")
        with self.assertRaisesRegex(ValueError, "changed frozen input"):
            generation.seal(self.plan, self.state, self.root, "G1", [])

    def test_partial_retry_preserves_verified_cases_in_output_and_receipt(self):
        case = self.pending_cases()
        second = {**copy.deepcopy(case), "caseId": "C3", "title": "Second case"}
        self.plan["tasks"][0]["caseIds"].append("C3")
        self.reset_state()
        (self.root / "G1/1/cases.json").write_text(json.dumps([case, second]))
        generation.seal(self.plan, self.state, self.root, "G1", [])
        self.state["attempts"]["G1"] = 2
        self.state["retryCaseIds"] = {"G1": ["C3"]}
        directory = self.root / "G1/2"; directory.mkdir()
        second["title"] = "Corrected case"
        (directory / "cases.json").write_text(json.dumps([second]))
        generation.seal(self.plan, self.state, self.root, "G1", [])
        receipt = json.loads((directory / "result.json").read_text())
        self.assertEqual(json.loads((directory / "cases.json").read_text()), receipt["cases"])
        self.assertEqual([item["title"] for item in receipt["cases"]], ["Submit request", "Corrected case"])
        self.assertIn("G1", self.evaluate()["completed"])
        self.assertEqual(generation.seal_ready(self.plan, self.state, self.root, {}), [])

    def test_cli_merge_refuses_partial_and_overwrite(self):
        plan = self.root / "plan.json"
        state = self.root / "state.json"
        output = self.root / "cases.json"
        plan.write_text(json.dumps(self.plan))
        state.write_text(json.dumps(self.state))
        command = [sys.executable, str(SCRIPT), str(plan), str(state), "--root", str(self.root), "--merge", str(output)]
        result = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertFalse(output.exists())
        self.complete(1)
        self.complete(2)
        result = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout)
        original = output.read_bytes()
        self.assertEqual(len(json.loads(original)), 2)
        result = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(output.read_bytes(), original)
        output.write_text("reviewed content")
        result = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(output.read_text(), "reviewed content")

    def _setup_mini_run(self):
        run = self.root / "mini-run"
        cases = run / "cases"
        cases.mkdir(parents=True)
        (run / "manifest.json").write_text(json.dumps({
            "schemaVersion": 1, "runId": "run-mini",
            "versions": {"repoBaseline": {"branch": "main", "sha": "a" * 40}, "runConfigHash": "b" * 64},
        }), encoding="utf-8")
        (cases / "acs.json").write_text(json.dumps([
            {"acId": "AC-1", "text": "配置开关默认关闭"},
            {"acId": "AC-2", "text": "驳回后可继续审批"},
        ], ensure_ascii=False), encoding="utf-8")
        (cases / "scenarios.json").write_text(json.dumps([
            {"scenarioId": "S1", "acIds": ["AC-1"], "title": "开关默认关闭"},
            {"scenarioId": "S2", "acIds": ["AC-2"], "title": "驳回继续审批"},
        ], ensure_ascii=False), encoding="utf-8")
        (cases / "impact-analysis.json").write_text(json.dumps({
            "obligations": [
                {"obligationId": "OB-1", "acIds": ["AC-1"], "text": "开关默认关闭", "expected": "默认关闭"},
                {"obligationId": "OB-2", "acIds": ["AC-2"], "text": "继续审批", "expected": "从驳回节点继续"},
            ],
            "sourceUnits": [
                {"unitId": "U1", "obligationIds": ["OB-1"], "sourceExcerpt": "默认关闭", "evidenceRef": "prd.md:1-1"},
                {"unitId": "U2", "obligationIds": ["OB-2"], "sourceExcerpt": "从驳回节点继续", "evidenceRef": "prd.md:2-2"},
            ],
        }, ensure_ascii=False), encoding="utf-8")
        (cases / "decision-table.json").write_text(json.dumps({
            "schemaVersion": 1,
            "dimensions": [{"name": "方式", "values": ["关闭", "继续"]}],
            "rows": [
                {"values": {"方式": "关闭"}, "status": "covered", "scenarios": ["S1"]},
                {"values": {"方式": "继续"}, "status": "covered", "scenarios": ["S2"]},
            ],
        }, ensure_ascii=False), encoding="utf-8")
        return run

    def test_init_plan_and_refreeze_reuse_unchanged_shards(self):
        run = self._setup_mini_run()
        spec = {"tasks": [
            {"taskId": "gen-a", "group": "配置开关", "scenarioIds": ["S1"], "caseIds": ["C1"]},
            {"taskId": "gen-b", "group": "驳回流转", "scenarioIds": ["S2"], "caseIds": ["C2"]},
        ]}
        bad_spec = {"tasks": [
            {"taskId": "gen-a", "scenarioIds": ["S1"], "caseIds": ["C1"], "outputFiles": ["gen-a/1/cases.json"]},
        ]}
        with self.assertRaisesRegex(ValueError, "relative filenames"):
            generation.init_plan(run, spec=bad_spec, check_draft_gate=False)

        init_res = generation.init_plan(run, spec=spec, init_queue=True, check_draft_gate=False)
        self.assertEqual(init_res["status"], "READY")
        self.assertTrue(Path(init_res["queuePlan"]).is_file())
        gen_dir = Path(init_res["plan"]).parent
        plan = json.loads(Path(init_res["plan"]).read_text(encoding="utf-8"))
        state = json.loads(Path(init_res["state"]).read_text(encoding="utf-8"))
        self.assertEqual(plan["tasks"][0]["outputFiles"], ["cases.json", "notes.md"])
        self.assertEqual(plan["tasks"][0]["group"], "配置开关")

        for tid, sid, cid, title in (("gen-a", "S1", "C1", "开关默认关闭"), ("gen-b", "S2", "C2", "驳回继续审批")):
            d = gen_dir / tid / "1"
            d.mkdir(parents=True)
            (d / "cases.json").write_text(json.dumps([{
                "schemaVersion": 1, "caseId": cid, "scenarioIds": [sid], "title": title,
                "suite": "ui", "priority": "P0", "fixtures": ["已登录"], "reviewStatus": "draft",
                "steps": [{"id": f"{cid}-S1", "action": f"执行{title}", "evidenceRefs": ["prd.md:1-2"]}],
                "assertions": [{"stepId": f"{cid}-S1", "expected": f"验证{title}", "evidenceRefs": ["prd.md:1-2"]}],
            }], ensure_ascii=False), encoding="utf-8")
            (d / "notes.md").write_text("无待确认项\n", encoding="utf-8")
            generation.seal(plan, state, gen_dir, tid, [])

        # Modify S2 only in live scenarios.json -> refreeze should carry over gen-a and only redispatch gen-b
        scenarios = json.loads((run / "cases/scenarios.json").read_text(encoding="utf-8"))
        scenarios[1]["title"] = "驳回后从当前节点继续审批（修订）"
        (run / "cases/scenarios.json").write_text(json.dumps(scenarios, ensure_ascii=False), encoding="utf-8")

        refrozen = generation.refreeze_plan(run, Path(init_res["plan"]), init_queue=True, check_draft_gate=False)
        self.assertEqual(refrozen["carriedOver"], ["gen-a"])
        self.assertEqual(refrozen["needsDispatch"], ["gen-b"])
        v2_dir = Path(refrozen["plan"]).parent
        v2_plan = json.loads(Path(refrozen["plan"]).read_text(encoding="utf-8"))
        v2_state = json.loads(Path(refrozen["state"]).read_text(encoding="utf-8"))
        ev = generation.evaluate(v2_plan, v2_state, v2_dir)
        self.assertIn("gen-a", ev["completed"])
        self.assertEqual(ev["ready"], ["gen-b"])

    def test_refreeze_reuses_unchanged_shards_even_after_merge_and_syncs_manifest(self):
        run = self._setup_mini_run()
        spec = {"tasks": [
            {"taskId": "gen-a", "group": "配置开关", "scenarioIds": ["S1"], "caseIds": ["C1"]},
            {"taskId": "gen-b", "group": "驳回流转", "scenarioIds": ["S2"], "caseIds": ["C2"]},
        ]}
        init_res = generation.init_plan(run, spec=spec, init_queue=True, check_draft_gate=False)
        gen_dir = Path(init_res["plan"]).parent
        plan = json.loads(Path(init_res["plan"]).read_text(encoding="utf-8"))
        state = json.loads(Path(init_res["state"]).read_text(encoding="utf-8"))
        for tid, sid, cid, title in (("gen-a", "S1", "C1", "开关默认关闭"), ("gen-b", "S2", "C2", "驳回继续审批")):
            d = gen_dir / tid / "1"
            d.mkdir(parents=True)
            (d / "cases.json").write_text(json.dumps([{
                "schemaVersion": 1, "caseId": cid, "scenarioIds": [sid], "title": title,
                "suite": "ui", "priority": "P0", "fixtures": ["已登录"], "reviewStatus": "draft",
                "steps": [{"id": f"{cid}-S1", "action": f"执行{title}", "evidenceRefs": ["prd.md:1-2"]}],
                "assertions": [{"stepId": f"{cid}-S1", "expected": f"验证{title}", "evidenceRefs": ["prd.md:1-2"]}],
            }], ensure_ascii=False), encoding="utf-8")
            (d / "notes.md").write_text("无待确认项\n", encoding="utf-8")
            generation.seal(plan, state, gen_dir, tid, [])

        # Merge first (as happens in real pipeline before refreeze!)
        merged = generation.evaluate(plan, state, gen_dir)
        (run / "cases/cases.json").write_text(json.dumps(merged["cases"], ensure_ascii=False), encoding="utf-8")

        # Modify only S2 -> gen-a must still be carried over (not invalidated by cases/cases.json!)
        scenarios = json.loads((run / "cases/scenarios.json").read_text(encoding="utf-8"))
        scenarios[1]["title"] = "驳回后从当前节点继续审批（修订）"
        (run / "cases/scenarios.json").write_text(json.dumps(scenarios, ensure_ascii=False), encoding="utf-8")

        refrozen = generation.refreeze_plan(run, Path(init_res["plan"]), init_queue=True, check_draft_gate=False)
        self.assertEqual(refrozen["carriedOver"], ["gen-a"])
        self.assertEqual(refrozen["needsDispatch"], ["gen-b"])
        qstate = json.loads(Path(refrozen["queueState"]).read_text(encoding="utf-8"))
        self.assertEqual(qstate["tasks"]["gen-a"]["status"], "completed")
        self.assertTrue(qstate["tasks"]["gen-a"]["usage"]["carriedOver"])
        self.assertEqual(qstate["tasks"]["gen-b"]["status"], "pending")
        manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["generation"]["planRef"], "cases/generation-v2/plan.json")
        self.assertEqual(manifest["generation"]["planHash"], refrozen["planHash"])
        self.assertEqual(manifest["generation"]["supersededPlanRef"], "cases/generation/plan.json")

    def test_validation_metrics_logs_command_and_reason_on_blocked(self):
        plan_path = self.root / "plan.json"
        state_path = self.root / "state.json"
        plan_path.write_text(json.dumps(self.plan), encoding="utf-8")
        bad_state = {**self.state, "planHash": "0" * 64}
        state_path.write_text(json.dumps(bad_state), encoding="utf-8")
        res = subprocess.run([sys.executable, str(SCRIPT), str(plan_path), str(state_path), "--root", str(self.root)],
                             capture_output=True, text=True)
        self.assertEqual(res.returncode, 2)
        events = [json.loads(line) for line in (self.root / "validation.metrics.jsonl").read_text().splitlines() if line]
        self.assertEqual(events[-1]["status"], "BLOCKED")
        self.assertEqual(events[-1]["command"], "evaluate")
        self.assertIn("stale generation state", events[-1]["reason"])

    def test_init_plan_without_spec_groups_by_scenario_group(self):
        run = self._setup_mini_run()
        scenarios = [{"scenarioId": f"S{i}", "acIds": ["AC-1"], "title": f"场景{i}",
                      "group": "配置开关" if i <= 4 else "驳回流转"} for i in range(1, 9)]
        (run / "cases/scenarios.json").write_text(json.dumps(scenarios, ensure_ascii=False), encoding="utf-8")
        res = generation.init_plan(run, out_dir=run / "cases/gen-a", check_draft_gate=False)
        plan = json.loads(Path(res["plan"]).read_text(encoding="utf-8"))
        self.assertEqual([(t["taskId"], t.get("group"), t["scenarioIds"]) for t in plan["tasks"]], [
            ("gen-01", "配置开关", ["S1", "S2", "S3", "S4"]),
            ("gen-02", "驳回流转", ["S5", "S6", "S7", "S8"]),
        ])
        # Tiny groups share one agent instead of each occupying a host slot.
        (run / "cases/scenarios.json").write_text(json.dumps(scenarios[3:5], ensure_ascii=False), encoding="utf-8")
        res = generation.init_plan(run, out_dir=run / "cases/gen-b", check_draft_gate=False)
        plan = json.loads(Path(res["plan"]).read_text(encoding="utf-8"))
        self.assertEqual([(t.get("group"), t["scenarioIds"]) for t in plan["tasks"]], [(None, ["S4", "S5"])])

    def test_init_plan_sizes_shards_to_host_slots(self):
        run = self._setup_mini_run()
        scenarios = [{"scenarioId": f"S{i}", "acIds": ["AC-1" if i % 2 else "AC-2"], "title": f"场景{i}"}
                     for i in range(1, 15)]
        (run / "cases/scenarios.json").write_text(json.dumps(scenarios, ensure_ascii=False), encoding="utf-8")
        codex = generation.init_plan(run, out_dir=run / "cases/gen-codex", check_draft_gate=False,
                                     init_queue=True, host_slots=3)
        plan = json.loads(Path(codex["plan"]).read_text(encoding="utf-8"))
        self.assertEqual(sorted(len(t["scenarioIds"]) for t in plan["tasks"]), [4, 5, 5])
        queue = json.loads((run / "cases/gen-codex/queue/plan.json").read_text(encoding="utf-8"))
        self.assertEqual(queue["generationConcurrency"], 3)
        wide = generation.init_plan(run, out_dir=run / "cases/gen-wide", check_draft_gate=False)
        plan = json.loads(Path(wide["plan"]).read_text(encoding="utf-8"))
        self.assertEqual(sorted(len(t["scenarioIds"]) for t in plan["tasks"]), [3, 3, 4, 4])

    def test_init_plan_spec_shard_limit_grows_on_narrow_host(self):
        run = self._setup_mini_run()
        scenarios = [{"scenarioId": f"S{i}", "acIds": ["AC-1"], "title": f"场景{i}"} for i in range(1, 7)]
        (run / "cases/scenarios.json").write_text(json.dumps(scenarios, ensure_ascii=False), encoding="utf-8")
        spec = {"tasks": [{"taskId": "gen-a", "scenarioIds": [f"S{i}" for i in range(1, 7)],
                           "caseIds": [f"C{i}" for i in range(1, 7)]}]}
        with self.assertRaisesRegex(Exception, "between 1 and 4"):
            generation.init_plan(run, out_dir=run / "cases/gen-x", spec=spec, check_draft_gate=False, host_slots=10)
        res = generation.init_plan(run, out_dir=run / "cases/gen-y", spec=spec, check_draft_gate=False, host_slots=1)
        self.assertEqual(res["tasks"], ["gen-a"])


if __name__ == "__main__":
    unittest.main()
