import concurrent.futures
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import lifecycle
from case_contract import execution_cases, review_artifacts
from test_design import confirm_db_checks
from phase_gate import (Gate, actor_execution_gaps, consumed_preconditions, data_plan_kind_gaps,
                        data_plan_receipt_gaps, db_assert_gaps, db_check_gaps, executed_actors,
                        precondition_consumption_gaps, precondition_evidence_gaps, precondition_kind_gaps,
                        unrepaired_script_defect_gaps)
from metrics import summarize


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.run = Path(self.temp.name)
        self.manifest = {"runId": "R1", "gates": {"humanCaseReview": {"status": "N/A", "reason": "frozen option"}}}
        self.write("manifest.json", self.manifest)
        self.write("argus-model.json", {"runId": "R1", "config": {"execution": {"requireHumanCaseReview": False}}})
        self.doc = {"feature": "退款", "version": "V1.0", "source": "prd.md",
                    "rules": [{"id": "R1", "ref": "2.1", "text": "提交后退款成功"}],
                    "cases": [{"id": f"C{i}", "group": "提交", "title": f"title {i}", "priority": "P0",
                               "rules": ["R1"], "preconditions": [], "steps": ["submit"],
                               "expected": ["success"], "suite": "api"} for i in (1, 2)],
                    "codeSurvey": {"skipped": "纯新功能，不改动既有行为"}}
        self.write("cases/cases.json", self.doc)
        self.cases = execution_cases(self.doc)
        self.manifest.update(state="ready", requiredMatrix=["desktop"],
                             runConfigHash=lifecycle.file_hash(self.run / "argus-model.json"))
        self.evidence("disable-review", "disable-human-review", {
            "runId": "R1", "runConfigHash": self.manifest["runConfigHash"]})
        self.manifest["gates"]["humanCaseReview"].update(
            authorizationRef="evidence/disable-review.json",
            authorizationHash=lifecycle.file_hash(self.run / "evidence/disable-review.json"))
        self.write("manifest.json", self.manifest)
        self.plan = {"schemaVersion": 1, "runId": "R1", "approvedCasesHash": lifecycle.digest(self.cases),
                     "tasks": [{"taskId": f"T{i}", "caseIds": [f"C{i}"], "specFile": f"{i}.spec.ts"} for i in (1, 2)]}
        self.write("cases/scripts/plan.json", self.plan)
        for i in (1, 2):
            source = self.run / f"cases/scripts/T{i}/{i}.spec.ts"
            source.parent.mkdir(parents=True)
            source.write_text(f"// spec {i}\n")
            self.write(f"cases/scripts/T{i}/result.json", {"runId": "R1", "planHash": lifecycle.digest(self.plan),
                       "taskId": f"T{i}", "caseIds": [f"C{i}"], "specFileHash": lifecycle.file_hash(source),
                       "discoveredTitles": {f"C{i}": f"title {i}"}})
            self.write(f"tmp/T{i}/1/owner.json", {"runId": "R1", "taskId": f"T{i}", "attempt": 1, "state": "stopped"})
            (self.run / f"tmp/T{i}/1/cache").write_text("temporary")
        confirm_db_checks(self.run)

    def write(self, name, data):
        p = self.run / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data))

    def evidence(self, name, decision, scope):
        self.write("evidence/" + name + "-raw.json", {
            "role": "user", "text": "Explicit human authorization", "id": name})
        self.write("evidence/" + name + ".json", {
            "schemaVersion": 1, "sourceRef": "host-message:" + name,
            "actorType": "human", "actor": "human", "decision": decision,
            "recordedAt": "2026-11-06T10:00:00+08:00",
            "rawRef": "evidence/" + name + "-raw.json",
            "rawHash": lifecycle.file_hash(self.run / "evidence" / (name + "-raw.json")),
            "scope": scope})

    def approve(self):
        self.write("argus-model.json", {"runId": "R1", "config": {"execution": {"requireHumanCaseReview": True}}})
        names = review_artifacts(self.run, self.doc)
        for name in names[1:]:
            (self.run / name).write_text("frozen")
        self.manifest.update(inputHash="a" * 64, baselineHash="b" * 64,
                             runConfigHash=lifecycle.file_hash(self.run / "argus-model.json"))
        scope = {k: self.manifest[k] for k in ("runId", "inputHash", "baselineHash", "runConfigHash", "requiredMatrix")}
        scope.update(caseIds=["C1", "C2"], artifactHashes={name: lifecycle.file_hash(self.run / name) for name in names})
        self.evidence("approval", "approve-cases-and-validate", scope)
        self.manifest["gates"]["humanCaseReview"] = {
            **scope, "status": "PASSED", "reviewer": "human",
            "reviewedAt": "2026-11-06T10:00:00+08:00", "approvalRef": "evidence/approval.json",
            "approvalHash": lifecycle.file_hash(self.run / "evidence/approval.json")}
        self.write("manifest.json", self.manifest)
        confirm_db_checks(self.run)

    def shared_modules(self):
        self.plan["tasks"].insert(0, {"taskId": "LOGIN", "caseIds": [],
            "specFile": "pages/login.ts", "moduleRole": "page"})
        for task in self.plan["tasks"][1:]:
            task["dependsOn"] = ["LOGIN"]
        self.write("cases/scripts/plan.json", self.plan)
        source = self.run / "cases/scripts/LOGIN/pages/login.ts"
        source.parent.mkdir(parents=True)
        source.write_text("export const login = async () => {};\n")
        for task in self.plan["tasks"]:
            tid = task["taskId"]
            if tid == "LOGIN":
                receipt = {"runId": "R1", "taskId": tid, "caseIds": [],
                           "specFileHash": lifecycle.file_hash(source), "discoveredTitles": {}}
            else:
                receipt = lifecycle.read(self.run, f"cases/scripts/{tid}/result.json")
                receipt["dependencyHashes"] = {"LOGIN": lifecycle.file_hash(source)}
            receipt["planHash"] = lifecycle.digest(self.plan)
            self.write(f"cases/scripts/{tid}/result.json", receipt)

    def test_shared_module_requires_publication_and_binds_only_tests(self):
        self.shared_modules()
        with self.assertRaises((ValueError, OSError)):
            lifecycle.publish(self.run, "T1")
        lifecycle.publish(self.run, "LOGIN")
        for tid in ("T1", "T2"):
            lifecycle.publish(self.run, tid)
        bound = lifecycle.execution_cases(self.run)
        self.assertEqual([c["caseId"] for c in bound], ["C1", "C2"])
        self.assertTrue((self.run / "harness/tests/pages/login.ts").is_file())
        self.write("cases/execution-cases.json", bound)
        self.write("cases/discovered.txt", [{"caseId": c["caseId"], "automationRef": c["automationRef"]}
                                           for c in bound])
        self.manifest.update(timing={"review": {"approvedAt": "2026-11-06T10:00:00+08:00"}},
                             scripts={"generatedAfter": "2026-11-06T10:01:00+08:00"})
        self.write("manifest.json", self.manifest)
        gate = Gate(self.run)
        gate.scripts()
        self.assertFalse(gate.gaps, gate.gaps)
        (self.run / "harness/tests/pages/login.ts").write_text("changed")
        with self.assertRaisesRegex(ValueError, "invalid published"):
            lifecycle.execution_cases(self.run)
        gate = Gate(self.run)
        gate.scripts()
        self.assertTrue(gate.gaps)

    def test_module_dependency_snapshot_and_graph_errors_block(self):
        self.shared_modules()
        lifecycle.publish(self.run, "LOGIN")
        receipt = lifecycle.read(self.run, "cases/scripts/T1/result.json")
        receipt["dependencyHashes"] = {"LOGIN": "stale"}
        self.write("cases/scripts/T1/result.json", receipt)
        with self.assertRaisesRegex(ValueError, "changed module dependencies"):
            lifecycle.publish(self.run, "T1")
        original = copy.deepcopy(self.plan)
        for change, error in (("unknown", "invalid module dependencies"),
                              ("cycle", "cyclic module dependencies"),
                              ("test", "modules cannot import test"),
                              ("cases", "only test tasks"),
                              ("role", "invalid module role")):
            self.plan = copy.deepcopy(original)
            if change == "unknown":
                self.plan["tasks"][0]["dependsOn"] = ["MISSING"]
            elif change == "cycle":
                self.plan["tasks"][0]["dependsOn"] = ["LOGIN2"]
                self.plan["tasks"].append({"taskId": "LOGIN2", "caseIds": [],
                    "specFile": "pages/other.ts", "moduleRole": "page", "dependsOn": ["LOGIN"]})
            elif change == "test":
                self.plan["tasks"][0]["dependsOn"] = ["T1"]
            elif change == "cases":
                self.plan["tasks"][1]["moduleRole"] = "page"
            else:
                self.plan["tasks"][0]["moduleRole"] = "unknown"
            self.write("cases/scripts/plan.json", self.plan)
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, error):
                lifecycle.publication_inputs(self.run, "T1")

    def test_mobile_execution_gate_checks_published_specs_and_shared_helpers(self):
        self.shared_modules()
        for task in self.plan["tasks"]:
            lifecycle.publish(self.run, task["taskId"])
        self.manifest.update(platforms=["mobile"], execution={"retries": 0})
        self.write("manifest.json", self.manifest)
        tests = [{"caseId": f"C{i}", "nodeId": f"test_{i}", "outcome": "passed"} for i in (1, 2)]
        self.write("evidence/appium-results.json", {"schemaVersion": 1,
                   "runs": [{"startedAt": "2026-11-27T09:00:00+00:00", "tests": tests}]})
        self.write("results.json", {"results": [{"caseId": test["caseId"], "status": "passed",
                   "attempts": [{"resultHash": lifecycle.digest(test)}]} for test in tests]})
        gate = Gate(self.run)
        gate.execution()
        self.assertFalse(gate.gaps, gate.gaps)
        for task in self.plan["tasks"]:
            with self.subTest(changed=task["taskId"]):
                path = self.run / "harness/tests" / task["specFile"]
                original = path.read_bytes()
                path.write_bytes(original + b"// modified\n")
                gate = Gate(self.run)
                gate.execution()
                self.assertTrue(any("invalid published spec/module" in gap for gap in gate.gaps), gate.gaps)
                path.write_bytes(original)

    def test_unpublished_source_edit_blocks_execution_and_report(self):
        for task in self.plan["tasks"]:
            lifecycle.publish(self.run, task["taskId"])
        self.manifest.update(platforms=["mobile"], execution={"retries": 0})
        self.write("manifest.json", self.manifest)
        tests = [{"caseId": f"C{i}", "nodeId": f"test_{i}", "outcome": "passed"} for i in (1, 2)]
        self.write("evidence/appium-results.json", {"schemaVersion": 1,
                   "runs": [{"startedAt": "2026-11-27T09:00:00+00:00", "tests": tests}]})
        self.write("results.json", {"results": [{"caseId": test["caseId"], "status": "passed",
                   "attempts": [{"resultHash": lifecycle.digest(test)}]} for test in tests]})
        gate = Gate(self.run)
        gate.execution()
        self.assertFalse(gate.gaps, gate.gaps)
        (self.run / "cases/scripts/T1/1.spec.ts").write_text("// fixed but not published\n")
        with self.assertRaisesRegex(ValueError, "unpublished spec edits: 1.spec.ts"):
            lifecycle.validate_published_scripts(self.run)
        for phase in ("execution", "report"):
            gate = Gate(self.run)
            getattr(gate, phase)()
            with self.subTest(phase=phase):
                self.assertTrue(any("发布后被修改" in gap and "1.spec.ts" in gap for gap in gate.gaps), gate.gaps)

    def test_transitive_shared_module_change_blocks_consumers(self):
        self.shared_modules()
        self.plan["tasks"][0]["dependsOn"] = ["LOCATOR"]
        self.plan["tasks"].append({"taskId": "LOCATOR", "moduleRole": "locator",
                                  "caseIds": [], "specFile": "pages/locator.ts"})
        self.write("cases/scripts/plan.json", self.plan)
        source = self.run / "cases/scripts/LOCATOR/pages/locator.ts"
        source.parent.mkdir(parents=True)
        source.write_text("export const submit = 'button';\n")
        self.write("cases/scripts/LOCATOR/result.json", {"runId": "R1", "taskId": "LOCATOR",
            "caseIds": [], "specFileHash": lifecycle.file_hash(source), "discoveredTitles": {}})
        for task in self.plan["tasks"]:
            name = f"cases/scripts/{task['taskId']}/result.json"
            receipt = lifecycle.read(self.run, name)
            receipt["planHash"] = lifecycle.digest(self.plan)
            if task["taskId"] == "LOGIN":
                receipt["dependencyHashes"] = {"LOCATOR": lifecycle.file_hash(source)}
            self.write(name, receipt)
        for tid in ("LOCATOR", "LOGIN", "T1", "T2"):
            lifecycle.publish(self.run, tid)
        self.assertEqual(len(lifecycle.execution_cases(self.run)), 2)
        source.write_text("changed locator source")
        with self.assertRaisesRegex(ValueError, "spec hash mismatch"):
            lifecycle.publication_inputs(self.run, "T1")

    def test_human_approval_releases_converted_cases(self):
        self.approve()
        approved = lifecycle.approved_cases(self.run, self.manifest)
        self.assertEqual(approved, self.cases)
        self.assertEqual(approved[0]["assertions"], [{"stepId": "S1", "expected": "success"}])
        self.manifest["gates"]["humanCaseReview"]["status"] = "BLOCKED"
        with self.assertRaises(ValueError):
            lifecycle.approved_cases(self.run, self.manifest)

    def test_unverifiable_approval_and_pending_state_block(self):
        self.approve()
        original = copy.deepcopy(self.manifest)
        for field, value in [("approvalRef", "nonexistent-reply"), ("reviewedAt", "not-a-date")]:
            self.manifest = copy.deepcopy(original)
            self.manifest["gates"]["humanCaseReview"][field] = value
            with self.subTest(field=field), self.assertRaises((ValueError, OSError)):
                lifecycle.approved_cases(self.run, self.manifest)
        self.manifest = original
        self.manifest["state"] = "awaiting_case_review"
        with self.assertRaises(ValueError):
            lifecycle.approved_cases(self.run, self.manifest)

    def test_changed_config_or_missing_disable_authorization_blocks(self):
        self.manifest["gates"]["humanCaseReview"].pop("authorizationRef")
        with self.assertRaises((ValueError, KeyError)):
            lifecycle.approved_cases(self.run, self.manifest)
        self.approve()
        self.write("argus-model.json", {"runId": "R1", "config": {"execution": {"requireHumanCaseReview": False}}})
        self.manifest["gates"]["humanCaseReview"] = {"status": "N/A", "reason": "arbitrary"}
        with self.assertRaises(ValueError):
            lifecycle.approved_cases(self.run, self.manifest)

    def test_matrix_and_raw_approval_changes_block(self):
        self.approve()
        self.manifest["requiredMatrix"].append("mobile")
        with self.assertRaises(ValueError):
            lifecycle.approved_cases(self.run, self.manifest)
        self.approve()
        self.write("evidence/approval-raw.json", {"role": "assistant", "text": "approved"})
        with self.assertRaises(ValueError):
            lifecycle.approved_cases(self.run, self.manifest)

    def test_final_review_source_is_bound_and_later_edits_block(self):
        self.approve()
        refs = ["cases/review/1/final.json", "cases/import-map.json"]
        self.write(refs[0], {"cases": self.cases, "version": "reviewed-v2"})
        self.write(refs[1], {"rows": [{"caseId": c["caseId"], "sourceRef": refs[0]} for c in self.cases]})
        self.manifest["reviewImport"] = {"artifactRefs": refs}
        with self.assertRaisesRegex(ValueError, "import artifacts"):
            lifecycle.approved_cases(self.run, self.manifest)
        gate = self.manifest["gates"]["humanCaseReview"]
        gate["artifactHashes"].update({ref: lifecycle.file_hash(self.run / ref) for ref in refs})
        record = lifecycle.read(self.run, gate["approvalRef"])
        record["scope"]["artifactHashes"] = gate["artifactHashes"]
        self.write(gate["approvalRef"], record)
        gate["approvalHash"] = lifecycle.file_hash(self.run / gate["approvalRef"])
        self.assertEqual(lifecycle.approved_cases(self.run, self.manifest), self.cases)
        self.write(refs[0], {"version": "later-edit"})
        with self.assertRaisesRegex(ValueError, "changed approved artifact"):
            lifecycle.approved_cases(self.run, self.manifest)

    def test_nonhuman_partial_and_generic_continue_evidence_blocks(self):
        for field, value in [("actorType", "agent"), ("decision", "continue"),
                             ("recordedAt", "2026-11-06T10:00:00"), ("scope", {})]:
            with self.subTest(field=field):
                self.approve()
                gate = self.manifest["gates"]["humanCaseReview"]
                record = lifecycle.read(self.run, gate["approvalRef"])
                record[field] = value
                self.write(gate["approvalRef"], record)
                gate["approvalHash"] = lifecycle.file_hash(self.run / gate["approvalRef"])
                with self.assertRaises(ValueError):
                    lifecycle.approved_cases(self.run, self.manifest)

    def test_script_stage_binds_cases_without_touching_review_doc(self):
        for i in (1, 2):
            lifecycle.publish(self.run, f'T{i}')
        bound = lifecycle.execution_cases(self.run)
        self.assertEqual(bound[0]['automationRef'], 'harness/tests/1.spec.ts::title 1')
        self.assertEqual(lifecycle.read(self.run, 'cases/cases.json'), self.doc)

    def test_publish_cleanup_and_retry_preserve_specs_and_other_tasks(self):
        lifecycle.publish(self.run, "T1")
        published = self.run / "harness/tests/1.spec.ts"
        before = published.read_bytes()
        lifecycle.cleanup(self.run, "T1", 1)
        self.assertFalse(lifecycle.cleanup(self.run, "T1", 1)["removed"])
        lifecycle.publish(self.run, "T1")
        self.assertEqual(published.read_bytes(), before)
        self.assertTrue((self.run / "tmp/T2/1/cache").exists())
        self.assertTrue((self.run / "cases/scripts/T1/1.spec.ts").exists())
        events = [json.loads(x) for x in (self.run / "lifecycle.jsonl").read_text().splitlines()]
        self.assertEqual(len(events), 4)
        self.assertTrue(all("durationMs" in e for e in events))

    def test_publication_is_copy_and_rejects_conflicting_existing_bytes(self):
        lifecycle.publish(self.run, "T1")
        source = self.run / "cases/scripts/T1/1.spec.ts"
        published = self.run / "harness/tests/1.spec.ts"
        source.write_text("worker late mutation")
        self.assertNotEqual(source.read_bytes(), published.read_bytes())
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            lifecycle.publish(self.run, "T1")
        self.assertNotEqual(published.read_text(), "worker late mutation")

    def test_lint_failure_or_changed_cases_block_before_write(self):
        for field, value in [("expected", []), ("title", "renamed after approval")]:
            changed = copy.deepcopy(self.doc)
            changed["cases"][0][field] = value
            self.write("cases/cases.json", changed)
            with self.assertRaises(ValueError):
                lifecycle.publish(self.run, "T1")
            self.assertFalse((self.run / "harness/tests/1.spec.ts").exists())

    def test_cleanup_refuses_other_owner_symlink_and_active_worker(self):
        owner = {"runId": "other", "taskId": "T1", "attempt": 1, "state": "stopped"}
        self.write("tmp/T1/1/owner.json", owner)
        with self.assertRaisesRegex(ValueError, "owner"):
            lifecycle.cleanup(self.run, "T1", 1)
        owner.update(runId="R1", state="running")
        self.write("tmp/T1/1/owner.json", owner)
        with self.assertRaisesRegex(ValueError, "stopped"):
            lifecycle.cleanup(self.run, "T1", 1)
        owner["state"] = "stopped"
        self.write("tmp/T1/1/owner.json", owner)
        (self.run / "tmp/T1/1/link").symlink_to(self.run / "cases")
        with self.assertRaisesRegex(ValueError, "symlink"):
            lifecycle.cleanup(self.run, "T1", 1)
        self.assertTrue((self.run / "cases/cases.json").exists())
        with self.assertRaises(ValueError):
            lifecycle.cleanup(self.run, "../T2", 1)

    def test_concurrent_process_publication_and_cleanup(self):
        def invoke(operation, task):
            command = [sys.executable, "-B", str(SCRIPTS / "lifecycle.py"), str(self.run), operation, task]
            if operation == "cleanup":
                command += ["--attempt", "1"]
            return subprocess.run(command, capture_output=True, text=True)
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda args: invoke(*args),
                           [(op, task) for task in ("T1", "T2") for op in ("publish", "cleanup", "publish", "cleanup")]))
        for result in results:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(lifecycle.execution_cases(self.run)), 2)
        self.assertEqual(summarize(self.run / "timing.metrics.jsonl")["stages"]["publish"]["count"], 4)
        self.assertEqual(summarize(self.run / "timing.metrics.jsonl")["stages"]["cleanup"]["count"], 4)

    def test_binding_preserves_approved_cases_and_resume_after_later_error(self):
        approved = (self.run / "cases/cases.json").read_bytes()
        lifecycle.publish(self.run, "T1")
        receipt = self.run / "cases/scripts/T2/result.json"
        original = receipt.read_bytes()
        receipt.write_text("{}")
        with self.assertRaises(ValueError):
            lifecycle.publish(self.run, "T2")
        first = (self.run / "harness/tests/1.spec.ts").stat().st_mtime_ns
        receipt.write_bytes(original)
        lifecycle.publish(self.run, "T2")
        bound = lifecycle.execution_cases(self.run)
        self.assertEqual(bound[0]["automationRef"], "harness/tests/1.spec.ts::title 1")
        self.assertEqual((self.run / "cases/cases.json").read_bytes(), approved)
        self.assertEqual((self.run / "harness/tests/1.spec.ts").stat().st_mtime_ns, first)

    def test_unknown_costs_stay_unknown(self):
        report = summarize(self.run / "absent.jsonl")
        self.assertEqual(report["stages"]["analysis"]["durationMs"], "unknown")
        self.assertEqual(report["comparableReworkSeconds"], "unknown")

    def test_published_gate_checks_real_file_and_immutable_binding(self):
        for tid in ("T1", "T2"):
            lifecycle.publish(self.run, tid)
        self.write("cases/execution-cases.json", lifecycle.execution_cases(self.run))
        self.write("cases/discovered.txt", [{"caseId": c["caseId"], "automationRef": c["automationRef"]}
                                           for c in lifecycle.execution_cases(self.run)])
        self.manifest.update(timing={"review": {"approvedAt": "2026-11-06T10:00:00+08:00"}},
                             scripts={"generatedAfter": "2026-11-06T10:01:00+08:00"})
        self.write("manifest.json", self.manifest)
        gate = Gate(self.run)
        gate.scripts()
        self.assertFalse(gate.gaps, gate.gaps)
        (self.run / "harness/tests/1.spec.ts").unlink()
        gate = Gate(self.run)
        gate.scripts()
        self.assertTrue(gate.gaps)

    def test_mobile_plan_detects_missing_checks_in_collected_script(self):
        required = [{"index": 0, "kind": "aligned"}]
        self.plan["tasks"][0]["mobileChecks"] = {"C1": required}
        self.write("cases/scripts/plan.json", self.plan)
        for tid in ("T1", "T2"):
            path = f"cases/scripts/{tid}/result.json"
            receipt = lifecycle.read(self.run, path)
            self.write(path, {**receipt, "planHash": lifecycle.digest(self.plan)})
            lifecycle.publish(self.run, tid)
        bound = lifecycle.execution_cases(self.run)
        self.write("cases/execution-cases.json", bound)
        self.manifest.update(timing={"review": {"approvedAt": "2026-11-06T10:00:00+08:00"}},
                             scripts={"generatedAfter": "2026-11-06T10:01:00+08:00"})
        self.write("manifest.json", self.manifest)
        rows = [{"caseId": c["caseId"], "automationRef": c["automationRef"]} for c in bound]
        self.write("cases/discovered.txt", rows)
        gate = Gate(self.run)
        gate.scripts()
        self.assertEqual(gate.gaps, ["C1: 采集到的移动端断言与脚本计划不一致"])
        rows[0]["requiredChecks"] = required
        self.write("cases/discovered.txt", rows)
        gate = Gate(self.run)
        gate.scripts()
        self.assertEqual(gate.gaps, [])

    def test_precondition_kinds_must_classify_every_precondition(self):
        cases = [{"caseId": "C1", "fixtures": ["已登录", "存在归档品牌"]}, {"caseId": "C2", "fixtures": []}]
        task = {"taskId": "T1", "caseIds": ["C1", "C2"]}
        for kinds, ok in ((None, False), (["state"], False), (["state", "maybe"], False),
                          (["state", "data"], True)):
            if kinds is not None:
                task["preconditionKinds"] = {"C1": kinds}
            with self.subTest(kinds=kinds):
                gaps = precondition_kind_gaps(cases, [task])
                self.assertEqual(not gaps, ok, gaps)
        task["preconditionKinds"] = {"C1": ["state", "data"], "C9": ["data"]}
        self.assertTrue(precondition_kind_gaps(cases, [task]))

    def test_state_precondition_must_read_as_session_or_page_state(self):
        task = {"taskId": "T1", "caseIds": ["C1"]}
        boilerplate = "脚本在已登录租户里当场搜索准备页面，不使用预先登记的记录 ID。"
        for text, kind, reason, ok in (
                ("存在品牌相似度达到阈值的已转化线索", "state", None, False),
                ("存在品牌相似度达到阈值的已转化线索", "state", boilerplate, False),
                ("名称 A 命中 23 条品牌记录", "state", None, False),
                ("名称 A 命中 23 条品牌记录", "state", boilerplate, False),
                ("销售乙负责的正常品牌", "state", None, False),
                ("销售乙负责的正常品牌", "state", boilerplate, False),
                ("已登录账号甲；销售乙负责的正常品牌在甲的品牌列表中不可见", "state", boilerplate, False),
                ("「肯德基」在未分配、跟进中、无效、已作废各有1条相似度达到85%的线索", "state", boilerplate, False),
                ("搜索结果至少包含一张完整信息卡片", "state", None, False),
                ("存在品牌相似度达到阈值的已转化线索", "data", None, True),
                ("「肯德基」在未分配、跟进中、无效、已作废各有1条相似度达到85%的线索", "data", None, True),
                ("品牌查重页已打开", "state", None, True),
                ("测试视口为390×844", "state", None, True),
                ("已登录并进入审批页面", "state", "仅验证进入审批列表页，不依赖具体审批单", True),
                ("搜索结果至少包含一张完整信息卡片", "state", "  ", False),
                ("搜索结果至少包含一张完整信息卡片", "state", "由步骤 1 搜索准备，结论不依赖具体记录", True)):
            task["preconditionKinds"] = {"C1": [kind]}
            task["stateReasons"] = {"C1": {"0": reason}} if reason is not None else {}
            with self.subTest(text=text, kind=kind, reason=reason):
                gaps = precondition_kind_gaps([{"caseId": "C1", "fixtures": [text]}], [task])
                self.assertEqual(not gaps, ok, gaps)

    def test_unrepaired_script_defect_blocks_execution_gate(self):
        for name, diag, attempts, budget, ok in (
                ("unscrolled", "# TC-022 诊断\n- 分类：待复现\n- 结论：脚本未滚完列表。", [{"resultHash": "h1"}], 1, False),
                ("visible_only", "# TC-019 诊断\n- 结论：脚本只读取当前可见卡片，没有滚完 28 条。", [{"resultHash": "h1"}], 1, False),
                ("locator_wide", "# TC-023 诊断\n- 分类：测试脚本\n- 结论：定位过宽", [{"resultHash": "h1"}], 1, False),
                ("product_bug", "# TC-010 诊断\n- 分类：产品缺陷\n- 结论：超过 100 字符未截断", [{"resultHash": "h1"}], 1, True),
                ("scrolled_full", "# TC-022 诊断\n- 结论：脚本已滚完列表，仍未找到线索库记录", [{"resultHash": "h1"}], 1, True),
                ("already_repaired", "# TC-022 诊断\n- 结论：脚本未滚完列表。", [{"resultHash": "h1"}, {"resultHash": "h2"}], 1, True),
                ("zero_budget", "# TC-022 诊断\n- 结论：脚本未滚完列表。", [{"resultHash": "h1"}], 0, True)):
            ref = f"evidence/diagnosis/{name}.md"
            path = self.run / ref
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(diag, encoding="utf-8")
            items = [{"caseId": "TC-022", "status": "failed", "attempts": attempts, "diagnosisRef": ref}]
            manifest = {"budgets": {"scriptRepairPerCase": budget}}
            with self.subTest(name=name):
                gaps = unrepaired_script_defect_gaps(self.run, manifest, items)
                self.assertEqual(not gaps, ok, gaps)
        for task in self.plan["tasks"]:
            lifecycle.publish(self.run, task["taskId"])
        self.manifest.update(platforms=["mobile"], execution={"retries": 0}, budgets={"scriptRepairPerCase": 1})
        self.write("manifest.json", self.manifest)
        tests = [{"caseId": "C1", "nodeId": "test_1", "outcome": "failed"},
                 {"caseId": "C2", "nodeId": "test_2", "outcome": "passed"}]
        self.write("evidence/appium-results.json", {"schemaVersion": 1,
                   "runs": [{"startedAt": "2026-11-30T08:43:01+00:00", "tests": tests}]})
        diag_path = self.run / "evidence/diagnosis/C1-1.md"
        diag_path.parent.mkdir(parents=True, exist_ok=True)
        diag_path.write_text("- 分类：待复现\n- 结论：脚本未滚完列表。\n", encoding="utf-8")
        self.write("results.json", {"results": [
            {"caseId": "C1", "status": "failed", "diagnosisRef": "evidence/diagnosis/C1-1.md",
             "attempts": [{"resultHash": lifecycle.digest(tests[0])}]},
            {"caseId": "C2", "status": "passed", "attempts": [{"resultHash": lifecycle.digest(tests[1])}]},
        ]})
        gate = Gate(self.run)
        gate.execution()
        self.assertTrue(any("未修复重跑" in gap and "C1" in gap for gap in gate.gaps), gate.gaps)

    def test_passed_data_case_must_read_current_precondition_receipt(self):
        tasks = [{"taskId": "T1", "caseIds": ["C1", "C2"],
                  "preconditionKinds": {"C1": ["data"], "C2": ["state"]}}]
        items = [{"caseId": "C1", "status": "passed"}, {"caseId": "C2", "status": "passed"}]
        self.write("evidence/preconditions/C1.json", {"schemaVersion": 1, "caseId": "C1", "items": []})
        current = lifecycle.file_hash(self.run / "evidence/preconditions/C1.json")
        note = {"type": "argus-precondition", "description": f"C1:{current}"}
        for name, raw, ok in (
                ("mobile none", {"mobile": {"runs": [{"tests": [{"caseId": "C1", "outcome": "passed"}]}]}}, False),
                ("mobile stale", {"mobile": {"runs": [{"tests": [
                    {"caseId": "C1", "outcome": "passed", "preconditionHash": "0" * 64}]}]}}, False),
                ("mobile failed", {"mobile": {"runs": [{"tests": [
                    {"caseId": "C1", "outcome": "failed", "preconditionHash": current}]}]}}, False),
                ("mobile current", {"mobile": {"runs": [{"tests": [
                    {"caseId": "C1", "outcome": "passed", "preconditionHash": current}]}]}}, True),
                ("web failed", {"web": {"suites": [{"specs": [{"tests": [
                    {"annotations": [note], "results": [{"status": "failed"}]}]}]}]}}, False),
                ("web test annotation", {"web": {"suites": [{"suites": [{"specs": [{"tests": [
                    {"annotations": [note], "results": [{"status": "passed"}]}]}]}]}]}}, True),
                ("web result annotation", {"web": {"suites": [{"specs": [{"tests": [
                    {"results": [{"status": "passed", "annotations": [note]}]}]}]}]}}, True),
                ("web appended rerun", {"web": {"schemaVersion": 1, "runner": "playwright", "runs": [
                    {"suites": [{"specs": [{"tests": [{"annotations": [note], "results": [{"status": "failed"}]}]}]}]},
                    {"suites": [{"specs": [{"tests": [{"annotations": [note], "results": [{"status": "passed"}]}]}]}]}]}},
                 True)):
            with self.subTest(name):
                gaps = precondition_consumption_gaps(self.run, tasks, items, consumed_preconditions(raw))
                self.assertEqual(not gaps, ok, gaps)
                self.assertTrue(all("C1" in gap for gap in gaps))

    def test_passed_case_with_data_precondition_needs_record_ids(self):
        tasks = [{"taskId": "T1", "caseIds": ["C1", "C2"],
                  "preconditionKinds": {"C1": ["state", "data"], "C2": ["state"]}}]
        items = [{"caseId": "C1", "status": "passed"}, {"caseId": "C2", "status": "passed"},
                 {"caseId": "C3", "status": "blocked"}]
        gaps = precondition_evidence_gaps(self.run, tasks, items)
        self.assertEqual(len(gaps), 1)
        self.assertIn("C1", gaps[0])
        self.write("evidence/db/C1-pre.json", {"rows": 2})
        self.write("evidence/flow/C1-role.json", {"roleId": "R-WEB-1"})
        created = {"index": 1, "source": "ui", "platform": "web", "ids": ["R-WEB-1"],
                   "evidenceRefs": ["evidence/flow/C1-role.json"]}
        sql_fallback = {"index": 1, "source": "sql", "reason": "历史归档记录，当前环境无归档造数入口",
                        "ids": ["B-ARCHIVED", "B-DRAFT"], "evidenceRefs": ["evidence/db/C1-pre.json"]}
        for item, ok in (({**created, "ids": []}, False), ({**created, "source": "guess"}, False),
                         ({**created, "evidenceRefs": ["evidence/flow/missing.json"]}, False),
                         ({**created, "index": 0}, False), ({**created, "platform": "desktop"}, False),
                         (created, True), ({**created, "source": "api", "platform": "mobile"}, True),
                         ({**sql_fallback, "reason": ""}, False),
                         ({k: v for k, v in sql_fallback.items() if k != "reason"}, False),
                         (sql_fallback, True)):
            self.write("evidence/preconditions/C1.json", {"schemaVersion": 1, "caseId": "C1", "items": [item]})
            with self.subTest(item=item):
                gaps = precondition_evidence_gaps(self.run, tasks, items)
                self.assertEqual(not gaps, ok, gaps)
        items[0]["status"] = "blocked"
        (self.run / "evidence/preconditions/C1.json").unlink()
        self.assertEqual(precondition_evidence_gaps(self.run, tasks, items), [])

    def test_db_checks_need_level_and_reason_per_approved_case(self):
        cases = [{"caseId": "C1"}]
        na = {"level": "na", "reason": "纯界面交互"}
        self.assertEqual(db_check_gaps(cases, {"C1": na}), [])
        for checks in ({}, {"C1": {"level": "na"}}, {"C1": {"level": "na", "reason": " "}},
                       {"C1": {"level": "maybe", "reason": "x"}}, {"C1": na, "C9": na}):
            with self.subTest(checks=checks):
                self.assertTrue(db_check_gaps(cases, checks))

    def test_data_plan_names_source_platform_or_why_it_cannot_be_built(self):
        cases = [{"caseId": "C1", "fixtures": ["已登录", "存在归档品牌"]}]
        na = {"level": "na", "reason": "纯界面交互"}
        web = {"index": 1, "via": "ui", "platform": "web", "role": "admin", "entry": "后台品牌管理新建后归档"}
        no_role = {k: v for k, v in web.items() if k != "role"}
        for data, ok in (([], True), ([web], True), ([{**web, "tenant": "t1"}], True),
                         ([no_role], False), ([{**web, "role": " "}], False),
                         ([{"index": 1, "via": "sql", "role": "admin", "entry": "只读复用"}], False),
                         ([{"index": 1, "via": "sql", "entry": "无归档入口，只读复用历史记录"}], True),
                         ([{"index": 1, "via": "none", "entry": "后台无归档入口且未配 MySQL"}], True),
                         ({"index": 1}, False), ([{**web, "index": 2}], False), ([web, web], False),
                         ([{**web, "via": "guess"}], False), ([{**web, "platform": None}], False),
                         ([{"index": 1, "via": "sql", "platform": "web", "entry": "x"}], False),
                         ([{**web, "entry": " "}], False)):
            with self.subTest(data=data):
                gaps = db_check_gaps(cases, {"C1": {**na, "data": data}})
                self.assertEqual(not gaps, ok, gaps)

    def test_precondition_kinds_follow_confirmed_data_plan(self):
        self.write("cases/db-checks.json", {"schemaVersion": 1, "checks": {
            "C1": {"level": "na", "reason": "x", "data": [{"index": 1, "via": "ui", "platform": "web", "entry": "后台建品牌"}]},
            "C2": {"level": "na", "reason": "x"}}})
        for kinds, ok in (({"C1": ["state", "data"], "C2": ["state"]}, True),
                          ({"C1": ["state", "state"], "C2": ["state"]}, False),
                          ({"C1": ["state", "data"], "C2": ["data"]}, False)):
            with self.subTest(kinds=kinds):
                gaps = data_plan_kind_gaps(self.run, [{"taskId": "T1", "preconditionKinds": kinds}])
                self.assertEqual(not gaps, ok, gaps)

    def test_cross_platform_receipt_must_come_from_planned_platform(self):
        self.write("cases/db-checks.json", {"schemaVersion": 1, "checks": {
            "C1": {"level": "na", "reason": "x", "data": [{"index": 0, "via": "ui", "platform": "web", "entry": "后台建品牌"}]},
            "C2": {"level": "na", "reason": "x", "data": [{"index": 0, "via": "ui", "platform": "mobile", "entry": "App 建线索"}]}}})
        items = [{"caseId": "C1", "status": "passed"}, {"caseId": "C2", "status": "passed"}]
        planned = {"index": 0, "source": "ui", "platform": "web", "ids": ["B-1"], "evidenceRefs": []}
        self.write("evidence/preconditions/C2.json", {"schemaVersion": 1, "caseId": "C2",
                                                       "items": [{"index": 0, "source": "ui", "ids": ["L-1"]}]})
        for entry, ok in ((planned, True), ({**planned, "platform": None}, False),
                          ({**planned, "platform": "mobile"}, False), ({**planned, "source": "sql"}, False)):
            self.write("evidence/preconditions/C1.json", {"schemaVersion": 1, "caseId": "C1", "items": [entry]})
            with self.subTest(entry=entry):
                gaps = data_plan_receipt_gaps(self.run, items, {"mobile"})
                self.assertEqual(not gaps, ok, gaps)
        items[0]["status"] = "blocked"
        self.write("evidence/preconditions/C1.json", {"schemaVersion": 1, "caseId": "C1", "items": []})
        self.assertEqual(data_plan_receipt_gaps(self.run, items, {"mobile"}), [])

    def test_passed_required_db_case_needs_sql_receipt(self):
        confirm_db_checks(self.run, required={"C1"})
        items = [{"caseId": "C1", "status": "passed"}, {"caseId": "C2", "status": "passed"}]
        self.write("evidence/db/C1-query.json", {"rows": 1})
        good = {"caseId": "C1", "status": "passed", "agentId": "sql-1",
                "assertions": [{"field": "status", "expected": "ARCHIVED", "actual": "ARCHIVED"}],
                "evidenceRefs": ["evidence/db/C1-query.json"]}
        self.assertTrue(db_assert_gaps(self.run, items))
        for receipt, ok in (({**good, "status": "blocked"}, False), ({**good, "caseId": "C2"}, False),
                            ({**good, "agentId": ""}, False), ({**good, "assertions": []}, False),
                            ({**good, "evidenceRefs": ["evidence/db/missing.json"]}, False), (good, True)):
            self.write("evidence/db-assert/C1.json", receipt)
            with self.subTest(receipt=receipt):
                gaps = db_assert_gaps(self.run, items)
                self.assertEqual(not gaps, ok, gaps)
        (self.run / "evidence/db-assert/C1.json").unlink()
        items[0]["status"] = "blocked"
        self.assertEqual(db_assert_gaps(self.run, items), [])
        self.write("cases/db-checks.json", {"schemaVersion": 1, "checks": {"C1": {"level": "na", "reason": "事后改判"}}})
        self.assertTrue(any("核对后被改动" in g for g in db_assert_gaps(self.run, items)))

    def test_scripts_gate_blocks_missing_or_extra_discovered_cases(self):
        for tid in ("T1", "T2"):
            lifecycle.publish(self.run, tid)
        bound = lifecycle.execution_cases(self.run)
        self.write("cases/execution-cases.json", bound)
        self.manifest.update(timing={"review": {"approvedAt": "2026-11-06T10:00:00+08:00"}},
                             scripts={"generatedAfter": "2026-11-06T10:01:00+08:00"})
        self.write("manifest.json", self.manifest)
        rows = [{"caseId": c["caseId"], "automationRef": c["automationRef"]} for c in bound]
        for discovered, expected in ((rows[:-1], "runner 未发现已批准用例的入口"),
                                     (rows + [{"caseId": "EXTRA", "automationRef": "x"}], "runner 发现多余用例")):
            self.write("cases/discovered.txt", discovered)
            gate = Gate(self.run)
            gate.scripts()
            self.assertTrue(any(expected in gap for gap in gate.gaps), gate.gaps)

    def test_scripts_gate_accepts_pytest_nodeid_in_same_py_file_and_blocks_wrong_file(self):
        self.plan["tasks"][0]["specFile"] = "test_query.py"
        self.plan["tasks"][1]["specFile"] = "test_detail.py"
        self.write("cases/scripts/plan.json", self.plan)
        for tid, fname in (("T1", "test_query.py"), ("T2", "test_detail.py")):
            spec = self.run / f"cases/scripts/{tid}/{fname}"
            spec.write_text("def test_case():\n    assert True\n", encoding="utf-8")
            receipt = lifecycle.read(self.run, f"cases/scripts/{tid}/result.json")
            self.write(f"cases/scripts/{tid}/result.json", {
                **receipt,
                "planHash": lifecycle.digest(self.plan),
                "specFile": fname,
                "specFileHash": lifecycle.file_hash(spec),
            })
            lifecycle.publish(self.run, tid)
        bound = lifecycle.execution_cases(self.run)
        self.write("cases/execution-cases.json", bound)
        self.manifest.update(timing={"review": {"approvedAt": "2026-11-06T10:00:00+08:00"}},
                             scripts={"generatedAfter": "2026-11-06T10:01:00+08:00"})
        self.write("manifest.json", self.manifest)
        self.write("cases/discovered.txt", [
            {"caseId": "C1", "automationRef": "harness/tests/test_query.py::test_tc001_enter_query"},
            {"caseId": "C2", "automationRef": "harness/tests/test_detail.py::test_tc002_detail_view"},
        ])
        gate = Gate(self.run)
        gate.scripts()
        self.assertEqual(gate.gaps, [])

        for bad_ref in ("harness/tests/test_detail.py::test_wrong_file", "harness/tests/test_query.py",
                        "harness/tests/test_query.py::"):
            with self.subTest(bad_ref=bad_ref):
                self.write("cases/discovered.txt", [
                    {"caseId": "C1", "automationRef": bad_ref},
                    {"caseId": "C2", "automationRef": "harness/tests/test_detail.py::test_tc002_detail_view"},
                ])
                gate = Gate(self.run)
                gate.scripts()
                self.assertIn("runner 入口与发布脚本不一致", gate.gaps)

    def test_crash_after_spec_before_receipt_recovers_without_rewrite(self):
        target = self.run / "harness/tests/1.spec.ts"
        target.parent.mkdir(parents=True)
        target.write_bytes((self.run / "cases/scripts/T1/1.spec.ts").read_bytes())
        before = target.stat().st_mtime_ns
        lifecycle.publish(self.run, "T1")
        self.assertEqual(target.stat().st_mtime_ns, before)
        self.assertTrue((self.run / "cases/scripts/T1/published.json").exists())

    def test_approval_hashes_pass_then_detect_changed_frozen_material(self):
        self.approve()
        lifecycle.publish(self.run, "T1")
        (self.run / review_artifacts(self.run, self.doc)[1]).write_text("changed")
        with self.assertRaisesRegex(ValueError, "changed approved artifact"):
            lifecycle.publish(self.run, "T2")
        self.assertFalse((self.run / "harness/tests/2.spec.ts").exists())

    def test_review_enabled_cannot_use_disabled_receipt(self):
        self.write("argus-model.json", {"config": {"execution": {"requireHumanCaseReview": True}}})
        gate = Gate(self.run)
        gate.publish("T1")
        self.assertTrue(gate.gaps)
        self.assertFalse((self.run / "harness").exists())

    def test_actor_execution_gaps_enforces_distinct_real_accounts_across_precondition_and_test(self):
        from execution import account_resources
        actors = [
            {"alias": "发起人", "role": "applicant"},
            {"alias": "甲", "role": "approver"},
            {"alias": "乙", "role": "approver"},
        ]
        cases = [{"caseId": "TC-012", "actors": actors}]
        self.write("cases/db-checks.json", {"schemaVersion": 1, "checks": {
            "TC-012": {
                "level": "na", "reason": "界面可见", "actors": actors,
                "data": [{"index": 1, "via": "ui", "platform": "web", "role": "approver", "actor": "甲", "entry": "甲驳回"}],
            },
        }})
        items = [{"caseId": "TC-012", "status": "passed"}]
        id_req = account_resources({"username": "req1"})
        id_a = account_resources({"username": "app1", "principalId": "p1"})
        id_b = account_resources({"username": "app2", "principalId": "p2"})
        id_a_alias = account_resources({"username": "app1-other", "principalId": "p1"})

        # 前置回执缺 actor 标注时被 data_plan_receipt_gaps 阻断
        self.write("evidence/preconditions/TC-012.json", {"schemaVersion": 1, "caseId": "TC-012", "items": [
            {"index": 1, "source": "ui", "ids": ["APP-1"], "evidenceRefs": [], "identities": id_a},
        ]})
        self.assertTrue(any("actor=甲" in g for g in data_plan_receipt_gaps(self.run, items, {"web"})))

        # 补上 actor=甲 与脱敏 identities；测试内只跑了发起人（漏了乙）仍阻断
        self.write("evidence/preconditions/TC-012.json", {"schemaVersion": 1, "caseId": "TC-012", "items": [
            {"index": 1, "source": "ui", "actor": "甲", "ids": ["APP-1"], "evidenceRefs": [], "identities": id_a},
        ]})
        self.assertEqual(data_plan_receipt_gaps(self.run, items, {"web"}), [])

        def pw_raw(notes):
            return {"web": {"suites": [{"specs": [{"tests": [{"results": [
                {"status": "passed", "annotations": [
                    {"type": "argus-actor", "description": json.dumps({"caseId": "TC-012", **n}, ensure_ascii=False)}
                    for n in notes
                ]}
            ]}]}]}]}}

        missing_b = pw_raw([{"alias": "发起人", "role": "applicant", "tenant": "", "identities": id_req}])
        gaps = actor_execution_gaps(self.run, cases, items, executed_actors(missing_b))
        self.assertTrue(any("缺：乙" in g for g in gaps), gaps)

        # 乙冒用甲的别名账号（同一 principalId）被阻断
        cheat_alias = pw_raw([
            {"alias": "发起人", "role": "applicant", "tenant": "", "identities": id_req},
            {"alias": "乙", "role": "approver", "tenant": "", "identities": id_a_alias},
        ])
        gaps = actor_execution_gaps(self.run, cases, items, executed_actors(cheat_alias))
        self.assertTrue(any("共用了同一账号" in g for g in gaps), gaps)

        # 前置由甲（p1）造数、测试内发起人（req1）与乙（p2）真实登录，全部互异 → 通过
        real_web = pw_raw([
            {"alias": "发起人", "role": "applicant", "tenant": "", "identities": id_req},
            {"alias": "乙", "role": "approver", "tenant": "", "identities": id_b},
        ])
        self.assertEqual(actor_execution_gaps(self.run, cases, items, executed_actors(real_web)), [])

        # Appium 原始输出同样校验全部角色互异
        real_mobile = {"mobile": {"runs": [{"tests": [{"caseId": "TC-012", "outcome": "passed", "actors": [
            {"alias": "发起人", "role": "applicant", "tenant": "", "identities": id_req},
            {"alias": "乙", "role": "approver", "tenant": "", "identities": id_b},
        ]}]}]}}
        self.assertEqual(actor_execution_gaps(self.run, cases, items, executed_actors(real_mobile)), [])

        # 明文用户名而非脱敏哈希直接拒收
        plaintext = pw_raw([
            {"alias": "发起人", "role": "applicant", "tenant": "", "identities": ["req1"]},
            {"alias": "乙", "role": "approver", "tenant": "", "identities": id_b},
        ])
        self.assertTrue(actor_execution_gaps(self.run, cases, items, executed_actors(plaintext)))


if __name__ == "__main__":
    unittest.main()
