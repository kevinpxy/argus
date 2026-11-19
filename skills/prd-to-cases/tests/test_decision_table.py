import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/decision_table.py"
AXES = [{"name": "角色", "values": ["原审批人", "转办接手人"]},
        {"name": "方式", "values": ["重新发起", "继续审批"]}]


def write(root, name, data):
    path = Path(root) / "cases" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def row(role, way, status="covered", **extra):
    return {"values": {"角色": role, "方式": way}, "status": status, **extra}


WAIVERS = [
    {"kind": "surface", "waiver": "本表没有来源点名的界面文案、随选项变化的说明、可选字段或字数上限"},
    {"kind": "subtype", "waiver": "本表角色已是最细取值，检索后没有再拆开的子类型"},
    {"kind": "both-arms", "waiver": "本表没有第二条会改变结果的原因，选择轴本身已经完整"},
    {"kind": "identity", "waiver": "本表的规则不按标识回找变更前的原对象，没有改名或替换后的查找"},
]


def table(rows, defaults=None):
    return {"schemaVersion": 1, "dimensions": AXES, "rows": rows, "defaults": defaults or [],
            "expansions": WAIVERS}


def build(root, rows, cases=None, defaults=None):
    write(root, "decision-table.json", table(rows, defaults))
    if cases is not None:
        write(root, "cases.json", {"cases": cases})


def run(root, command="check"):
    return subprocess.run([sys.executable, str(SCRIPT), command, str(root)],
                          capture_output=True, text=True)


class CheckTest(unittest.TestCase):
    def test_identity_uses_source_defined_values(self):
        for states, declared, accepted in [
            (["存在", "不存在"], ["存在", "不存在"], True),
            (["存在", "不存在", "已过期"], ["存在", "不存在", "已过期"], True),
            (["存在"], ["存在", "不存在"], False),
            (["存在", "未登记"], ["存在", "不存在"], False),
        ]:
            with self.subTest(states=states), tempfile.TemporaryDirectory() as directory:
                write(directory, "decision-table.json", {
                    "dimensions": [{"name": "模板状态", "values": declared}],
                    "rows": [{"values": {"模板状态": value}, "status": "covered",
                              "scenarios": [f"SCN-{index}"], "expected": f"按来源规定处理模板{value}的情况"}
                             for index, value in enumerate(declared)],
                    "expansions": [{"kind": "identity", "target": "映射模板", "values": states}],
                })
                result = run(directory)
                self.assertEqual(result.returncode, 0 if accepted else 2, result.stdout)
                if accepted:
                    self.assertEqual(json.loads(result.stdout)["cells"], len(declared))
                else:
                    self.assertTrue(any("identity" in error for error in json.loads(result.stdout)["errors"]))

    def test_documented_decision_table_checks_and_expands(self):
        doc = SCRIPT.parents[1] / "references/impact-exploration.md"
        example = doc.read_text(encoding="utf-8").split("```json\n", 1)[1].split("```", 1)[0]
        data = json.loads(example)
        write(self.root, "decision-table.json", data)
        checked = run(self.root)
        self.assertEqual(checked.returncode, 0, checked.stdout)
        self.assertEqual(json.loads(checked.stdout)["counts"]["covered"], 4)
        scenarios = [entry["scenarios"][0] for entry in data["rows"]]
        write(self.root, "cases.json", [{"caseId": f"CASE-{index}", "scenarioId": scenario}
                                       for index, scenario in enumerate(scenarios, 1)])
        expanded = run(self.root, "expand")
        self.assertEqual(expanded.returncode, 0, expanded.stdout)
        matrix = json.loads((Path(self.root) / "cases/coverage-matrix.json").read_text(encoding="utf-8"))
        self.assertEqual(len(matrix["cells"]), 4)
        owners = {tuple(sorted(cell["values"].items())): cell["caseIds"] for cell in matrix["cells"]}
        for index, entry in enumerate(data["rows"], 1):
            self.assertEqual(owners[tuple(sorted(entry["values"].items()))], [f"CASE-{index}"])

    def test_business_defined_axes_need_no_fixed_families_or_expansions(self):
        from itertools import product
        domains = [
            [("支付方式", ["余额", "银行卡"]), ("库存", ["充足", "不足"])],
            [("调度方式", ["立即", "定时"]), ("时区", ["UTC", "Asia/Shanghai"]),
             ("输入数量", ["零", "边界内", "超上限"])],
        ]
        for axes in domains:
            with self.subTest(axes=axes), tempfile.TemporaryDirectory() as directory:
                combos = [dict(zip([name for name, _ in axes], values))
                          for values in product(*(values for _, values in axes))]
                write(directory, "decision-table.json", {
                    "dimensions": [{"name": name, "values": values} for name, values in axes],
                    "rows": [{"values": values, "status": "covered", "scenarios": [f"SCN-{index}"],
                              "expected": "返回该组合在来源中已确认的业务结果"}
                             for index, values in enumerate(combos)],
                })
                write(directory, "cases.json", [{"caseId": f"CASE-{index}", "scenarioId": f"SCN-{index}"}
                                               for index in range(len(combos))])
                result = run(directory, "expand")
                self.assertEqual(result.returncode, 0, result.stdout)
                matrix = json.loads((Path(directory) / "cases/coverage-matrix.json").read_text(encoding="utf-8"))
                self.assertEqual({tuple(sorted(cell["values"].items())) for cell in matrix["cells"]},
                                 {tuple(sorted(combo.items())) for combo in combos})
                self.assertEqual({case for cell in matrix["cells"] for case in cell["caseIds"]},
                                 {f"CASE-{index}" for index in range(len(combos))})

    def test_covered_by_is_not_a_field(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("decision_table", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        errors = module.row_errors(
            {"values": {"角色": "原审批人"}, "status": "covered", "scenarios": ["SCN-01"],
             "expected": "出现两种方式", "coveredBy": ["C1"]},
            ["角色", "方式"], 0)
        self.assertTrue(any("coveredBy" in item for item in errors))
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_full_product_with_judgements_passes(self):
        build(self.root, [row("原审批人", "重新发起", scenarios=["SCN-01"], expected="弹窗出现两种方式"),
                          row("原审批人", "继续审批", "out_of_scope", reason="本轮范围只覆盖驳回后重新发起这一条链路，继续审批不在需求内"),
                          row("转办接手人", "重新发起", "not_applicable", reason="转办接手人拿不到原驳回节点，无法触发重新发起入口"),
                          row("转办接手人", "继续审批", "unknown", risk="high",
                              reason="PRD 没有规定转办接手人从当前节点继续审批时的任务归属")])
        result = run(self.root)
        self.assertEqual(result.returncode, 0, result.stdout)
        report = json.loads(result.stdout)
        self.assertEqual(report["cells"], 4)
        self.assertEqual(len(report["pendingReview"]), 1)

    def test_unregistered_combo_blocks_without_defaults(self):
        build(self.root, [row("原审批人", "重新发起", scenarios=["SCN-01"], expected="出现两种方式")])
        result = run(self.root)
        self.assertEqual(result.returncode, 2)
        self.assertTrue(any("未裁定" in item for item in json.loads(result.stdout)["errors"]))

    def test_defaults_fill_the_rest_and_stay_counted(self):
        build(self.root, [row("原审批人", "重新发起", scenarios=["SCN-01"], expected="出现两种方式"),
                          row("原审批人", "继续审批", "out_of_scope",
                              reason="从当前节点继续审批沿用基线行为，本轮没有改动")],
              defaults=[{"values": {"角色": "转办接手人"}, "status": "not_applicable",
                         "reason": "转办接手人看不到原驳回节点，两种方式都无从触发"}])
        result = run(self.root)
        self.assertEqual(result.returncode, 0, result.stdout)
        report = json.loads(result.stdout)
        self.assertEqual(report["counts"]["not_applicable"], 2)
        self.assertEqual(report["unregistered"], [])

    def test_ambiguous_defaults_are_not_picked_silently(self):
        build(self.root, [row("原审批人", "重新发起", scenarios=["SCN-01"], expected="出现两种方式")],
              defaults=[{"values": {"角色": "转办接手人"}, "status": "not_applicable",
                         "reason": "转办接手人看不到原驳回节点，两种方式都无从触发"},
                        {"values": {"方式": "继续审批"}, "status": "out_of_scope",
                         "reason": "从当前节点继续审批沿用基线行为，本轮没有改动"}])
        result = run(self.root)
        self.assertEqual(result.returncode, 2)
        errors = json.loads(result.stdout)["errors"]
        self.assertTrue(any("多个同级口径" in item for item in errors), errors)

    def test_a_partial_covered_row_cannot_stand_in_for_every_value(self):
        build(self.root, [{"values": {"方式": "重新发起"}, "status": "covered",
                           "scenarios": ["SCN-01"], "expected": "弹窗出现两种重新审批方式"},
                          {"values": {"方式": "继续审批"}, "status": "out_of_scope",
                           "reason": "本轮不含从当前节点继续审批的改造，该方式沿用基线行为"}],
              cases=[{"caseId": "CASE-01", "scenarioId": "SCN-01"}])
        result = run(self.root)
        self.assertEqual(result.returncode, 2)
        self.assertIn("互斥取值", result.stdout)
        self.assertIn("角色", result.stdout)

    def test_the_more_specific_row_wins_over_the_slice(self):
        build(self.root, [{"values": {"角色": "原审批人", "方式": "重新发起"}, "status": "covered",
                           "scenarios": ["SCN-01"], "expected": "弹窗出现两种重新审批方式"},
                          {"values": {"角色": "转办接手人", "方式": "重新发起"}, "status": "covered",
                           "scenarios": ["SCN-02"], "expected": "转办接手人重新发起后从起点审批，路径不含接手人"},
                          {"values": {"方式": "继续审批"}, "status": "out_of_scope",
                           "reason": "本轮不含从当前节点继续审批的改造，该方式沿用基线行为"},
                          {"values": {"角色": "转办接手人", "方式": "继续审批"},
                           "status": "unknown", "risk": "high",
                           "reason": "PRD 没有规定转办接手人从当前节点继续审批时任务归谁"}])
        result = run(self.root)
        self.assertEqual(result.returncode, 0, result.stdout)
        report = json.loads(result.stdout)
        self.assertEqual(report["counts"]["covered"], 2)
        self.assertEqual(report["counts"]["out_of_scope"], 1)
        self.assertEqual(report["counts"]["unknown"], 1)
        self.assertEqual(len(report["pendingReview"]), 1)

    def test_one_scenario_cannot_cover_fifteen_cells(self):
        write(self.root, "decision-table.json", {
            "schemaVersion": 1,
            "dimensions": [{"name": "角色", "values": ["普通审批人", "转办接手人", "加签处理人"]},
                           {"name": "路径", "values": ["经过原驳回节点", "不经过原驳回节点",
                                                       "分支变更后仍经过原驳回节点",
                                                       "新增节点后仍经过原驳回节点",
                                                       "新增节点后不经过原驳回节点"]},
                           {"name": "方式", "values": ["重新发起", "继续审批"]},
                           {"name": "开关", "values": ["开启", "关闭"]}],
            "rows": [{"values": {"方式": "重新发起", "开关": "开启"}, "status": "covered",
                      "scenarios": ["SCN-01"], "expected": "驳回后重新发起时重新走审批流"},
                     {"values": {"方式": "重新发起", "开关": "关闭"}, "status": "covered",
                      "scenarios": ["SCN-02"], "expected": "开关关闭时只走原有的驳回后重新提交"},
                     {"values": {"方式": "继续审批", "开关": "开启", "角色": "普通审批人"},
                      "status": "covered", "scenarios": ["SCN-03"], "expected": "弹窗出现两种方式"},
                     {"values": {"方式": "继续审批", "开关": "开启", "角色": "转办接手人",
                                 "路径": "经过原驳回节点"},
                      "status": "unknown", "risk": "high",
                      "reason": "PRD 只规定转办接手人回到该审核人，没有给出任务归属"}],
            "defaults": [{"values": {"方式": "继续审批", "开关": "开启"}, "status": "out_of_scope",
                          "reason": "PRD 未给出路径变化或新增节点后的归属规则，本轮无验收标的"},
                         {"values": {"方式": "继续审批", "开关": "关闭"}, "status": "out_of_scope",
                          "reason": "开关关闭的实例不出现两种重新审批方式，与基线一致"}],
            "expansions": WAIVERS})
        result = run(self.root)
        self.assertEqual(result.returncode, 2)
        errors = json.loads(result.stdout)["errors"]
        self.assertTrue(any("SCN-01" in item and "互斥取值" in item for item in errors), errors)
        self.assertTrue(any("SCN-03" in item and "路径" in item for item in errors), errors)

    def test_covered_row_needs_scenario_and_expected(self):
        build(self.root, [row("原审批人", "重新发起", expected="出现两种方式")])
        errors = json.loads(run(self.root).stdout)["errors"]
        self.assertTrue(any("covered 但没有场景" in item for item in errors), errors)

    def test_undecided_row_needs_a_real_reason(self):
        build(self.root, [row("原审批人", "重新发起", "not_applicable", reason="不适用")])
        errors = json.loads(run(self.root).stdout)["errors"]
        self.assertTrue(any("理由不足" in item for item in errors), errors)

    def test_unknown_without_risk_does_not_become_a_review_item(self):
        build(self.root, [row("原审批人", "重新发起", "unknown", reason="PRD 没有说清这次驳回后任务归谁")])
        errors = json.loads(run(self.root).stdout)["errors"]
        self.assertTrue(any("必须写 risk" in item for item in errors), errors)

    def test_explicitly_non_impacting_unknown_requires_an_assumption(self):
        build(self.root, [row("原审批人", "重新发起", "unknown", risk="low", affectsAcceptance=False,
                              reason="PRD 没有写按钮文案，但文案不改变验收结论")])
        errors = json.loads(run(self.root).stdout)["errors"]
        self.assertTrue(any("必须写 assumption" in item for item in errors), errors)

    def test_duplicate_and_off_axis_values_block(self):
        build(self.root, [row("原审批人", "重新发起", scenarios=["SCN-01"], expected="e"),
                          row("原审批人", "重新发起", scenarios=["SCN-02"], expected="e")])
        errors = json.loads(run(self.root).stdout)["errors"]
        self.assertTrue(any("行重复" in item for item in errors), errors)

    def test_covered_scenario_without_case_blocks(self):
        build(self.root, [row("原审批人", "重新发起", scenarios=["SCN-01"], expected="e")], cases=[])
        errors = json.loads(run(self.root).stdout)["errors"]
        self.assertTrue(any("没有用例" in item for item in errors), errors)

    def test_expansions_are_optional(self):
        data = table([row("原审批人", "重新发起", scenarios=["SCN-01"], expected="出现两种方式"),
                      row("原审批人", "继续审批", "out_of_scope", reason="本轮不含从当前节点继续审批的改造，该方式沿用基线行为"),
                      row("转办接手人", "重新发起", "out_of_scope", reason="转办接手人不在本轮角色范围内，PRD 没有要求覆盖该角色"),
                      row("转办接手人", "继续审批", "out_of_scope", reason="本轮不含从当前节点继续审批的改造，该方式沿用基线行为")])
        data.pop("expansions")
        write(self.root, "decision-table.json", data)
        errors = json.loads(run(self.root).stdout)["errors"]
        self.assertEqual(errors, [])

    def test_short_expansion_waiver_is_allowed(self):
        data = table([row("原审批人", "重新发起", scenarios=["SCN-01"], expected="出现两种方式"),
                      row("原审批人", "继续审批", "out_of_scope", reason="本轮不含从当前节点继续审批的改造，该方式沿用基线行为"),
                      row("转办接手人", "重新发起", "out_of_scope", reason="转办接手人不在本轮角色范围内，PRD 没有要求覆盖该角色"),
                      row("转办接手人", "继续审批", "out_of_scope", reason="本轮不含从当前节点继续审批的改造，该方式沿用基线行为")])
        data["expansions"] = [dict(item) for item in WAIVERS]
        data["expansions"][0] = {"kind": "surface", "waiver": "没有界面"}
        write(self.root, "decision-table.json", data)
        errors = json.loads(run(self.root).stdout)["errors"]
        self.assertEqual(errors, [])

    def test_subtype_values_must_sit_on_an_axis(self):
        data = _closed()
        data["expansions"] = [dict(item) for item in WAIVERS]
        data["expansions"][1] = {"kind": "subtype", "parent": "加签处理人",
                                 "values": ["向前加签", "向后加签"], "evidence": "SignType.java:12"}
        write(self.root, "decision-table.json", data)
        errors = json.loads(run(self.root).stdout)["errors"]
        self.assertTrue(any("向前加签" in item and "不在任何维度" in item for item in errors), errors)

    def test_both_arms_cause_needs_its_own_axis(self):
        data = _closed()
        data["expansions"] = [dict(item) for item in WAIVERS]
        data["expansions"][2] = {"kind": "both-arms", "choice": "方式", "cause": "分支已改",
                                 "arms": ["重新发起", "继续审批"]}
        write(self.root, "decision-table.json", data)
        errors = json.loads(run(self.root).stdout)["errors"]
        self.assertTrue(any("cause" in item and "不同的轴" in item for item in errors), errors)

    def test_surface_items_each_need_a_scenario_with_a_case(self):
        data = _closed()
        data["expansions"] = [dict(item) for item in WAIVERS]
        data["expansions"][0] = {"kind": "surface", "object": "驳回弹窗", "items": [
            {"name": "选中方式的说明", "scenario": "SCN-12"},
            {"name": "抄送人", "scenario": "SCN-12"},
            {"name": "驳回意见五百字", "scenario": "SCN-13"}]}
        write(self.root, "decision-table.json", data)
        write(self.root, "cases.json", [{"caseId": "CASE-01", "scenarioId": "SCN-01"}])
        errors = json.loads(run(self.root).stdout)["errors"]
        self.assertTrue(any("SCN-12" in item and "同时负责" in item for item in errors), errors)
        self.assertTrue(any("SCN-13" in item and "没有用例" in item for item in errors), errors)

    def test_lookup_miss_keeps_one_parent_value(self):
        data = _closed()
        data["expansions"] = [dict(item) for item in WAIVERS]
        data["expansions"][1] = {"kind": "subtype", "parent": "转办接手人",
                                 "evidence": "检索无命中：SignType 与按钮文案"}
        write(self.root, "decision-table.json", data)
        result = run(self.root)
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_four_expansions_pass_when_values_sit_on_axes(self):
        dimensions = [{"name": "角色", "values": ["原审批人", "向前加签", "向后加签"]},
                      {"name": "方式", "values": ["重新发起", "继续审批"]},
                      {"name": "原因", "values": ["分支未改", "分支已改"]},
                      {"name": "原节点", "values": ["仍能找到并沿用", "标识改名后找不到", "定义被替换后找不到"]}]
        reason = "这一片沿用基线行为，本轮没有单独的规则变化"
        write(self.root, "decision-table.json", {
            "schemaVersion": 1,
            "dimensions": dimensions,
            "rows": [{"values": {"角色": "向前加签", "方式": "重新发起", "原因": "分支已改",
                                 "原节点": "仍能找到并沿用"},
                      "status": "covered", "scenarios": ["SCN-02"],
                      "expected": "分支改完后重新发起，走新分支"}],
            "defaults": [{"values": {"角色": role}, "status": "not_applicable", "reason": reason}
                         for role in ("原审批人", "向前加签", "向后加签")],
            "expansions": [
                {"kind": "surface", "object": "驳回弹窗", "items": [
                    {"name": "选中方式的说明", "scenario": "SCN-12"}]},
                {"kind": "subtype", "parent": "加签处理人", "values": ["向前加签", "向后加签"],
                 "evidence": "SignType.java:12"},
                {"kind": "both-arms", "choice": "方式", "cause": "分支已改",
                 "arms": ["重新发起", "继续审批"]},
                {"kind": "identity", "target": "原驳回节点",
                 "values": ["仍能找到并沿用", "标识改名后找不到", "定义被替换后找不到"]},
            ]})
        result = run(self.root)
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_exploration_run_requires_subtype_in_expansions_and_allows_multiple_subtypes(self):
        data = _closed()
        data["expansions"] = [{"kind": "surface", "waiver": "无界面展开"}]
        write(self.root, "decision-table.json", data)
        (Path(self.root) / "cases/exploration.md").write_text("# 轻量探索\n", encoding="utf-8")
        blocked = run(self.root)
        self.assertEqual(blocked.returncode, 2, blocked.stdout)
        self.assertTrue(any("必须包含 subtype 记录" in e for e in json.loads(blocked.stdout)["errors"]))

        # Multiple subtype entries for different parent concepts can coexist
        data["expansions"].extend([
            {"kind": "subtype", "parent": "原审批人", "evidence": "检索无命中：原审批人无细分枚举"},
            {"kind": "subtype", "parent": "转办接手人", "evidence": "检索无命中：转办无细分枚举"},
        ])
        write(self.root, "decision-table.json", data)
        passed = run(self.root)
        self.assertEqual(passed.returncode, 0, passed.stdout)

    def test_same_outcome_converges_irrelevant_axis_on_covered_row(self):
        write(self.root, "decision-table.json", {
            "schemaVersion": 1,
            "dimensions": [
                {"name": "方式", "values": ["重新发起", "继续审批"]},
                {"name": "路径", "values": ["经过原节点", "不经过原节点"]},
            ],
            "rows": [
                {"values": {"方式": "重新发起"}, "status": "covered",
                 "scenarios": ["SCN-RESTART"], "expected": "从流程起点重新审批",
                 "sameOutcome": "选择重新发起时固定从流程起点重新审批，结果与预测路径是否经过原节点无关"},
                {"values": {"方式": "继续审批", "路径": "经过原节点"}, "status": "covered",
                 "scenarios": ["SCN-CONT-PASS"], "expected": "从当前驳回节点继续审批"},
                {"values": {"方式": "继续审批", "路径": "不经过原节点"}, "status": "covered",
                 "scenarios": ["SCN-CONT-MISS"], "expected": "提示并从流程起点重新审批"},
            ],
        })
        res = run(self.root)
        self.assertEqual(res.returncode, 0, res.stdout)
        self.assertEqual(json.loads(res.stdout)["counts"]["covered"], 4)

    def test_subtype_with_code_evidence_must_enumerate_values_even_with_same_outcome(self):
        data = _closed()
        data["expansions"] = [
            {"kind": "subtype", "parent": "执行方式", "evidence": "Handler.java:18",
             "sameOutcome": "本需求下行为一致"},
        ]
        write(self.root, "decision-table.json", data)
        blocked = run(self.root)
        self.assertEqual(blocked.returncode, 2, blocked.stdout)
        self.assertTrue(any("必须至少列出 2 个子类型 values" in e for e in json.loads(blocked.stdout)["errors"]))

        data["expansions"][0]["values"] = ["模式一", "模式二"]
        write(self.root, "decision-table.json", data)
        passed = run(self.root)
        self.assertEqual(passed.returncode, 0, passed.stdout)

    def test_same_outcome_must_justify_every_omitted_axis(self):
        base = {
            "schemaVersion": 1,
            "dimensions": [
                {"name": "触发方式", "values": ["自动", "手动"]},
                {"name": "网络条件", "values": ["正常", "弱网"]},
                {"name": "主体类型", "values": ["个人", "企业"]},
            ],
            "rows": [
                {"values": {"触发方式": "自动"}, "status": "covered",
                 "scenarios": ["SCN-AUTO"], "expected": "按默认配置触发",
                 "sameOutcome": "自动触发时固定按默认配置执行，与网络条件无关"},
                {"values": {"触发方式": "手动"}, "status": "covered",
                 "scenarios": ["SCN-MAN"], "expected": "由操作人手工确认",
                 "sameOutcome": {"网络条件": "本地校验不依赖网络", "主体类型": "同一入口无主体分支"}},
            ],
        }
        write(self.root, "decision-table.json", base)
        blocked = run(self.root)
        self.assertEqual(blocked.returncode, 2, blocked.stdout)
        self.assertTrue(any("主体类型" in e for e in json.loads(blocked.stdout)["errors"]))

        base["rows"][0]["sameOutcome"] = {
            "网络条件": "自动触发前已完成同步，不依赖网络条件",
            "主体类型": "系统调度不区分主体类型",
        }
        write(self.root, "decision-table.json", base)
        passed = run(self.root)
        self.assertEqual(passed.returncode, 0, passed.stdout)

    def test_subtypes_json_reconciles_and_forbids_collapsing_flow_subtypes(self):
        write(self.root, "exploration/subtypes.json", {
            "schemaVersion": 1,
            "subtypes": [
                {"parent": "执行模式", "values": ["模式A", "模式B"], "evidence": "ModeEnum.java:10", "differsIn": "flow_or_state"}
            ],
        })
        data = {
            "schemaVersion": 1,
            "dimensions": [{"name": "开关", "values": ["开", "关"]}],
            "rows": [
                {"values": {"开关": "开"}, "status": "covered", "scenarios": ["SCN-1"], "expected": "按开处理"},
                {"values": {"开关": "关"}, "status": "covered", "scenarios": ["SCN-2"], "expected": "按关处理"},
            ],
            "expansions": [],
        }
        write(self.root, "decision-table.json", data)
        missing_res = run(self.root)
        self.assertEqual(missing_res.returncode, 2, missing_res.stdout)
        self.assertIn("未在 decision-table.json", missing_res.stdout)

        # Trying to dismiss flow_or_state subtype with sameOutcome blocks
        data["expansions"] = [
            {"kind": "subtype", "parent": "执行模式", "values": ["模式A", "模式B"],
             "evidence": "ModeEnum.java:10", "sameOutcome": "强行忽略差异"},
        ]
        write(self.root, "decision-table.json", data)
        hidden_res = run(self.root)
        self.assertEqual(hidden_res.returncode, 2, hidden_res.stdout)
        self.assertIn("禁止在 subtype 中用 sameOutcome 隐藏", hidden_res.stdout)

        # Expanding into dimensions passes
        data["dimensions"].append({"name": "执行模式", "values": ["模式A", "模式B"]})
        data["expansions"][0].pop("sameOutcome")
        data["rows"] = [
            {"values": {"开关": "开", "执行模式": "模式A"}, "status": "covered", "scenarios": ["SCN-1A"], "expected": "按模式A流转"},
            {"values": {"开关": "开", "执行模式": "模式B"}, "status": "covered", "scenarios": ["SCN-1B"], "expected": "按模式B流转"},
            {"values": {"开关": "关"}, "status": "covered", "scenarios": ["SCN-2"], "expected": "按关处理",
             "guardBranch": True, "sameOutcome": {"执行模式": "开关关闭时不进入执行模式选择"}},
        ]
        write(self.root, "decision-table.json", data)
        ok_res = run(self.root)
        self.assertEqual(ok_res.returncode, 0, ok_res.stdout)

    def test_subject_axis_cannot_be_collapsed_without_guard_branch(self):
        table_data = {
            "schemaVersion": 1,
            "dimensions": [
                {"name": "开关", "values": ["开", "关"]},
                {"name": "操作主体", "family": "subject", "values": ["主角色", "代理角色"]},
            ],
            "rows": [
                {"values": {"开关": "关"}, "status": "covered", "scenarios": ["SCN-OFF"], "expected": "关闭态统一处理",
                 "guardBranch": True, "sameOutcome": {"操作主体": "功能未启用前不区分主体"}},
                {"values": {"开关": "开"}, "status": "covered", "scenarios": ["SCN-ON"], "expected": "开启态处理",
                 "sameOutcome": {"操作主体": "试图吞掉代理角色"}},
            ],
        }
        write(self.root, "decision-table.json", table_data)
        blocked = run(self.root)
        self.assertEqual(blocked.returncode, 2, blocked.stdout)
        self.assertIn("未标 guardBranch=true", blocked.stdout)

        table_data["rows"] = [
            table_data["rows"][0],
            {"values": {"开关": "开", "操作主体": "主角色"}, "status": "covered", "scenarios": ["SCN-ON-1"], "expected": "主角色处理并留痕"},
            {"values": {"开关": "开", "操作主体": "代理角色"}, "status": "covered", "scenarios": ["SCN-ON-2"], "expected": "代理角色处理并留痕"},
        ]
        write(self.root, "decision-table.json", table_data)
        passed = run(self.root)
        self.assertEqual(passed.returncode, 0, passed.stdout)

    def test_subtype_value_map_forbids_many_to_one_collapse_and_locks_parent_axis(self):
        write(self.root, "exploration/subtypes.json", {
            "schemaVersion": 1,
            "subtypes": [
                {"parent": "TaskSignMode", "values": ["BEFORE", "AFTER"],
                 "evidence": "SignMode.java:10", "differsIn": "flow_or_state"}
            ],
        })
        # 1. Many-to-one collapse via valueMap (both codes mapped to same single value) -> BLOCKED
        bad = {
            "schemaVersion": 1,
            "dimensions": [
                {"name": "开关", "values": ["关", "开"]},
                {"name": "操作主体", "values": ["主审批人", "子任务处理人"]},
            ],
            "rows": [
                {"values": {"开关": "关"}, "status": "covered", "scenarios": ["SCN-OFF"], "expected": "关闭态统一处理",
                 "guardBranch": True, "sameOutcome": {"操作主体": "开关关闭前不涉及操作主体"}},
                {"values": {"开关": "开", "操作主体": "主审批人"}, "status": "covered", "scenarios": ["SCN-1"], "expected": "主审批人结果"},
                {"values": {"开关": "开", "操作主体": "子任务处理人"}, "status": "covered", "scenarios": ["SCN-2"], "expected": "子任务结果"},
            ],
            "expansions": [
                {"kind": "subtype", "parent": "TaskSignMode", "values": ["BEFORE", "AFTER"],
                 "evidence": "SignMode.java:10", "valueMap": {"BEFORE": "子任务处理人", "AFTER": "子任务处理人"}},
            ],
        }
        write(self.root, "decision-table.json", bad)
        collapsed = run(self.root)
        self.assertEqual(collapsed.returncode, 2, collapsed.stdout)
        self.assertIn("mapped_values<2", collapsed.stdout)

        # 1b. Three codes collapsed onto only two dimension values -> BLOCKED with 多对一折叠
        write(self.root, "exploration/subtypes.json", {
            "schemaVersion": 1,
            "subtypes": [
                {"parent": "TaskSignMode", "values": ["BEFORE", "AFTER", "MIXED"],
                 "evidence": "SignMode.java:10", "differsIn": "flow_or_state"}
            ],
        })
        bad_partial = {
            "schemaVersion": 1,
            "dimensions": [
                {"name": "开关", "values": ["关", "开"]},
                {"name": "操作主体", "values": ["主审批人", "前序子任务", "后序子任务"]},
            ],
            "rows": [
                {"values": {"开关": "关"}, "status": "covered", "scenarios": ["SCN-OFF"], "expected": "关闭态统一处理",
                 "guardBranch": True, "sameOutcome": {"操作主体": "开关关闭前不涉及操作主体"}},
                {"values": {"开关": "开", "操作主体": "主审批人"}, "status": "covered", "scenarios": ["SCN-1"], "expected": "主审批人结果"},
                {"values": {"开关": "开", "操作主体": "前序子任务"}, "status": "covered", "scenarios": ["SCN-2"], "expected": "前序子任务结果"},
                {"values": {"开关": "开", "操作主体": "后序子任务"}, "status": "covered", "scenarios": ["SCN-3"], "expected": "后序子任务结果"},
            ],
            "expansions": [
                {"kind": "subtype", "parent": "TaskSignMode", "values": ["BEFORE", "AFTER", "MIXED"],
                 "evidence": "SignMode.java:10", "valueMap": {"BEFORE": "前序子任务", "AFTER": "后序子任务", "MIXED": "后序子任务"}},
            ],
        }
        write(self.root, "decision-table.json", bad_partial)
        partial_collapsed = run(self.root)
        self.assertEqual(partial_collapsed.returncode, 2, partial_collapsed.stdout)
        self.assertIn("多对一折叠", partial_collapsed.stdout)

        write(self.root, "exploration/subtypes.json", {
            "schemaVersion": 1,
            "subtypes": [
                {"parent": "TaskSignMode", "values": ["BEFORE", "AFTER"],
                 "evidence": "SignMode.java:10", "differsIn": "flow_or_state"}
            ],
        })

        # 2. Proper 1-to-1 refinement into parent dimension + attempt to swallow via sameOutcome -> BLOCKED
        refined = {
            "schemaVersion": 1,
            "dimensions": [
                {"name": "开关", "values": ["关", "开"]},
                {"name": "操作主体", "values": ["主审批人", "前序子任务", "后序子任务"]},
            ],
            "rows": [
                {"values": {"开关": "关"}, "status": "covered", "scenarios": ["SCN-OFF"], "expected": "关闭态统一处理",
                 "sameOutcome": {"操作主体": "漏标 guardBranch 尝试吞并子类型轴"}},
                {"values": {"开关": "开", "操作主体": "主审批人"}, "status": "covered", "scenarios": ["SCN-1"], "expected": "主审批人结果"},
                {"values": {"开关": "开", "操作主体": "前序子任务"}, "status": "covered", "scenarios": ["SCN-2"], "expected": "前序子任务结果"},
                {"values": {"开关": "开", "操作主体": "后序子任务"}, "status": "covered", "scenarios": ["SCN-3"], "expected": "后序子任务结果"},
            ],
            "expansions": [
                {"kind": "subtype", "parent": "TaskSignMode", "values": ["BEFORE", "AFTER"],
                 "evidence": "SignMode.java:10", "valueMap": {"BEFORE": "前序子任务", "AFTER": "后序子任务"}},
            ],
        }
        write(self.root, "decision-table.json", refined)
        swallowed = run(self.root)
        self.assertEqual(swallowed.returncode, 2, swallowed.stdout)
        self.assertIn("未标 guardBranch=true", swallowed.stdout)

        # 3. Marking true guardBranch passes
        refined["rows"][0]["guardBranch"] = True
        write(self.root, "decision-table.json", refined)
        ok = run(self.root)
        self.assertEqual(ok.returncode, 0, ok.stdout)

    def test_decision_table_blocks_same_flow_subtypes_when_baseline_branches_exist(self):
        baseline = Path(self.root) / "baseline"
        (baseline / "enums").mkdir(parents=True)
        (baseline / "svc").mkdir(parents=True)
        (baseline / "enums/RouteModeEnum.java").write_text(
            "public enum RouteModeEnum {\n  DIRECT,\n  REROUTE\n}\n", encoding="utf-8"
        )
        (baseline / "svc/RouteService.java").write_text(
            "public class RouteService {\n"
            "  void handle(RouteModeEnum m) {\n"
            "    if (m == RouteModeEnum.DIRECT) {\n      go();\n    } else if (m == RouteModeEnum.REROUTE) {\n      reroute();\n    }\n"
            "  }\n"
            "}\n",
            encoding="utf-8",
        )
        (Path(self.root) / "cases").mkdir(parents=True, exist_ok=True)
        (Path(self.root) / "cases/exploration.md").write_text("检查 svc/RouteService.java:2-6\n", encoding="utf-8")
        write(self.root, "exploration/subtypes.json", {
            "schemaVersion": 1,
            "subtypes": [{
                "parent": "RouteModeEnum", "values": ["DIRECT", "REROUTE"],
                "evidence": "enums/RouteModeEnum.java:1",
                "usageSites": ["svc/RouteService.java:3"],
                "differsIn": "same_flow",
                "sameFlowReason": "试图声称两条路径完全等价无需展开",
            }],
        })
        write(self.root, "decision-table.json", {
            "schemaVersion": 1,
            "dimensions": [{"name": "开关", "values": ["开", "关"]}],
            "rows": [
                {"values": {"开关": "开"}, "status": "covered", "scenarios": ["S1"], "expected": "开结果"},
                {"values": {"开关": "关"}, "status": "covered", "scenarios": ["S2"], "expected": "关结果"},
            ],
            "expansions": [
                {"kind": "subtype", "parent": "RouteModeEnum", "values": ["DIRECT", "REROUTE"],
                 "evidence": "enums/RouteModeEnum.java:1", "sameOutcome": "强行忽略分支"},
            ],
        })
        res = run(self.root)
        self.assertEqual(res.returncode, 2, res.stdout)
        self.assertIn("存在控制流/状态分支", res.stdout)

    def test_active_when_allows_same_outcome_outside_scope_while_locking_active_branch(self):
        write(self.root, "exploration/subtypes.json", {
            "schemaVersion": 1,
            "subtypes": [
                {"parent": "LegacyRejectEnum", "values": ["END_FLOW", "RETURN_NODE"],
                 "evidence": "Legacy.java:5", "differsIn": "flow_or_state"}
            ],
        })
        table_data = {
            "schemaVersion": 1,
            "dimensions": [
                {"name": "开关", "values": ["关闭", "开启"]},
                {"name": "重审方式", "values": ["重开", "继续"]},
                {"name": "旧拒绝策略", "values": ["终止", "退回指定节点"], "activeWhen": {"开关": "关闭"}},
            ],
            "rows": [
                # Outside activeWhen (开关=开启): sameOutcome omits 旧拒绝策略 without guardBranch=true -> ALLOWED
                {"values": {"开关": "开启", "重审方式": "重开"}, "status": "covered",
                 "scenarios": ["SCN-RE"], "expected": "从起点重审",
                 "sameOutcome": {"旧拒绝策略": "开关开启后采用新重审方式，不走存量拒绝策略"}},
                {"values": {"开关": "开启", "重审方式": "继续"}, "status": "covered",
                 "scenarios": ["SCN-CONT"], "expected": "从驳回节点继续",
                 "sameOutcome": {"旧拒绝策略": "开关开启后采用新重审方式，不走存量拒绝策略"}},
                # Inside activeWhen (开关=关闭): trying to omit 旧拒绝策略 with sameOutcome -> BLOCKED
                {"values": {"开关": "关闭"}, "status": "covered",
                 "scenarios": ["SCN-OFF"], "expected": "开关关闭沿用旧规则",
                 "sameOutcome": {"重审方式": "不展示", "旧拒绝策略": "试图吞并旧策略"}},
            ],
            "expansions": [
                {"kind": "subtype", "parent": "LegacyRejectEnum", "values": ["END_FLOW", "RETURN_NODE"],
                 "evidence": "Legacy.java:5", "valueMap": {"END_FLOW": "终止", "RETURN_NODE": "退回指定节点"}},
            ],
        }
        write(self.root, "decision-table.json", table_data)
        blocked = run(self.root)
        self.assertEqual(blocked.returncode, 2, blocked.stdout)
        self.assertIn("旧拒绝策略", blocked.stdout)

        table_data["rows"][2:] = [
            {"values": {"开关": "关闭", "旧拒绝策略": "终止"}, "status": "covered",
             "scenarios": ["SCN-OFF-END"], "expected": "关闭时按终止结束流程",
             "sameOutcome": {"重审方式": "开关关闭时不展示重审方式"}},
            {"values": {"开关": "关闭", "旧拒绝策略": "退回指定节点"}, "status": "covered",
             "scenarios": ["SCN-OFF-RET"], "expected": "关闭时退回模型指定节点",
             "sameOutcome": {"重审方式": "开关关闭时不展示重审方式"}},
        ]
        write(self.root, "decision-table.json", table_data)
        passed = run(self.root)
        self.assertEqual(passed.returncode, 0, passed.stdout)

    def test_blocks_mechanical_clone_rows_with_identical_expected(self):
        rows = []
        dims = [{"name": "a", "values": ["1", "2", "3", "4"]},
                {"name": "b", "values": ["x", "y", "z", "w", "u", "v", "t"]}]
        for av in ("1", "2", "3", "4"):
            for bv in ("x", "y", "z", "w", "u", "v", "t"):
                rows.append({
                    "values": {"a": av, "b": bv}, "status": "covered",
                    "scenarios": [f"SCN-{av}-{bv}"],
                    "expected": "一模一样的预期结果" if av == "1" else f"差异结果-{av}-{bv}",
                })
        write(self.root, "decision-table.json", {"schemaVersion": 1, "dimensions": dims, "rows": rows})
        blocked = run(self.root)
        self.assertEqual(blocked.returncode, 2, blocked.stdout)
        self.assertIn("机械笛卡尔克隆", blocked.stdout)

    def test_blocks_skeleton_masked_clones_and_excess_guard_branches(self):
        nodes = [f"节点{i:02d}" for i in range(1, 15)]
        dims = [
            {"name": "mode", "values": ["open", "closed"]},
            {"name": "node", "values": nodes},
        ]
        rows = []
        for idx, nv in enumerate(nodes, 1):
            rows.append({
                "values": {"mode": "open", "node": nv},
                "status": "covered",
                "scenarios": [f"SCN-OPEN-{idx}"],
                "expected": f"开关开启时对 {nv} 执行主路径处理并展示统一提示文案",
            })
            rows.append({
                "values": {"mode": "closed", "node": nv},
                "status": "covered",
                "guardBranch": True,
                "scenarios": [f"SCN-CLOSED-{idx}"],
                "expected": f"守卫分流-{idx}",
            })
        write(self.root, "decision-table.json", {"schemaVersion": 1, "dimensions": dims, "rows": rows})
        blocked = run(self.root)
        self.assertEqual(blocked.returncode, 2, blocked.stdout)
        self.assertIn("模板骨架", blocked.stdout)
        self.assertIn("guardBranch=true", blocked.stdout)

    def test_blocks_defensive_meta_expected_even_in_small_table(self):
        dims = [
            {"name": "mode", "values": ["A", "B"]},
            {"name": "tier", "values": ["1", "2", "3", "4"]},
        ]
        rows = [
            {
                "values": {"mode": m, "tier": t},
                "status": "covered",
                "scenarios": [f"SCN-{m}-{t}"],
                "expected": "确认前不采用唯一规则，只验证能到达该组合",
            }
            for m in ("A", "B")
            for t in ("1", "2", "3", "4")
        ]
        write(self.root, "decision-table.json", {"schemaVersion": 1, "dimensions": dims, "rows": rows})
        blocked = run(self.root)
        self.assertEqual(blocked.returncode, 2, blocked.stdout)
        self.assertIn("逃避判定的元表述", blocked.stdout)

    def test_value_map_supports_one_to_many_refinement_and_forbids_out_of_scope_same_outcome(self):
        write(self.root, "exploration/subtypes.json", {
            "schemaVersion": 1,
            "subtypes": [
                {"parent": "DoneOpEnum", "values": ["APPROVAL", "TRANSFER", "ADD_SIGN"],
                 "evidence": "DoneOp.java:10", "differsIn": "flow_or_state"},
                {"parent": "SignDirEnum", "values": ["BEFORE", "AFTER"],
                 "evidence": "SignDir.java:10", "differsIn": "flow_or_state"},
                {"parent": "CrmStatusEnum", "values": ["DRAFT", "APPROVED"],
                 "evidence": "CrmStatus.java:10", "differsIn": "out_of_scope",
                 "outOfScopeRef": "impact-analysis.json:CRM-H1",
                 "sameFlowReason": "CRM 业务单据状态机属未闭环跨模块 handoff"},
            ],
        })
        table_data = {
            "schemaVersion": 1,
            "dimensions": [
                {"name": "驳回人身份", "family": "subject", "values": ["原节点审批人", "转办接手人", "前加签处理人", "后加签处理人"]},
            ],
            "rows": [
                {"values": {"驳回人身份": "原节点审批人"}, "status": "covered", "scenarios": ["S1"], "expected": "原节点审批人结果"},
                {"values": {"驳回人身份": "转办接手人"}, "status": "covered", "scenarios": ["S2"], "expected": "转办接手人结果"},
                {"values": {"驳回人身份": "前加签处理人"}, "status": "covered", "scenarios": ["S3"], "expected": "前加签处理人结果"},
                {"values": {"驳回人身份": "后加签处理人"}, "status": "covered", "scenarios": ["S4"], "expected": "后加签处理人结果"},
            ],
            "expansions": [
                {"kind": "subtype", "parent": "DoneOpEnum", "values": ["APPROVAL", "TRANSFER", "ADD_SIGN"],
                 "evidence": "DoneOp.java:10",
                 "valueMap": {"APPROVAL": "原节点审批人", "TRANSFER": "转办接手人", "ADD_SIGN": ["前加签处理人", "后加签处理人"]}},
                {"kind": "subtype", "parent": "SignDirEnum", "values": ["BEFORE", "AFTER"],
                 "evidence": "SignDir.java:10",
                 "valueMap": {"BEFORE": "前加签处理人", "AFTER": "后加签处理人"}},
                {"kind": "subtype", "parent": "CrmStatusEnum", "values": ["DRAFT", "APPROVED"],
                 "evidence": "CrmStatus.java:10",
                 "sameOutcome": "试图用 sameOutcome 掩盖 out_of_scope 枚举"},
            ],
        }
        write(self.root, "decision-table.json", table_data)
        blocked = run(self.root)
        self.assertEqual(blocked.returncode, 2, blocked.stdout)
        self.assertIn("禁止在 decision-table.json 的 subtype 中用 sameOutcome/waiver 掩盖", blocked.stdout)

        table_data["expansions"][2] = {
            "kind": "subtype", "parent": "CrmStatusEnum", "values": ["DRAFT", "APPROVED"],
            "evidence": "CrmStatus.java:10",
            "outOfScopeRef": "impact-analysis.json:CRM-H1",
            "note": "CRM 业务单据状态机属未闭环跨模块 handoff，由待确认事项评审",
        }
        write(self.root, "decision-table.json", table_data)
        passed = run(self.root)
        self.assertEqual(passed.returncode, 0, passed.stdout)


def _closed():
    return table([row("原审批人", "重新发起", scenarios=["SCN-01"], expected="出现两种方式"),
                  row("原审批人", "继续审批", "out_of_scope", reason="本轮不含从当前节点继续审批的改造，该方式沿用基线行为"),
                  row("转办接手人", "重新发起", "out_of_scope", reason="转办接手人不在本轮角色范围内，PRD 没有要求覆盖该角色"),
                  row("转办接手人", "继续审批", "out_of_scope", reason="本轮不含从当前节点继续审批的改造，该方式沿用基线行为")])


class ExpandTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_expand_writes_the_full_cartesian_matrix(self):
        build(self.root, [row("原审批人", "重新发起", scenarios=["SCN-01"], expected="e"),
                          row("原审批人", "继续审批", "out_of_scope", reason="本轮不含从当前节点继续审批的改造，该方式沿用基线行为"),
                          row("转办接手人", "重新发起", "out_of_scope", reason="转办接手人不在本轮角色范围内，PRD 没有要求覆盖该角色"),
                          row("转办接手人", "继续审批", "out_of_scope", reason="本轮不含从当前节点继续审批的改造，该方式沿用基线行为")],
              cases=[{"caseId": "CASE-01", "scenarioId": "SCN-01"}])
        result = run(self.root, "expand")
        self.assertEqual(result.returncode, 0, result.stdout)
        matrix = json.loads((Path(self.root) / "cases/coverage-matrix.json").read_text(encoding="utf-8"))
        self.assertEqual(len(matrix["cells"]), 4)
        covered = [cell for cell in matrix["cells"] if cell["status"] == "covered"]
        self.assertEqual(covered[0]["caseIds"], ["CASE-01"])
        self.assertTrue(all(cell.get("reason") for cell in matrix["cells"] if cell["status"] != "covered"))

    def test_expand_refuses_covered_cell_without_a_case(self):
        build(self.root, [row("原审批人", "重新发起", scenarios=["SCN-01"], expected="e"),
                          row("原审批人", "继续审批", "out_of_scope", reason="本轮不含从当前节点继续审批的改造，该方式沿用基线行为"),
                          row("转办接手人", "重新发起", "out_of_scope", reason="转办接手人不在本轮角色范围内，PRD 没有要求覆盖该角色"),
                          row("转办接手人", "继续审批", "out_of_scope", reason="本轮不含从当前节点继续审批的改造，该方式沿用基线行为")],
              cases=[{"caseId": "CASE-01", "scenarioId": "SCN-99"}])
        result = run(self.root, "expand")
        self.assertEqual(result.returncode, 2)
        self.assertFalse((Path(self.root) / "cases/coverage-matrix.json").exists())

    def test_folded_unknown_persists_its_assumption(self):
        write(self.root, "decision-table.json", {
            "schemaVersion": 1,
            "dimensions": [{"name": "方式", "values": ["重新发起", "继续审批"]}],
            "rows": [{"values": {"方式": "重新发起"}, "status": "covered",
                      "scenarios": ["SCN-01"], "expected": "弹窗出现两种方式"},
                     {"values": {"方式": "继续审批"}, "status": "unknown", "risk": "low",
                      "affectsAcceptance": False,
                      "reason": "PRD 没有写继续审批的入口位置，但入口位置不改变验收结论",
                      "assumption": "按基线行为放在同一驳回弹窗内"}],
            "defaults": [],
            "expansions": WAIVERS})
        write(self.root, "cases.json", [{"caseId": "CASE-01", "scenarioId": "SCN-01"}])
        result = run(self.root, "expand")
        self.assertEqual(result.returncode, 0, result.stdout)
        note = (Path(self.root) / "cases/assumptions.md").read_text(encoding="utf-8")
        self.assertIn("按基线行为放在同一驳回弹窗内", note)
        self.assertIn("继续审批 | 按基线行为放在同一驳回弹窗内", note)
        self.assertTrue(json.loads(result.stdout)["assumptions"].endswith("cases/assumptions.md"))

    def test_pending_rows_and_defaults_are_independent_of_risk(self):
        build(self.root, [row("原审批人", "重新发起", "unknown", risk="low",
                              reason="需求没有规定重新提交后待办归属", assumption="沿用原审批人"),
                          row("原审批人", "继续审批", "unknown", risk="high", affectsAcceptance=False,
                              reason="契约确认入口位置不影响待办归属", assumption="沿用现有入口")],
              defaults=[{"values": {"角色": "转办接手人"}, "status": "unknown", "risk": "medium",
                         "affectsAcceptance": True, "reason": "需求没有规定接手后的待办归属"}], cases=[])
        result = run(self.root)
        self.assertEqual(result.returncode, 0, result.stdout)
        report = json.loads(result.stdout)
        self.assertEqual({(item["risk"], item["sourceRef"]) for item in report["pendingReview"]},
                         {("low", "cases/decision-table.json#/rows/0"),
                          ("medium", "cases/decision-table.json#/defaults/0")})
        self.assertEqual(report["counts"]["unknown"], 4)
        self.assertEqual(len(report["folded"]), 1)
        result = run(self.root, "expand")
        self.assertEqual(result.returncode, 0, result.stdout)
        note = (Path(self.root) / "cases/assumptions.md").read_text(encoding="utf-8")
        self.assertIn("沿用现有入口", note)
        self.assertNotIn("沿用原审批人", note)

    def test_no_folded_unknown_still_writes_the_section(self):
        build(self.root, [row("原审批人", "重新发起", scenarios=["SCN-01"], expected="出现两种方式"),
                          row("原审批人", "继续审批", "out_of_scope",
                              reason="从当前节点继续审批沿用基线行为，本轮没有改动"),
                          row("转办接手人", "重新发起", "out_of_scope",
                              reason="转办接手人不在本轮角色范围内，PRD 没有要求覆盖"),
                          row("转办接手人", "继续审批", "out_of_scope",
                              reason="转办接手人不在本轮角色范围内，PRD 没有要求覆盖")],
              cases=[{"caseId": "CASE-01", "scenarioId": "SCN-01"}])
        self.assertEqual(run(self.root, "expand").returncode, 0)
        note = (Path(self.root) / "cases/assumptions.md").read_text(encoding="utf-8")
        self.assertIn("本轮没有需要合并口径的未规定组合", note)

    def test_expand_needs_cases_before_it_can_claim_coverage(self):
        build(self.root, [row("原审批人", "重新发起", scenarios=["SCN-01"], expected="e"),
                          row("原审批人", "继续审批", "out_of_scope", reason="本轮不含从当前节点继续审批的改造，该方式沿用基线行为"),
                          row("转办接手人", "重新发起", "out_of_scope", reason="转办接手人不在本轮角色范围内，PRD 没有要求覆盖该角色"),
                          row("转办接手人", "继续审批", "out_of_scope", reason="本轮不含从当前节点继续审批的改造，该方式沿用基线行为")])
        result = run(self.root, "expand")
        self.assertEqual(result.returncode, 2)
        self.assertTrue(any("先按决策表生成用例" in item for item in json.loads(result.stdout)["errors"]))


if __name__ == "__main__":
    unittest.main()
