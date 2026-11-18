import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import dedup_cases


def sample(case_id):
    return {
        "schemaVersion": 1, "caseId": case_id, "scenarioIds": ["SC-" + case_id],
        "title": "提交申请成功", "suite": "ui", "priority": "P1",
        "fixtures": ["申请人已登录"], "reviewStatus": "draft", "automationIntent": "ui",
        "steps": [{"id": "step-" + case_id, "action": "提交申请",
                   "evidenceRefs": ["step-evidence-" + case_id]}],
        "assertions": [{"stepId": "step-" + case_id, "expected": "申请状态变为待审批",
                        "evidenceRefs": ["assertion-evidence-" + case_id]}],
    }


class DedupCasesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run = Path(self.tmp.name)
        (self.run / "cases").mkdir()
        self.path = self.run / "cases/cases.json"

    def write(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")

    def plan(self, cases, batch_size=40):
        self.write(self.path, cases)
        return dedup_cases.plan_run(self.run, batch_size=batch_size)

    def results(self, plan, probabilities=None, per_pair=None):
        default = {"equivalent": .99, "distinct": .005, "uncertain": .005}
        for task in plan["tasks"]:
            decisions = []
            for index, pair in enumerate(task["casePairs"]):
                raw_ref = f"cases/dedup/raw/{task['taskId']}-{index}.json"
                probability = (per_pair or {}).get(tuple(pair), probabilities or default)
                question_id = f"pair-{index}"
                self.write(self.run / raw_ref, {"model": "jev-test", "answers": {
                    question_id: {"probabilities": probability}}})
                decisions.append({"caseIds": pair, "reason": "同一业务条件和结果",
                                  "probabilities": probability, "rawEvidenceRef": raw_ref,
                                  "questionId": question_id})
            self.write(self.run / "cases/dedup/results" / (task["taskId"] + ".json"),
                       {"taskId": task["taskId"], "sourceHash": plan["sourceHash"],
                        "decisions": decisions})

    def test_plan_covers_cross_shard_pairs_once(self):
        cases = [sample(case_id) for case_id in "ABCD"]
        plan = self.plan(cases, batch_size=2)
        pairs = [tuple(pair) for task in plan["tasks"] for pair in task["casePairs"]]
        self.assertEqual(set(pairs), {("A", "B"), ("A", "C"), ("A", "D"),
                                     ("B", "C"), ("B", "D"), ("C", "D")})
        self.assertEqual(len(pairs), 6)
        self.assertEqual(len(plan["tasks"]), 3)
        self.assertEqual(json.loads(self.path.read_text()), cases)

    def test_equivalence_threshold_accepts_095_and_preserves_below_threshold(self):
        plan = self.plan([sample('A'), sample('B')])
        self.assertEqual(plan['thresholds']['equivalent'], .95)
        at_threshold = {'reason': '同业务条件与结果',
                        'probabilities': {'equivalent': .95, 'distinct': .03, 'uncertain': .02}}
        self.assertEqual(dedup_cases.classify(at_threshold, plan['thresholds']), 'merge')
        below_threshold = {'reason': '等价判断仍不明确',
                           'probabilities': {'equivalent': .949, 'distinct': .03, 'uncertain': .021}}
        self.assertEqual(dedup_cases.classify(below_threshold, plan['thresholds']), 'uncertain')

    def test_distinct_requires_strictly_more_than_half(self):
        plan = self.plan([sample('A'), sample('B')])
        self.assertEqual(plan['thresholds']['distinct'], .5)
        for probability, expected in ((.499, 'uncertain'), (.5, 'uncertain'), (.501, 'keep')):
            with self.subTest(probability=probability):
                decision = {'reason': '核对独立判定边界',
                            'probabilities': {'equivalent': .14, 'distinct': probability,
                                              'uncertain': .86 - probability}}
                self.assertEqual(dedup_cases.classify(decision, plan['thresholds']), expected)

    def test_parallel_plan_adapts_to_persistent_scheduler(self):
        from scheduler import design_plan
        plan = self.plan([sample(case_id) for case_id in "ABCD"], batch_size=2)
        queue = design_plan(plan, "run-dedup", host_slots=2)
        self.assertEqual(queue["generationConcurrency"], 2)
        self.assertEqual(len(queue["tasks"]), 3)
        self.assertTrue(all(task["taskType"] == "case-dedup" for task in queue["tasks"]))
        outputs = [path for task in queue["tasks"] for path in task["outputs"]]
        self.assertEqual(len(outputs), len(set(outputs)))
        self.assertTrue(all(path.startswith("results/") for path in outputs))

    def test_semantic_merge_preserves_assertions_scenarios_and_evidence(self):
        a, b = sample("A"), sample("B")
        b["title"] = "成功发起申请"
        b["steps"][0]["action"] = "发起申请并提交"
        b["assertions"][0]["expected"] = "该申请进入待审批状态"
        plan = self.plan([a, b])
        self.results(plan)
        report = dedup_cases.apply_run(self.run)
        cases = json.loads(self.path.read_text())
        self.assertEqual(len(cases), 1)
        target = cases[0]
        self.assertEqual(report["mergedInto"], {"B": "A"})
        self.assertEqual(set(target["scenarioIds"]), {"SC-A", "SC-B"})
        self.assertEqual({item["expected"] for item in target["assertions"]},
                         {a["assertions"][0]["expected"], b["assertions"][0]["expected"]})
        self.assertEqual({item["stepId"] for item in target["assertions"]}, {"step-A"})
        self.assertEqual(set(target["steps"][0]["evidenceRefs"]),
                         {"step-evidence-A", "step-evidence-B"})
        refs = {ref for item in target["assertions"] for ref in item["evidenceRefs"]}
        self.assertEqual(refs, {"assertion-evidence-A", "assertion-evidence-B"})
        self.assertEqual(report["sourceCases"], [a, b])
        self.assertEqual(dedup_cases.check_run(self.run), ([], {"B": "A"}))

    def test_uncertain_keeps_both_cases(self):
        original = [sample("A"), sample("B")]
        plan = self.plan(original)
        self.results(plan, {"equivalent": .5, "distinct": .2, "uncertain": .3})
        report = dedup_cases.apply_run(self.run)
        self.assertEqual(json.loads(self.path.read_text()), original)
        self.assertEqual(report["mergedInto"], {})
        self.assertEqual(report["decisions"][0]["disposition"], "uncertain")

    def test_same_title_with_distinct_outcome_is_kept(self):
        a, b = sample("A"), sample("B")
        b["assertions"][0]["expected"] = "申请被拒绝，不产生审批任务"
        plan = self.plan([a, b])
        self.results(plan, {"equivalent": .001, "distinct": .998, "uncertain": .001})
        report = dedup_cases.apply_run(self.run)
        self.assertEqual(report["mergedInto"], {})
        self.assertEqual(report["decisions"][0]["disposition"], "keep")
        self.assertEqual(len(json.loads(self.path.read_text())), 2)

    def test_missing_model_response_is_rejected_before_mutation(self):
        plan = self.plan([sample("A"), sample("B")])
        self.results(plan)
        raw = next((self.run / "cases/dedup/raw").iterdir())
        raw.unlink()
        original = self.path.read_bytes()
        with self.assertRaises((ValueError, OSError)):
            dedup_cases.apply_run(self.run)
        self.assertEqual(self.path.read_bytes(), original)

    def test_model_failure_keeps_uncertain_and_does_not_invent_probability(self):
        plan = self.plan([sample("A"), sample("B")])
        task = plan["tasks"][0]
        self.write(self.run / "cases/dedup/results" / (task["taskId"] + ".json"), {
            "taskId": task["taskId"], "sourceHash": plan["sourceHash"], "decisions": [{
                "caseIds": ["A", "B"], "reason": "模型服务不可用，保留待确认",
                "probabilities": None, "error": "模型服务连接失败",
            }],
        })
        report = dedup_cases.apply_run(self.run)
        self.assertEqual(report["mergedInto"], {})
        self.assertEqual(report["decisions"][0]["disposition"], "uncertain")
        self.assertIsNone(report["decisions"][0]["probabilities"])
        self.assertEqual(len(json.loads(self.path.read_text())), 2)

    def test_non_transitive_equivalence_does_not_merge_conflicting_cases(self):
        plan = self.plan([sample("A"), sample("B"), sample("C")], batch_size=1)
        self.results(plan, per_pair={
            ("A", "C"): {"equivalent": .001, "distinct": .998, "uncertain": .001}})
        report = dedup_cases.apply_run(self.run)
        mapping = report["mergedInto"]
        self.assertNotEqual(mapping.get("A", "A"), mapping.get("C", "C"))
        self.assertGreaterEqual(len(json.loads(self.path.read_text())), 2)

    def test_apply_is_idempotent(self):
        plan = self.plan([sample("A"), sample("B")])
        self.results(plan)
        first = dedup_cases.apply_run(self.run)
        content = self.path.read_bytes()
        self.assertEqual(dedup_cases.apply_run(self.run), first)
        self.assertEqual(self.path.read_bytes(), content)

    def test_missing_shard_is_rejected_without_changing_cases(self):
        plan = self.plan([sample("A"), sample("B")])
        original = self.path.read_bytes()
        self.assertTrue(plan["tasks"])
        with self.assertRaises((ValueError, OSError)):
            dedup_cases.apply_run(self.run)
        self.assertEqual(self.path.read_bytes(), original)

    def test_stale_source_is_rejected_without_changing_cases(self):
        plan = self.plan([sample("A"), sample("B")])
        self.results(plan)
        changed = copy.deepcopy(plan["sourceCases"])
        changed[0]["title"] = "新修改的标题"
        self.write(self.path, changed)
        original = self.path.read_bytes()
        with self.assertRaises(ValueError):
            dedup_cases.apply_run(self.run)
        self.assertEqual(self.path.read_bytes(), original)

    def test_unknown_pair_is_rejected_without_changing_cases(self):
        plan = self.plan([sample("A"), sample("B")])
        self.results(plan)
        result_path = self.run / "cases/dedup/results" / (plan["tasks"][0]["taskId"] + ".json")
        result = json.loads(result_path.read_text())
        result["decisions"][0]["caseIds"] = ["A", "UNKNOWN"]
        self.write(result_path, result)
        original = self.path.read_bytes()
        with self.assertRaises(ValueError):
            dedup_cases.apply_run(self.run)
        self.assertEqual(self.path.read_bytes(), original)

    def test_conflicting_unknown_metadata_is_not_discarded(self):
        a, b = sample("A"), sample("B")
        a["businessScope"], b["businessScope"] = "仅本人", "全部部门"
        original = [a, b]
        plan = self.plan(original)
        self.results(plan)
        report = dedup_cases.apply_run(self.run)
        self.assertEqual(report["mergedInto"], {})
        self.assertEqual(json.loads(self.path.read_text()), original)
        self.assertEqual(report["decisions"][0]["disposition"], "uncertain")

    def test_cross_suite_cases_are_kept(self):
        a, b = sample("A"), sample("B")
        b["suite"] = "api"
        b["automationIntent"] = "api"
        plan = self.plan([a, b])
        self.results(plan)
        report = dedup_cases.apply_run(self.run)
        self.assertEqual(report["mergedInto"], {})
        self.assertEqual(len(json.loads(self.path.read_text())), 2)
        self.assertEqual(report["decisions"][0]["disposition"], "uncertain")

    def test_removed_pair_in_plan_is_rejected_before_mutation(self):
        plan = self.plan([sample("A"), sample("B"), sample("C")], batch_size=1)
        plan["tasks"].pop()
        self.write(self.run / "cases/dedup/plan.json", plan)
        self.results(plan)
        original = self.path.read_bytes()
        with self.assertRaises(ValueError):
            dedup_cases.apply_run(self.run)
        self.assertEqual(self.path.read_bytes(), original)

    def test_duplicate_task_in_plan_is_rejected_before_mutation(self):
        plan = self.plan([sample("A"), sample("B")])
        plan["tasks"].append(copy.deepcopy(plan["tasks"][0]))
        self.write(self.run / "cases/dedup/plan.json", plan)
        self.results(plan)
        original = self.path.read_bytes()
        with self.assertRaises(ValueError):
            dedup_cases.apply_run(self.run)
        self.assertEqual(self.path.read_bytes(), original)

    def test_zero_or_one_case_needs_no_worker(self):
        for cases in ([], [sample("A")]):
            with self.subTest(case_count=len(cases)):
                self.run = Path(self.tmp.name) / str(len(cases))
                self.path = self.run / "cases/cases.json"
                plan = self.plan(cases)
                self.assertEqual(plan["tasks"], [])
                report = dedup_cases.apply_run(self.run)
                self.assertEqual(report["mergedInto"], {})
                self.assertEqual(json.loads(self.path.read_text()), cases)

    def completed_distinct_plan(self):
        plan = self.plan([sample(cid) for cid in "ABCD"], batch_size=2)
        self.results(plan, {"equivalent": .005, "distinct": .99, "uncertain": .005})
        dedup_cases.apply_run(self.run)
        return plan

    def test_realistic_workflows_screen_253_of_325_pairs_with_full_audit(self):
        cases = []
        for shape, count in enumerate((6, 6, 7, 7), start=1):
            for index in range(count):
                case = sample(f"workflow-{shape}-{index}")
                case["title"] = f"{shape}步审批路径的第{index + 1}种节点配置"
                case["fixtures"] = [f"审批路径包含{shape}个操作", f"当前审批节点有{index + 1}名审批人"]
                case["steps"] = [{"id": f"S{step}", "action": action}
                                 for step, action in enumerate(
                                     ("提交申请", "主管审批", "财务审批", "查看归档")[:shape])]
                case["assertions"] = [{"stepId": step["id"], "expected": step["action"] + "成功"}
                                      for step in case["steps"]]
                cases.append(case)
        plan = self.plan(cases, batch_size=8)
        self.assertEqual(plan["counts"], {"totalPairs": 325, "screenedPairs": 253,
                                          "reusedPairs": 0, "modelPairs": 72})
        self.assertEqual(len(plan["tasks"]), 9)
        self.results(plan, {"equivalent": .005, "distinct": .99, "uncertain": .005})
        report = dedup_cases.apply_run(self.run)
        self.assertEqual(len(report["decisions"]), 325)
        self.assertEqual(json.loads(self.path.read_text()), cases)
        self.assertEqual(dedup_cases.check_run(self.run), ([], {}))
        self.assertTrue(all(row["disposition"] == "uncertain" and "未判断语义等价" in row["reason"]
                            for row in plan["screenedPairs"]))

    def test_different_scenarios_and_words_alone_do_not_screen(self):
        a, b = sample("A"), sample("B")
        b.update(title="异步发票归档", fixtures=["财务管理员已登录"], priority="P3")
        b["steps"][0]["action"] = "核销最后一张发票"
        b["assertions"][0]["expected"] = "财务档案可下载"
        plan = self.plan([a, b])
        self.assertEqual(plan["counts"]["modelPairs"], 1)
        self.assertEqual(plan["screenedPairs"], [])

    def test_unchanged_plan_is_noop_and_revalidates_existing_receipts(self):
        plan = self.completed_distinct_plan()
        paths = [self.run / "cases/dedup/plan.json"] + list((self.run / "cases/dedup/results").iterdir())
        before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in paths}
        self.assertEqual(dedup_cases.plan_run(self.run, batch_size=1), plan)
        self.assertEqual(before, {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in paths})
        self.assertFalse((self.run / "cases/dedup/history").exists())
        raw = next((self.run / "cases/dedup/raw").iterdir())
        self.write(raw, {"model": "jev-test", "answers": {}})
        with self.assertRaises(ValueError):
            dedup_cases.plan_run(self.run)

    def test_changed_case_rejudges_only_affected_pairs_across_two_revisions(self):
        old = self.completed_distinct_plan()
        cases = copy.deepcopy(old["sourceCases"])
        cases[0]["title"] = "修改A"
        plan = self.plan(cases, batch_size=2)
        self.assertEqual(plan["counts"], {"totalPairs": 6, "screenedPairs": 0,
                                          "reusedPairs": 3, "modelPairs": 3})
        self.assertEqual({tuple(pair) for task in plan["tasks"] for pair in task["casePairs"]},
                         {("A", "B"), ("A", "C"), ("A", "D")})
        self.assertTrue({t["taskId"] for t in old["tasks"]}.isdisjoint(t["taskId"] for t in plan["tasks"]))
        self.results(plan, {"equivalent": .005, "distinct": .99, "uncertain": .005})
        dedup_cases.apply_run(self.run)
        self.assertEqual(dedup_cases.check_run(self.run), ([], {}))
        cases[1]["steps"][0]["evidenceRefs"].append("new-evidence")
        second = self.plan(cases)
        self.assertEqual(second["counts"]["reusedPairs"], 3)
        self.assertEqual(second["counts"]["modelPairs"], 3)
        self.results(second, {"equivalent": .005, "distinct": .99, "uncertain": .005})
        dedup_cases.apply_run(self.run)
        self.assertEqual(dedup_cases.check_run(self.run), ([], {}))

    def test_reordered_and_added_cases_reuse_only_unchanged_pairs(self):
        old = self.completed_distinct_plan()
        cases = list(reversed(old["sourceCases"])) + [sample("E")]
        plan = self.plan(cases)
        self.assertEqual(plan["counts"]["reusedPairs"], 6)
        self.assertEqual(plan["counts"]["modelPairs"], 4)
        self.results(plan, {"equivalent": .005, "distinct": .99, "uncertain": .005})
        dedup_cases.apply_run(self.run)
        self.assertEqual(dedup_cases.check_run(self.run), ([], {}))

    def test_question_threshold_and_policy_changes_invalidate_reuse(self):
        original = dedup_cases.config_of()
        for change in ("question", "threshold", "policy"):
            with self.subTest(change=change):
                self.run = Path(self.tmp.name) / change
                self.path = self.run / "cases/cases.json"
                self.completed_distinct_plan()
                config, policy = copy.deepcopy(original), dict(dedup_cases.SCREENING_POLICY)
                if change == "question":
                    config["questions"]["case_equivalence"]["instructions"] += " 新版本。"
                elif change == "threshold":
                    config["dedupThresholds"]["distinct"] = .81
                else:
                    policy["version"] += 1
                with patch.object(dedup_cases, "config_of", return_value=config), patch.object(
                        dedup_cases, "SCREENING_POLICY", policy):
                    plan = dedup_cases.plan_run(self.run)
                    self.assertEqual(plan["counts"]["reusedPairs"], 0)
                    self.assertEqual(plan["counts"]["modelPairs"], 6)
                    self.assertTrue(dedup_cases.check_run(self.run)[0])

    def test_reuse_revalidates_original_receipt_raw_and_content(self):
        for corruption in ("missing_raw", "probability", "source", "receipt", "symlink", "wrong_task", "consistent_tamper", "raw_metadata"):
            with self.subTest(corruption=corruption):
                self.run = Path(self.tmp.name) / corruption
                self.path = self.run / "cases/cases.json"
                old = self.completed_distinct_plan()
                cases = copy.deepcopy(old["sourceCases"])
                cases[0]["title"] = "修改A"
                plan = self.plan(cases)
                entry = plan["reusedPairs"][0]
                origin_path = self.run / entry["planRef"]
                origin = json.loads(origin_path.read_text())
                task = next(t for t in origin["tasks"] if t["taskId"] == entry["taskId"])
                receipt_path = self.run / "cases/dedup/results" / (task["taskId"] + ".json")
                receipt = json.loads(receipt_path.read_text())
                row = next(row for row in receipt["decisions"] if row["caseIds"] == entry["caseIds"])
                raw_path = self.run / row["rawEvidenceRef"]
                if corruption == "missing_raw":
                    raw_path.unlink()
                elif corruption == "probability":
                    raw = json.loads(raw_path.read_text())
                    raw["answers"][row["questionId"]]["probabilities"] = {
                        "equivalent": .99, "distinct": .005, "uncertain": .005}
                    self.write(raw_path, raw)
                elif corruption in {"consistent_tamper", "raw_metadata"}:
                    raw = json.loads(raw_path.read_text())
                    if corruption == "raw_metadata":
                        raw["model"] = "changed-model"
                    else:
                        row["probabilities"] = {"equivalent": .99, "distinct": .005, "uncertain": .005}
                        raw["answers"][row["questionId"]]["probabilities"] = row["probabilities"]
                        self.write(receipt_path, receipt)
                    self.write(raw_path, raw)
                elif corruption == "source":
                    origin["sourceCases"][1]["title"] = "悄悄替换来源"
                    self.write(origin_path, origin)
                elif corruption == "receipt":
                    receipt["sourceHash"] = "stale"
                    self.write(receipt_path, receipt)
                elif corruption == "wrong_task":
                    entry["taskId"] = origin["tasks"][0]["taskId"]
                    plan["planHash"] = dedup_cases.digest({k: v for k, v in plan.items() if k != "planHash"})
                    self.write(self.run / "cases/dedup/plan.json", plan)
                else:
                    outside = Path(self.tmp.name) / "outside.json"
                    outside.write_bytes(raw_path.read_bytes())
                    raw_path.unlink()
                    raw_path.symlink_to(outside)
                self.results(plan)
                before = self.path.read_bytes()
                with self.assertRaises((ValueError, OSError)):
                    dedup_cases.apply_run(self.run)
                self.assertEqual(self.path.read_bytes(), before)
                self.assertTrue(dedup_cases.check_run(self.run)[0])

    def test_screening_cannot_be_forged_even_with_resealed_plan(self):
        plan = self.plan([sample("A"), sample("B")])
        plan["screenedPairs"] = [{"caseIds": ["A", "B"], "disposition": "keep", "reason": "看起来不同"}]
        plan["tasks"] = []
        plan["counts"].update(screenedPairs=1, modelPairs=0)
        plan["planHash"] = dedup_cases.digest({k: v for k, v in plan.items() if k != "planHash"})
        self.write(self.run / "cases/dedup/plan.json", plan)
        with self.assertRaises(ValueError):
            dedup_cases.apply_run(self.run)


    def test_review_ids_do_not_screen_and_merged_sources_cover_all_assertions(self):
        from generation import review_check, review_row
        a, b = sample("A"), sample("B")
        a["review"], b["review"] = copy.deepcopy(review_row(a)), copy.deepcopy(review_row(b))
        b["assertions"][0]["expected"] = "申请已进入待审批状态"
        plan = self.plan([a, b])
        self.assertEqual(plan["counts"]["modelPairs"], 1)
        self.results(plan)
        report = dedup_cases.apply_run(self.run)
        merged = json.loads(self.path.read_text())[0]
        self.assertEqual(report["mergedInto"], {"B": "A"})
        self.assertEqual(merged["review"]["stepSources"], [["step-A"]])
        self.assertEqual(merged["review"]["expectedSources"], [[0, 1]])
        self.assertEqual(review_check(merged)["status"], "PASSED")
        self.assertEqual(dedup_cases.check_run(self.run), ([], {"B": "A"}))

    def test_incompatible_review_text_remains_uncertain_without_screening(self):
        from generation import review_row
        a, b = sample("A"), sample("B")
        a["review"], b["review"] = copy.deepcopy(review_row(a)), copy.deepcopy(review_row(b))
        b["review"]["title"] = "成功发起申请"
        plan = self.plan([a, b])
        self.assertEqual(plan["counts"]["modelPairs"], 1)
        self.results(plan)
        report = dedup_cases.apply_run(self.run)
        self.assertEqual(report["mergedInto"], {})
        self.assertEqual(report["decisions"][0]["disposition"], "uncertain")
        self.assertEqual(json.loads(self.path.read_text()), [a, b])


    def test_screening_and_cli_apply_are_stable_across_hash_seeds(self):
        a, b = sample("A"), sample("B")
        b.update(suite="api", automationIntent="api", businessScope="财务部门")
        self.plan([a, b])
        for seed in ("13", "97"):
            result = subprocess.run([sys.executable, str(SCRIPTS / "dedup_cases.py"), "apply", str(self.run)],
                                    env={**os.environ, "PYTHONHASHSEED": seed},
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(dedup_cases.check_run(self.run), ([], {}))

    def test_model_errors_are_not_reused_as_valid_decisions(self):
        old = self.plan([sample(cid) for cid in "ABC"], batch_size=1)
        self.results(old)
        error_task = old["tasks"][-1]
        self.write(self.run / "cases/dedup/results" / (error_task["taskId"] + ".json"), {
            "taskId": error_task["taskId"], "sourceHash": old["sourceHash"], "decisions": [{
                "caseIds": ["B", "C"], "reason": "服务不可用", "probabilities": None, "error": "network"}]})
        cases = copy.deepcopy(old["sourceCases"])
        cases[0]["title"] = "修改A"
        plan = self.plan(cases)
        self.assertEqual(plan["counts"]["reusedPairs"], 0)
        self.assertEqual(plan["counts"]["modelPairs"], 3)

    def test_policy_change_on_merged_output_requires_original_cases(self):
        plan = self.plan([sample("A"), sample("B")])
        self.results(plan)
        dedup_cases.apply_run(self.run)
        config = copy.deepcopy(dedup_cases.config_of())
        config["dedupThresholds"]["equivalent"] = .96
        before = self.path.read_bytes()
        with patch.object(dedup_cases, "config_of", return_value=config):
            with self.assertRaisesRegex(ValueError, "恢复 sourceCases"):
                dedup_cases.plan_run(self.run)
        self.assertEqual(self.path.read_bytes(), before)



if __name__ == "__main__":
    unittest.main()
