import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
SCRIPT = SCRIPTS / "coverage_check.py"
sys.path.insert(0, str(SCRIPTS))
AXIS_FAMILIES = ("subject", "lifecycle", "trigger", "target", "quantity", "permission", "repeat", "boundary")

PRD = "1. 开关默认关闭，由配置人手动开启。\n2. 开启后驳回人必须选择一种重新审批方式。\n"
WAIVER = "本需求只改审批开关文案，这一族形态在需求文本里没有任何对应行为可测"
OUT_OF_SCOPE = {
    "status": "out_of_scope",
    "reason": "跨租户场景不属于本次需求授权范围，由平台权限专项覆盖",
    "reviewer": "产品经理",
    "approvalRef": "REQ-评审-0031",
}


def write(root, name, data):
    path = Path(root) / "cases" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def axes(**families):
    """families: 族 → 维度名；其余形态族写豁免理由。"""
    declared = {key: {"dimension": name} for key, name in families.items()}
    for key in AXIS_FAMILIES:
        declared.setdefault(key, {"waiver": WAIVER})
    return declared


def matrix(dimensions, cells, families=None):
    return {"dimensions": dimensions, "cells": cells,
            "axes": axes(**(families or {"subject": dimensions[0]["name"]}))}


def build(root, extra_ac=None, matrix_data=None, matrix_cells=None, ac_text="开关默认关闭", assertions=None):
    run = Path(root)
    (run / "cases/sources").mkdir(parents=True, exist_ok=True)
    (run / "cases/sources/prd.md").write_text(PRD, encoding="utf-8")
    acs = [{"acId": "AC-1-01", "requirementId": "REQ-1", "sourceRef": "cases/sources/prd.md:1", "text": ac_text}]
    write(root, "acs.json", acs + (extra_ac or []))
    write(root, "scenarios.json", [{"scenarioId": "SCN-01", "title": "开关默认关闭", "acIds": ["AC-1-01"]}])
    write(root, "cases.json", [{
        "caseId": "CASE-01", "title": "开关默认关闭", "scenarioIds": ["SCN-01"],
        "steps": [{"id": "s1", "action": "进入模型编辑页", "kind": "action"}],
        "assertions": assertions or [{"stepId": "s1", "expected": "开关为关闭"}],
    }])
    write(root, "impact-analysis.json", {
        "sourceUnits": [{"unitId": "SU-1", "sourceExcerpt": "开关默认关闭", "evidenceRef": "cases/sources/prd.md:1",
                         "disposition": "covered", "obligationIds": ["OBL-1"]},
                        {"unitId": "SU-2", "sourceExcerpt": "必须选择方式", "evidenceRef": "cases/sources/prd.md:2",
                         "disposition": "covered", "obligationIds": ["OBL-2"]}],
        "obligations": [{"obligationId": "OBL-1", "acIds": ["AC-1-01"]},
                        {"obligationId": "OBL-2", "acIds": ["AC-1-01"]}],
    })
    if matrix_data is None and matrix_cells is not None:
        matrix_data = matrix([{"name": "方式", "values": ["重新发起", "继续审批"]}], matrix_cells)
    if matrix_data is None:
        matrix_data = matrix(
            [{"name": "方式", "values": ["重新发起", "继续审批"]}],
            [{"values": {"方式": "重新发起"}, "status": "covered", "caseIds": ["CASE-01"]},
             {"values": {"方式": "继续审批"}, "status": "not_applicable",
              "reason": "本轮需求不涉及继续审批分支的任何行为变化"}])
    write(root, "coverage-matrix.json", matrix_data)


def run(root, *args):
    return subprocess.run([sys.executable, str(SCRIPT), str(root), *args],
                          capture_output=True, text=True)


def write_review(path, titles):
    from openpyxl import Workbook
    path.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "用例主表"
    sheet.append(["场景名称", "用例标题"])
    for title in titles:
        sheet.append(["配置", title])
    workbook.save(path)


class CoverageCheckTest(unittest.TestCase):
    def test_passes_when_chain_and_matrix_are_complete(self):
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp)
            done = run(tmp)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn("PASSED", done.stdout)
            self.assertIn("覆盖率：综合", done.stdout)

    def test_blocks_on_matrix_hole(self):
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp, matrix_data=matrix(
                [{"name": "方式", "values": ["重新发起", "继续审批"]}],
                [{"values": {"方式": "重新发起"}, "status": "covered", "caseIds": ["CASE-01"]}]))
            done = run(tmp)
            self.assertEqual(done.returncode, 2)
            self.assertIn("组合矩阵缺单元", done.stdout)

    def test_blocks_on_uncovered_gap_cell_and_missing_scenario(self):
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp,
                  extra_ac=[{"acId": "AC-1-02", "requirementId": "REQ-1", "sourceRef": "cases/sources/prd.md:2"}],
                  matrix_data=matrix(
                      [{"name": "方式", "values": ["重新发起", "继续审批"]}],
                      [{"values": {"方式": "重新发起"}, "status": "covered", "caseIds": ["CASE-01"]},
                       {"values": {"方式": "继续审批"}, "status": "gap", "reason": "缺少继续审批用例"}]))
            done = run(tmp)
            self.assertEqual(done.returncode, 2)
            self.assertIn("验收标准没有场景：AC-1-02", done.stdout)
            self.assertIn("组合矩阵单元缺口", done.stdout)

    def test_missing_irrelevant_axis_is_allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            dims = [{"name": "方式", "values": ["重新发起", "继续审批"]}]
            data = matrix(dims, [{"values": {"方式": "重新发起"}, "status": "covered", "caseIds": ["CASE-01"]},
                                 {"values": {"方式": "继续审批"}, "status": "not_applicable",
                                  "reason": "本轮需求不涉及继续审批分支的任何行为变化"}])
            data["axes"].pop("lifecycle")
            build(tmp, matrix_data=data)
            done = run(tmp)
            self.assertEqual(done.returncode, 0, done.stdout)

    def test_short_axis_waiver_is_allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            dims = [{"name": "方式", "values": ["重新发起", "继续审批"]}]
            data = matrix(dims, [{"values": {"方式": "重新发起"}, "status": "covered", "caseIds": ["CASE-01"]},
                                 {"values": {"方式": "继续审批"}, "status": "not_applicable",
                                  "reason": "本轮需求不涉及继续审批分支的任何行为变化"}])
            data["axes"]["trigger"] = {"waiver": "不适用"}
            build(tmp, matrix_data=data)
            done = run(tmp)
            self.assertEqual(done.returncode, 0, done.stdout)

    def test_axis_can_be_declared_on_the_dimension(self):
        with tempfile.TemporaryDirectory() as tmp:
            dims = [{"name": "加签方向", "family": "subject", "values": ["无", "向前", "向后"]}]
            cells = [{"values": {"加签方向": value}, "status": "covered", "caseIds": ["CASE-01"]}
                     for value in ("无", "向前", "向后")]
            data = {"dimensions": dims, "cells": cells,
                    "axes": {key: {"waiver": WAIVER} for key in AXIS_FAMILIES if key != "subject"}}
            build(tmp, matrix_data=data)
            done = run(tmp)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_out_of_scope_needs_reason_reviewer_and_approval_ref(self):
        with tempfile.TemporaryDirectory() as tmp:
            dims = [{"name": "角色", "values": ["发起人", "外部审计员"]},
                    {"name": "方式", "values": ["重新发起", "继续审批"]}]
            cells = [{"values": {"角色": "发起人", "方式": "重新发起"}, "status": "covered",
                      "caseIds": ["CASE-01"]},
                     {"values": {"角色": "发起人", "方式": "继续审批"}, "status": "covered",
                      "caseIds": ["CASE-01"]},
                     {"values": {"角色": "外部审计员", "方式": "重新发起"}, "status": "covered",
                      "caseIds": ["CASE-01"]},
                     {"values": {"角色": "外部审计员", "方式": "继续审批"}, "status": "out_of_scope",
                      "reason": "跨租户场景不属于本次需求授权范围，由平台权限专项覆盖"}]
            families = {"subject": "角色", "target": "方式"}
            build(tmp, matrix_data=matrix(dims, cells, families=families))
            done = run(tmp)
            self.assertEqual(done.returncode, 2)
            self.assertIn("out_of_scope 未经签署", done.stdout)
            self.assertIn("reviewer", done.stdout)
            cells[3] = dict(cells[3], **{k: v for k, v in OUT_OF_SCOPE.items() if k != "status"})
            build(tmp, matrix_data=matrix(dims, cells, families=families))
            done = run(tmp)
            self.assertNotIn("out_of_scope 未经签署", done.stdout)

    def test_blocks_when_a_value_has_only_signed_scope_exclusions(self):
        with tempfile.TemporaryDirectory() as tmp:
            dims = [{"name": "加签方向", "values": ["无", "向前"]},
                    {"name": "驳回后路径", "values": ["经过原节点", "不经过原节点"]}]
            cells = [{"values": {"加签方向": "无", "驳回后路径": "经过原节点"}, "status": "covered",
                      "caseIds": ["CASE-01"]},
                     {"values": {"加签方向": "无", "驳回后路径": "不经过原节点"}, "status": "covered",
                      "caseIds": ["CASE-01"]}]
            for path in ("经过原节点", "不经过原节点"):
                cells.append(dict(OUT_OF_SCOPE, values={"加签方向": "向前", "驳回后路径": path}))
            build(tmp, matrix_data=matrix(dims, cells, families={"subject": "加签方向"}))
            done = run(tmp)
            self.assertEqual(done.returncode, 2)
            self.assertIn("取值没有任何用例或不适用说明：加签方向=向前", done.stdout)

    def test_pairwise_pairs_must_be_settled(self):
        with tempfile.TemporaryDirectory() as tmp:
            dims = [{"name": "角色", "values": ["发起人", "审批人"]},
                    {"name": "开关", "values": ["开", "关"]}]
            cells = [{"values": {"角色": "发起人", "开关": "开"}, "status": "covered", "caseIds": ["CASE-01"]},
                     {"values": {"角色": "发起人", "开关": "关"}, "status": "covered", "caseIds": ["CASE-01"]},
                     {"values": {"角色": "审批人", "开关": "开"}, "status": "covered", "caseIds": ["CASE-01"]}]
            build(tmp, matrix_data=matrix(dims, cells, families={"subject": "角色", "lifecycle": "开关"}))
            done = run(tmp)
            self.assertEqual(done.returncode, 2)
            self.assertIn("二维组合未定论：角色=审批人 × 开关=关", done.stdout)

    def test_short_not_applicable_reason_is_allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            dims = [{"name": "方式", "values": ["重新发起", "继续审批"]}]
            cells = [{"values": {"方式": "重新发起"}, "status": "covered", "caseIds": ["CASE-01"]},
                     {"values": {"方式": "继续审批"}, "status": "not_applicable", "reason": "不涉及"}]
            build(tmp, matrix_data=matrix(dims, cells))
            done = run(tmp)
            self.assertEqual(done.returncode, 0, done.stdout)

    def test_quantifier_wording_does_not_gate_coverage(self):
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp, ac_text="由其任意一人审批即可", assertions=[
                {"stepId": "s1", "expected": "甲、乙均可看到并处理该待办"}])
            done = run(tmp)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_covered_by_expands_and_merges(self):
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp, matrix_data={
                "dimensions": [{"name": "方式", "values": ["重新发起", "继续审批"]}],
                "axes": axes(subject="方式"),
                "coveredBy": [{"caseIds": ["CASE-01"], "values": {"方式": "重新发起"}}],
                "cells": [{"values": {"方式": "继续审批"}, "status": "not_applicable",
                           "reason": "本轮需求不涉及继续审批分支的任何行为变化"}],
            })
            done = run(tmp)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_hard_cell_cap_blocks_and_can_be_allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            dims = [{"name": f"d{i}", "values": ["a", "b"]} for i in range(11)]
            build(tmp, matrix_data={"dimensions": dims, "axes": axes(subject="d0"),
                                    "coveredBy": [{"caseIds": ["CASE-01"], "values": {}}]})
            done = run(tmp)
            self.assertEqual(done.returncode, 2)
            self.assertIn("超过硬上限", done.stdout)
            allowed = run(tmp, "--allow-large-matrix")
            self.assertNotIn("超过硬上限", allowed.stdout)

    def test_matrix_over_60_cells_no_longer_forces_cutting_a_dimension(self):
        with tempfile.TemporaryDirectory() as tmp:
            dims = [{"name": "角色", "values": ["发起人", "审批人", "管理员"]},
                    {"name": "路径", "values": ["p1", "p2", "p3", "p4", "p5"]},
                    {"name": "方式", "values": ["重新发起", "继续"]},
                    {"name": "开关", "values": ["开", "关"]}]
            build(tmp, matrix_data={"dimensions": dims,
                                    "axes": axes(subject="角色", lifecycle="开关", trigger="路径", target="方式"),
                                    "coveredBy": [{"caseIds": ["CASE-01"], "values": {}}]})
            done = run(tmp)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_blocks_when_obligation_has_no_assertion_backed_case(self):
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp)
            impact = json.loads((Path(tmp) / "cases/impact-analysis.json").read_text(encoding="utf-8"))
            impact["obligations"].append({"obligationId": "OBL-3", "acIds": ["AC-9-99"]})
            write(tmp, "impact-analysis.json", impact)
            done = run(tmp)
            self.assertEqual(done.returncode, 2)
            self.assertIn("OBL-3 的验收标准没有落到带断言的用例", done.stdout)

    def test_coverage_below_threshold_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            dims = [{"name": "角色", "values": ["发起人", "审批人"]}]
            cells = [{"values": {"角色": "发起人"}, "status": "covered", "caseIds": ["CASE-01"]},
                     dict(OUT_OF_SCOPE, values={"角色": "审批人"})]
            build(tmp, matrix_data=matrix(dims, cells, families={"subject": "角色"}))
            done = run(tmp)
            self.assertEqual(done.returncode, 2)
            self.assertIn("覆盖率未达阈值", done.stdout)
            self.assertIn("组合矩阵 50%", done.stdout)

    def test_coverage_threshold_is_configurable(self):
        with tempfile.TemporaryDirectory() as tmp:
            dims = [{"name": "角色", "values": ["发起人", "外部审计员"]},
                    {"name": "方式", "values": ["重新发起", "继续审批"]}]
            cells = [{"values": {"角色": "发起人", "方式": "重新发起"}, "status": "covered",
                      "caseIds": ["CASE-01"]},
                     {"values": {"角色": "发起人", "方式": "继续审批"}, "status": "covered",
                      "caseIds": ["CASE-01"]},
                     {"values": {"角色": "外部审计员", "方式": "重新发起"}, "status": "covered",
                      "caseIds": ["CASE-01"]},
                     dict(OUT_OF_SCOPE, values={"角色": "外部审计员", "方式": "继续审批"})]
            families = {"subject": "角色", "target": "方式"}
            build(tmp, matrix_data=matrix(dims, cells, families=families))
            blocked = run(tmp)
            self.assertEqual(blocked.returncode, 2)
            self.assertIn("组合矩阵 75%", blocked.stdout)
            (Path(tmp) / "argus-model.json").write_text(
                json.dumps({"coverage": {"matrixCoverage": 0.75, "score": 0.7}}), encoding="utf-8")
            done = run(tmp)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_matrix_without_decision_table_only_warns(self):
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp)
            done = run(tmp)
            self.assertEqual(done.returncode, 0, done.stdout)
            self.assertIn("未写决策表", done.stdout)

    def test_decision_table_drift_from_the_matrix_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp, matrix_cells=[
                {"values": {"方式": "重新发起"}, "status": "covered", "caseIds": ["CASE-01"]},
                {"values": {"方式": "继续审批"}, "status": "not_applicable",
                 "reason": "本轮不涉及从当前节点继续审批，沿用基线行为"}])
            write(tmp, "decision-table.json", {
                "schemaVersion": 1,
                "dimensions": [{"name": "方式", "values": ["重新发起", "继续审批"]}],
                "rows": [{"values": {"方式": "重新发起"}, "status": "covered",
                          "scenarios": ["SCN-01"], "expected": "弹窗出现两种方式"},
                         {"values": {"方式": "继续审批"}, "status": "out_of_scope",
                          "reason": "本轮不涉及从当前节点继续审批，沿用基线行为"}],
            })
            done = run(tmp)
            self.assertEqual(done.returncode, 2)
            self.assertIn("决策表", done.stdout)

    def test_decision_table_covered_row_without_its_case_blocks_here_too(self):
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp)
            write(tmp, "decision-table.json", {
                "schemaVersion": 1,
                "dimensions": [{"name": "方式", "values": ["重新发起", "继续审批"]}],
                "rows": [{"values": {"方式": "重新发起"}, "status": "covered",
                          "scenarios": ["SCN-MISSING"], "expected": "弹窗出现两种方式"},
                         {"values": {"方式": "继续审批"}, "status": "not_applicable",
                          "reason": "本轮不涉及从当前节点继续审批，沿用基线行为"}],
            })
            done = run(tmp)
            self.assertEqual(done.returncode, 2)
            self.assertIn("没有用例", done.stdout)

    def test_unknown_cell_registered_by_the_decision_table_is_not_a_gap(self):
        with tempfile.TemporaryDirectory() as tmp:
            roles = ["发起人", "审批人", "转办接手人", "加签处理人", "管理员",
                     "部门主管", "财务", "法务", "外部顾问", "审计员"]
            cells = [{"values": {"角色": role}, "status": "covered", "caseIds": ["CASE-01"]}
                     for role in roles[:-1]]
            cells.append({"values": {"角色": roles[-1]}, "status": "unknown",
                          "reason": "PRD 没有规定外部审计员驳回后任务归谁，需产品确认"})
            build(tmp, matrix_data=matrix(
                [{"name": "角色", "values": roles}], cells, families={"subject": "角色"}))
            rows = [{"values": {"角色": role}, "status": "covered", "scenarios": [f"SCN-R{index}"],
                     "expected": "驳回后出现两种处理方式"} for index, role in enumerate(roles[:-1])]
            original = json.loads((Path(tmp) / "cases/cases.json").read_text(encoding="utf-8"))
            original.extend(
                {"caseId": f"CASE-R{index}", "scenarioId": f"SCN-R{index}",
                 "steps": [{"id": "s1", "action": "驳回"}],
                 "assertions": [{"stepId": "s1", "expected": "出现两种方式"}]}
                for index in range(len(roles) - 1))
            write(tmp, "cases.json", original)
            rows.append({"values": {"角色": roles[-1]}, "status": "unknown", "risk": "high",
                         "reason": "PRD 没有规定外部审计员驳回后任务归谁，需产品确认"})
            write(tmp, "decision-table.json", {
                "schemaVersion": 1,
                "dimensions": [{"name": "角色", "values": roles}],
                "rows": rows,
                "expansions": [
                    {"kind": "surface", "waiver": "本表没有来源点名的界面文案、随选项变化的说明、可选字段或字数上限"},
                    {"kind": "subtype", "waiver": "本表角色已是最细取值，检索后没有再拆开的子类型"},
                    {"kind": "both-arms", "waiver": "本表没有第二条会改变结果的原因，选择轴本身已经完整"},
                    {"kind": "identity", "waiver": "本表的规则不按标识回找变更前的原对象，没有改名或替换后的查找"},
                ],
            })
            done = run(tmp)
            self.assertEqual(done.returncode, 0, done.stdout)
            self.assertIn("组合矩阵 90%", done.stdout)

            from coverage_check import check
            root = Path(tmp)
            (root / "argus-model.json").write_text(
                json.dumps({"coverage": {"matrixCoverage": 0.95}}), encoding="utf-8")
            strict = check(root)
            review = check(root, for_review=True)
            self.assertTrue(any("覆盖率未达阈值" in gap for gap in strict["gaps"]))
            self.assertFalse(review["gaps"], review["gaps"])
            self.assertTrue(any("组合预期确认后复核" in warning for warning in review["warnings"]))
            self.assertEqual(review["coverage"], strict["coverage"])

    def test_unregistered_unknown_cell_still_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp, matrix_cells=[
                {"values": {"方式": "重新发起"}, "status": "covered", "caseIds": ["CASE-01"]},
                {"values": {"方式": "继续审批"}, "status": "unknown",
                 "reason": "PRD 没有规定从当前节点继续审批时任务归谁，需产品确认"}])
            done = run(tmp)
            self.assertEqual(done.returncode, 2)
            self.assertIn("未定论", done.stdout)

    def test_p0_cases_must_appear_in_the_matrix(self):
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp)
            data = json.loads((Path(tmp) / "cases/cases.json").read_text(encoding="utf-8"))
            data[0]["priority"] = "P0"
            write(tmp, "cases.json", data)
            matrix_data = json.loads((Path(tmp) / "cases/coverage-matrix.json").read_text(encoding="utf-8"))
            matrix_data["cells"][0]["caseIds"] = []
            write(tmp, "coverage-matrix.json", matrix_data)
            blocked = run(tmp)
            self.assertEqual(blocked.returncode, 2)
            self.assertIn("P0 用例没有落在组合矩阵任何单元", blocked.stdout)
            matrix_data["cells"] = matrix_data["cells"][1:]
            matrix_data["coveredBy"] = [{"caseIds": ["CASE-01"], "values": {"方式": "重新发起"}}]
            write(tmp, "coverage-matrix.json", matrix_data)
            done = run(tmp)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_requires_matrix(self):
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp)
            (Path(tmp) / "cases/coverage-matrix.json").unlink()
            done = run(tmp)
            self.assertEqual(done.returncode, 2)
            self.assertIn("coverage-matrix.json", done.stdout)

    def test_blocks_when_scenario_packs_more_than_three_acs(self):
        with tempfile.TemporaryDirectory() as tmp:
            extra = [
                {"acId": f"AC-1-0{i}", "requirementId": "REQ-1", "sourceRef": "cases/sources/prd.md:1", "text": f"规则{i}"}
                for i in (2, 3, 4)
            ]
            build(tmp, extra_ac=extra)
            write(tmp, "scenarios.json", [{
                "scenarioId": "SCN-01",
                "title": "大杂烩场景",
                "acIds": ["AC-1-01", "AC-1-02", "AC-1-03", "AC-1-04"],
            }])
            done = run(tmp)
            self.assertEqual(done.returncode, 2, done.stdout)
            self.assertIn("打包了 4 条验收标准（上限 3）", done.stdout)

    def test_blocks_when_case_aggregates_more_than_three_acs(self):
        with tempfile.TemporaryDirectory() as tmp:
            extra = [
                {"acId": f"AC-1-0{i}", "requirementId": "REQ-1", "sourceRef": "cases/sources/prd.md:1", "text": f"规则{i}"}
                for i in (2, 3, 4)
            ]
            build(tmp, extra_ac=extra)
            write(tmp, "scenarios.json", [
                {"scenarioId": "SCN-01", "title": "场景一", "acIds": ["AC-1-01", "AC-1-02"]},
                {"scenarioId": "SCN-02", "title": "场景二", "acIds": ["AC-1-03", "AC-1-04"]},
            ])
            write(tmp, "cases.json", [{
                "caseId": "CASE-01", "title": "合并用例", "scenarioIds": ["SCN-01", "SCN-02"],
                "steps": [{"id": "s1", "action": "执行", "kind": "action"}],
                "assertions": [{"stepId": "s1", "expected": "通过"}],
            }])
            done = run(tmp)
            self.assertEqual(done.returncode, 2, done.stdout)
            self.assertIn("合并了 4 条验收标准（上限 3）", done.stdout)

    def test_regeneration_ignores_history_and_explicit_comparison_only_reports_differences(self):
        with tempfile.TemporaryDirectory() as tmp:
            runs_dir = Path(tmp) / "runs"
            prev_run = runs_dir / "run-old"
            curr_run = runs_dir / "run-new"
            build(prev_run)
            build(curr_run)
            for target in (prev_run, curr_run):
                imp = json.loads((target / "cases/impact-analysis.json").read_text(encoding="utf-8"))
                imp["sources"] = [{"sourceId": "PRD-1", "sourceHash": "same-sha-123"}]
                write(target, "impact-analysis.json", imp)
            previous = prev_run / "deliverables/审批用例(V0.3).xlsx"
            write_review(previous, [f"旧用例{i}" for i in range(6)] + ["旧用例0（续）"])
            (curr_run / "manifest.json").write_text(json.dumps({
                "cases": {"historyBaseline": str(previous)},
            }), encoding="utf-8")
            done = run(curr_run)
            self.assertEqual(done.returncode, 0, done.stdout)
            self.assertNotIn("历史", done.stdout)
            compared = run(curr_run, "--previous", str(previous))
            self.assertEqual(compared.returncode, 0, compared.stdout)
            self.assertIn("仅历史 6 条 / 仅当前 1 条", compared.stdout)
            self.assertNotIn("baselineRatio", compared.stdout)
            self.assertFalse((curr_run / "cases/history-diff.md").exists())

            verify = subprocess.run([sys.executable, str(SCRIPTS / "verify_all.py"), str(curr_run),
                                     "--cases", "--previous", str(previous)], capture_output=True, text=True)
            coverage = json.loads(verify.stdout)["sections"]["coverage"]
            self.assertEqual(coverage["status"], "PASSED", coverage)
            self.assertEqual(coverage["historyDiff"]["baseline"], str(previous.resolve()))
            self.assertEqual(coverage["coverage"]["score"], 1.0)

    def test_history_request_without_approved_baseline_is_reported_without_blocking(self):
        with tempfile.TemporaryDirectory() as tmp:
            runs_dir = Path(tmp) / "runs"
            curr_run = runs_dir / "run-new"
            build(curr_run)
            (curr_run / "manifest.json").write_text('{"scope":{"feature":"审批"}}', encoding="utf-8")
            write_review(runs_dir / "unapproved/deliverables/审批用例(V0.3).xlsx", ["旧用例"])
            (runs_dir / "unapproved/manifest.json").write_text(
                '{"gates":{"humanCaseReview":{"status":"BLOCKED"}}}', encoding="utf-8")
            done = run(curr_run, "--latest-approved")
            self.assertEqual(done.returncode, 0, done.stdout)
            self.assertIn("未找到同范围且人工评审通过", done.stdout)
            missing = run(curr_run, "--previous", str(runs_dir / "missing.xlsx"))
            self.assertEqual(missing.returncode, 0, missing.stdout)
            self.assertIn("历史评审表读取失败", missing.stdout)

    def test_latest_approved_selects_newer_same_feature_even_with_fewer_titles(self):
        with tempfile.TemporaryDirectory() as tmp:
            runs_dir = Path(tmp) / "runs"
            curr_run = runs_dir / "run-curr"
            build(curr_run)
            (curr_run / "manifest.json").write_text('{"scope":{"feature":"审批"}}', encoding="utf-8")
            for name, feature, status, count, day in (
                ("old", "审批", "PASSED", 8, 1),
                ("recent", "审批", "PASSED", 2, 2),
                ("unreviewed", "审批", "BLOCKED", 3, 3),
                ("other-feature", "开票", "PASSED", 4, 4),
                ("changed-after-review", "审批", "PASSED", 5, 5),
            ):
                target = runs_dir / name
                xlsx = target / f"deliverables/{feature}用例(V1.0).xlsx"
                write_review(xlsx, [f"{name}-{i}" for i in range(count)])
                os.utime(xlsx, (100 - day, 100 - day))
                review = {"status": status, "reviewedAt": f"2026-11-0{day}T12:00:00Z"}
                if name == "changed-after-review":
                    review["artifactHashes"] = {"cases/cases.xlsx": "a" * 64}
                (target / "manifest.json").write_text(json.dumps({
                    "scope": {"feature": feature},
                    "gates": {"humanCaseReview": review},
                }), encoding="utf-8")
            done = run(curr_run, "--latest-approved")
            self.assertEqual(done.returncode, 0, done.stdout)
            self.assertIn("recent/deliverables/", done.stdout)
            self.assertIn("仅历史 2 条 / 仅当前 1 条", done.stdout)

    def test_blocks_duplicate_title_clone_scenarios_and_cases(self):
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp)
            write(tmp, "scenarios.json", [
                {"scenarioId": "SCN-01", "title": "原审批人选择重新发起", "expected": "从起点重审", "acIds": ["AC-1-01"]},
                {"scenarioId": "SCN-02", "title": "原审批人选择重新发起", "expected": "从起点重审", "acIds": ["AC-1-01"]},
            ])
            write(tmp, "cases.json", [
                {
                    "caseId": "CASE-01", "title": "原审批人选择重新发起", "scenarioIds": ["SCN-01"],
                    "steps": [{"id": "s1", "action": "驳回"}],
                    "assertions": [{"stepId": "s1", "expected": "从起点重审"}],
                },
                {
                    "caseId": "CASE-02", "title": "原审批人选择重新发起", "scenarioIds": ["SCN-02"],
                    "steps": [{"id": "s1", "action": "驳回"}],
                    "assertions": [{"stepId": "s1", "expected": "从起点重审"}],
                },
            ])
            res = run(tmp)
            self.assertEqual(res.returncode, 2, res.stdout)
            self.assertIn("重复标题克隆", res.stdout)

    def test_blocks_shared_expected_clones_and_defensive_expectations(self):
        import coverage_check
        shared_exp = "按照统一口径生成最终结算明细并保留原有历史记录"
        scenarios = [
            {"scenarioId": f"SCN-{i}", "title": f"子渠道方案-{i}-执行验证", "expected": shared_exp, "acIds": ["AC-1-01"]}
            for i in range(1, 7)
        ] + [
            {"scenarioId": "SCN-DEF", "title": "争议分歧检查", "expected": "确认前不采用唯一计费预期", "acIds": ["AC-1-01"]}
        ]
        gaps = coverage_check.scenario_granularity_gaps(scenarios)
        self.assertTrue(any("相同预期克隆" in g for g in gaps), gaps)
        self.assertTrue(any("逃避判定的元表述" in g for g in gaps), gaps)


class PhaseGateWiringTest(unittest.TestCase):
    """覆盖自检必须由 cases 门禁强制执行，不能只靠 agent 记得跑脚本。"""

    def gate_gaps(self, tmp):
        sys.path.insert(0, str(SCRIPTS.parents[1] / "argus/scripts"))
        import phase_gate

        gate = phase_gate.Gate(Path(tmp))
        gate.cases()
        return gate.gaps

    def test_cases_gate_reports_coverage_gaps(self):
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp)
            data = json.loads((Path(tmp) / "cases/coverage-matrix.json").read_text(encoding="utf-8"))
            data["cells"][0]["caseIds"] = ["missing-case"]
            (Path(tmp) / "cases/coverage-matrix.json").write_text(json.dumps(data), encoding="utf-8")
            self.assertTrue([gap for gap in self.gate_gaps(tmp) if gap.startswith("用例覆盖未闭合")])

    def test_gate_skips_coverage_for_runs_without_generated_cases(self):
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp)
            for name in ("acs.json", "scenarios.json", "coverage-matrix.json"):
                (Path(tmp) / "cases" / name).unlink()
            self.assertFalse([gap for gap in self.gate_gaps(tmp) if gap.startswith("覆盖率自检")])
            self.assertFalse([gap for gap in self.gate_gaps(tmp) if gap.startswith("用例覆盖未闭合")])


if __name__ == "__main__":
    unittest.main()


class CoverageScoreThresholdTest(unittest.TestCase):
    def setUp(self):
        from coverage_check import DEFAULT_THRESHOLDS, coverage_report
        self.report = coverage_report
        self.defaults = dict(DEFAULT_THRESHOLDS)

    def stats(self, covered, total):
        return {"total": total, "notApplicable": 0, "covered": covered}

    def test_both_parts_exactly_at_threshold_pass(self):
        report = self.report(0.9, self.stats(9, 10), self.defaults)
        self.assertEqual(report["gaps"], [])

    def test_score_is_not_a_separate_gate_when_not_stricter_than_parts(self):
        report = self.report(0.8, self.stats(10, 10), self.defaults)
        self.assertEqual(len(report["gaps"]), 1)
        self.assertIn("规则", report["gaps"][0])
        self.assertNotIn("综合", report["gaps"][0])

    def test_stricter_score_threshold_still_blocks(self):
        limits = dict(self.defaults, score=0.95)
        report = self.report(0.92, self.stats(92, 100), limits)
        self.assertTrue(any("综合" in gap for gap in report["gaps"]))
        self.assertEqual(self.report(0.95, self.stats(95, 100), limits)["gaps"], [])


def use_collected_pdf_text(root, normalized):
    """把冻结文本换成 PDF 采集产出的 normalized.txt，单元引用随之改指。"""
    run_dir = Path(root)
    (run_dir / "cases/sources/prd.md").unlink()
    text = run_dir / "cases/source-collection/PRD-PDF/normalized.txt"
    text.parent.mkdir(parents=True)
    text.write_text(normalized, encoding="utf-8")
    impact = json.loads((run_dir / "cases/impact-analysis.json").read_text(encoding="utf-8"))
    for unit in impact["sourceUnits"]:
        unit["evidenceRef"] = unit["evidenceRef"].replace("cases/sources/prd.md",
                                                          "run://cases/source-collection/PRD-PDF/normalized.txt")
    write(root, "impact-analysis.json", impact)
    return impact


class RequirementTextGateTest(unittest.TestCase):
    def test_rule_lines_in_collected_pdf_text_are_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp)
            use_collected_pdf_text(tmp, PRD + "3. 再次提交后按所选方式回到对应节点继续审批。\n")
            done = run(tmp)
            self.assertEqual(done.returncode, 2, done.stdout)
            self.assertIn("规则行未被来源单元覆盖：source-collection/PRD-PDF/normalized.txt:3", done.stdout)

    def test_collected_pdf_text_with_every_rule_covered_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp)
            use_collected_pdf_text(tmp, PRD)
            done = run(tmp)
            self.assertEqual(done.returncode, 0, done.stdout)

    def test_blocks_without_any_frozen_requirement_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp)
            (Path(tmp) / "cases/sources/prd.md").unlink()
            done = run(tmp)
            self.assertEqual(done.returncode, 2, done.stdout)
            self.assertIn("没有可核对规则行的需求文本", done.stdout)


class CollectedUnitAlignmentTest(unittest.TestCase):
    def collect(self, root, unit_ids):
        path = Path(root) / "cases/source-collection/PRD-PDF/units.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps([{"unitId": uid, "disposition": "covered"} for uid in unit_ids]
                                   + [{"unitId": "B-TITLE", "disposition": "not_applicable"}]), encoding="utf-8")

    def test_blocks_when_collected_units_are_silently_collapsed(self):
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp)
            self.collect(tmp, ["SU-1", "SU-2", "B-0003", "B-0004"])
            done = run(tmp)
            self.assertEqual(done.returncode, 2, done.stdout)
            self.assertIn("2 个单元未进入 impact-analysis.sourceUnits", done.stdout)
            self.assertIn("B-0003", done.stdout)
            self.assertNotIn("B-TITLE", done.stdout)

    def test_explicit_merge_needs_a_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp)
            self.collect(tmp, ["SU-1", "SU-2", "B-0003"])
            impact = json.loads((Path(tmp) / "cases/impact-analysis.json").read_text(encoding="utf-8"))
            impact["sourceUnits"][1]["mergedUnitIds"] = ["B-0003"]
            write(tmp, "impact-analysis.json", impact)
            done = run(tmp)
            self.assertEqual(done.returncode, 2, done.stdout)
            self.assertIn("缺少 mergeReason", done.stdout)

            impact["sourceUnits"][1]["mergeReason"] = "B-0003 是 SU-2 在 PDF 换行处断开的后半句"
            write(tmp, "impact-analysis.json", impact)
            done = run(tmp)
            self.assertEqual(done.returncode, 0, done.stdout)


class ExplicitAcMergeTest(unittest.TestCase):
    def build_two_explicit(self, root, merge_reason=None):
        build(root, extra_ac=[{"acId": "AC-1-02", "requirementId": "REQ-1", "sourceRef": "cases/sources/prd.md:2"}])
        prd = Path(root) / "cases/sources/prd.md"
        prd.write_text(PRD + "| AC-1-01 | 开关默认关闭 |\n| AC-1-02 | 必须选择方式 |\n", encoding="utf-8")
        scenario = {"scenarioId": "SCN-01", "title": "开关与方式", "acIds": ["AC-1-01", "AC-1-02"]}
        if merge_reason:
            scenario["mergeReason"] = merge_reason
        write(root, "scenarios.json", [scenario])

    def test_blocks_when_explicit_acs_share_a_scenario_without_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.build_two_explicit(tmp)
            done = run(tmp)
            self.assertEqual(done.returncode, 2, done.stdout)
            self.assertIn("合并了 2 条 PRD 显式 AC", done.stdout)

    def test_merge_with_reason_passes_the_granularity_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.build_two_explicit(tmp, merge_reason="两条 AC 在同一次保存中同时生效，无法单独触发")
            done = run(tmp)
            self.assertNotIn("PRD 显式 AC", done.stdout)


class MergeReasonQualityTest(unittest.TestCase):
    def test_short_reused_or_oversized_merges_are_rejected(self):
        from coverage_check import collected_unit_gaps, explicit_ac_merge_gaps, MAX_MERGED_UNITS
        with tempfile.TemporaryDirectory() as tmp:
            cases_dir = Path(tmp) / "cases"
            ids = [f"B-{i}" for i in range(MAX_MERGED_UNITS + 3)]
            (cases_dir / "source-collection/PDF").mkdir(parents=True)
            (cases_dir / "source-collection/PDF/units.json").write_text(
                json.dumps([{"unitId": uid, "disposition": "covered"} for uid in ids + ["U1", "U2"]]), encoding="utf-8")
            reason = "两行是同一条规则在 PDF 换行处断开"
            short = collected_unit_gaps(cases_dir, [{"unitId": "U1", "mergedUnitIds": ids[:1], "mergeReason": "同规则"},
                                                    {"unitId": "U2"}])
            self.assertTrue(any("过短" in g for g in short), short)
            self.assertTrue(any("B-0" in g and "未进入" in g for g in short), short)

            reused = collected_unit_gaps(cases_dir, [{"unitId": "U1", "mergedUnitIds": ids[:1], "mergeReason": reason},
                                                     {"unitId": "U2", "mergedUnitIds": ids[1:2], "mergeReason": reason}])
            self.assertTrue(any("复用同一句" in g for g in reused), reused)

            big = collected_unit_gaps(cases_dir, [{"unitId": "U1", "mergedUnitIds": ids, "mergeReason": reason},
                                                  {"unitId": "U2"}])
            self.assertTrue(any(f"超过 {MAX_MERGED_UNITS} 个" in g for g in big), big)

        scenarios = [{"scenarioId": "S1", "acIds": ["AC-1-01", "AC-1-02"], "mergeReason": "两条 AC 在同一次保存中同时生效"},
                     {"scenarioId": "S2", "acIds": ["AC-1-03", "AC-1-04"], "mergeReason": "两条 AC 在同一次保存中同时生效"}]
        gaps = explicit_ac_merge_gaps(scenarios, ["AC-1-01", "AC-1-02", "AC-1-03", "AC-1-04"])
        self.assertEqual(len(gaps), 1, gaps)
        self.assertIn("S2 与 S1 复用同一句", gaps[0])


class DraftRuleLineTest(unittest.TestCase):
    def test_rule_line_gaps_run_before_any_cases_exist(self):
        from coverage_check import rule_line_gaps
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp)
            (Path(tmp) / "cases/cases.json").unlink()
            impact = json.loads((Path(tmp) / "cases/impact-analysis.json").read_text(encoding="utf-8"))
            impact["sourceUnits"][1]["obligationIds"] = ["AC-1-01"]
            gaps, _ = rule_line_gaps(Path(tmp), impact, ["AC-1-01"])
            self.assertEqual(gaps, ["来源单元引用未知义务 AC-1-01：sources/prd.md:2"])
