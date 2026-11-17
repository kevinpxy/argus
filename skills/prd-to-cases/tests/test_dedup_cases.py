import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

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

    def test_distinct_threshold_accepts_080_and_keeps_lower_confidence_uncertain(self):
        plan = self.plan([sample('A'), sample('B')])
        self.assertEqual(plan['thresholds']['distinct'], .80)
        at_threshold = {'reason': '节点人数和待办归属不同',
                        'probabilities': {'equivalent': .14, 'distinct': .80, 'uncertain': .06}}
        self.assertEqual(dedup_cases.classify(at_threshold, plan['thresholds']), 'keep')
        below_threshold = {'reason': '仍有业务条件无法确定',
                           'probabilities': {'equivalent': .14, 'distinct': .799, 'uncertain': .061}}
        self.assertEqual(dedup_cases.classify(below_threshold, plan['thresholds']), 'uncertain')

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


if __name__ == "__main__":
    unittest.main()
