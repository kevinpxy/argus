import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/emit_cases.py"
spec = importlib.util.spec_from_file_location("emit_cases", SCRIPT)
emit_cases = importlib.util.module_from_spec(spec)
spec.loader.exec_module(emit_cases)

generation_spec = importlib.util.spec_from_file_location("generation", ROOT / "scripts/generation.py")
generation = importlib.util.module_from_spec(generation_spec)
generation_spec.loader.exec_module(generation)

HEADER = "\t".join(emit_cases.HEADERS)


def row(**fields):
    values = {key: "" for key in emit_cases.HEADERS}
    values.update(fields)
    return "\t".join(values[key] for key in emit_cases.HEADERS)


class EmitCasesTest(unittest.TestCase):
    def sample(self):
        return "\n".join([
            HEADER,
            row(caseId="C1", scenarioId="S1", title="甲驳回", priority="P0", suite="ui",
                spec="reject.spec.ts", fixtures="甲已登录", stepId="s1", kind="setup",
                action="甲打开待办", exemption="只准备待办"),
            row(caseId="C1", stepId="s2", action="甲驳回", expected="待办消失"),
        ]) + "\n"

    def test_check_blocks_a_step_without_assertion_before_writing(self):
        text = "\n".join([
            HEADER,
            row(caseId="C1", scenarioId="S1", title="甲驳回", priority="P0", suite="ui",
                spec="reject.spec.ts", stepId="s1", action="甲打开待办", expected="看到待办"),
            row(caseId="C1", stepId="s2", action="甲驳回"),
        ]) + "\n"
        with self.assertRaisesRegex(ValueError, "s2: missing assertion"):
            emit_cases.convert(text)

    def test_convert_aggregates_errors_across_all_cases(self):
        text = "\n".join([
            HEADER,
            row(caseId="C1", scenarioId="S1", title="甲驳回", priority="P0", suite="ui",
                spec="reject.spec.ts", stepId="s1", action="甲打开待办", expected="看到待办"),
            row(caseId="C1", stepId="s2", action="甲驳回"),
            row(caseId="C2", scenarioId="S2", title="乙通过", priority="P0", suite="ui",
                spec="approve.spec.ts", stepId="s1", action="乙审批"),
        ]) + "\n"
        with self.assertRaises(ValueError) as ctx:
            emit_cases.convert(text)
        msg = str(ctx.exception)
        self.assertIn("C1", msg)
        self.assertIn("C2", msg)

        budget_text = "\n".join([
            HEADER,
            row(caseId="C1", scenarioId="S1", title="长" * 43, priority="P0", suite="ui",
                spec="reject.spec.ts", stepId="s1", action="甲驳回", expected="待办消失"),
            row(caseId="C2", scenarioId="S2", title="宽" * 43, priority="P0", suite="ui",
                spec="approve.spec.ts", stepId="s1", action="乙通过", expected="流转完成"),
        ]) + "\n"
        with self.assertRaises(ValueError) as ctx2:
            emit_cases.convert(budget_text)
        msg2 = str(ctx2.exception)
        self.assertIn("C1", msg2)
        self.assertIn("C2", msg2)

    def test_placeholder_template_cases_are_blocked(self):
        tpl_step = "\n".join([
            HEADER,
            row(caseId="C1", scenarioId="S1", title="开关默认关闭", priority="P0", suite="ui",
                fixtures="流程模型开关处于默认状态", stepId="s1", kind="setup",
                action="准备：流程实例与审批账号已就绪", exemption="准备数据"),
            row(caseId="C1", stepId="s2", action="执行场景：开关默认关闭", expected="开关默认关闭"),
        ]) + "\n"
        with self.assertRaisesRegex(ValueError, "placeholder step action"):
            emit_cases.convert(tpl_step)

        dup_fix = "\n".join([
            HEADER,
            row(caseId="C1", scenarioId="S1", title="开关默认关闭", priority="P0", suite="ui",
                fixtures="开关默认关闭", stepId="s1", action="进入流程模型设置", expected="开关默认关闭"),
        ]) + "\n"
        with self.assertRaisesRegex(ValueError, "fixtures duplicates title"):
            emit_cases.convert(dup_fix)

        prep_tpl = "\n".join([
            HEADER,
            row(caseId="C1", scenarioId="S1", title="开关默认关闭", priority="P0", suite="ui",
                fixtures="配置人已登录", stepId="s1", kind="setup",
                action="准备测试数据：配置人已登录", exemption="准备环境"),
            row(caseId="C1", stepId="s2", action="进入流程模型设置", expected="开关默认关闭"),
        ]) + "\n"
        with self.assertRaisesRegex(ValueError, "placeholder step action"):
            emit_cases.convert(prep_tpl)

        coarse_ev = "\n".join([
            HEADER,
            row(caseId="C1", scenarioId="S1", title="开关默认关闭", priority="P0", suite="ui",
                fixtures="配置人已登录", stepId="s1", action="进入流程模型设置",
                expected="开关默认关闭", evidence="run://cases/sources/prd.md:149-400"),
        ]) + "\n"
        with self.assertRaisesRegex(ValueError, "coarse evidence span"):
            emit_cases.convert(coarse_ev)

    def test_rows_become_a_sealed_case(self):
        cases = emit_cases.convert(self.sample().replace("reject.spec.ts", ""), ["AC-1"])
        self.assertNotIn("automationRef", cases[0])
        self.assertEqual(cases[0]["automationIntent"], "ui")
        task = {"scenarioIds": ["S1"], "acIds": ["AC-1"]}
        generation.validate_case(cases[0], task, "draft")
        generation.validate_automation_ref(cases[0], task, 1, {"cases.json": "x"}, "cases")

    def test_fixture_notation_is_free_but_foreign_ac_fails(self):
        text = "\n".join([
            HEADER,
            row(caseId="C1", scenarioId="S1", title="甲驳回", priority="P0", suite="ui",
                spec="reject.spec.ts", fixtures="status=REJECTED", stepId="s1",
                action="查看 AC-2", expected="仍是已驳回"),
        ]) + "\n"
        with self.assertRaisesRegex(ValueError, "review text blocked"):
            emit_cases.convert(text)
        review = [{"caseId": "C1", "group": "驳回", "title": "甲驳回", "fixtures": ["当前为已驳回"],
                   "steps": ["查看审批单"], "expected": ["仍是已驳回"],
                   "stepSources": [["s1"]], "expectedSources": [[0]]}]
        self.assertEqual(emit_cases.convert(text, review=review)[0]["fixtures"], ["status=REJECTED"])
        with self.assertRaisesRegex(ValueError, "场景名称不能为空"):
            emit_cases.convert(text, review=[{**review[0], "group": ""}])
        with self.assertRaisesRegex(ValueError, "AC outside this slice"):
            emit_cases.convert(text.replace("status=REJECTED", "甲已登录"), ["AC-1"])

    def test_review_budget_failure_writes_no_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); source = root / "rows.tsv"; target = root / "cases.json"
            source.write_text(self.sample().replace("甲驳回", "长" * 43))
            result = subprocess.run([sys.executable, str(SCRIPT), "--tsv", str(source), "--out", str(target)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 2, result.stdout)
            self.assertIn("title", json.loads(result.stdout)["reason"])
            self.assertFalse(target.exists())

    def test_cli_check_writes_nothing_and_out_writes_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "G1.rows.tsv"
            source.write_text(self.sample(), encoding="utf-8")
            checked = subprocess.run([sys.executable, str(SCRIPT), "--tsv", str(source), "--check"],
                                     capture_output=True, text=True)
            self.assertEqual(checked.returncode, 0, checked.stdout)
            self.assertEqual(json.loads(checked.stdout)["cases"], 1)
            self.assertEqual(list(root.iterdir()), [source])
            target = root / "G1" / "1" / "cases.json"
            written = subprocess.run([sys.executable, str(SCRIPT), "--tsv", str(source), "--out", str(target)],
                                     capture_output=True, text=True)
            self.assertEqual(written.returncode, 0, written.stdout)
            self.assertEqual(json.loads(target.read_text(encoding="utf-8"))[0]["caseId"], "C1")

    def test_group_column_and_default_group_flag_validate_review_group(self):
        cases = emit_cases.convert(self.sample(), default_group="驳回流程")
        self.assertEqual(cases[0]["review"]["group"], "驳回流程")
        with self.assertRaisesRegex(ValueError, "场景名称过长"):
            emit_cases.convert(self.sample(), default_group="这是一个明显超过十二个汉字宽度的超长业务场景大类名称")
        tsv_with_group = "\n".join([
            "\t".join((*emit_cases.HEADERS, "group")),
            "\t".join([row(caseId="C1", scenarioId="S1", title="甲驳回", priority="P0", suite="ui",
                           fixtures="甲已登录", stepId="s1", kind="action", action="甲驳回", expected="待办消失"), "配置开关"]),
        ]) + "\n"
        grouped = emit_cases.convert(tsv_with_group)
        self.assertEqual(grouped[0]["review"]["group"], "配置开关")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "rows.tsv"
            out = root / "cases.json"
            src.write_text(self.sample(), encoding="utf-8")
            res = subprocess.run([sys.executable, str(SCRIPT), "--tsv", str(src), "--group", "驳回流程", "--out", str(out)],
                                 capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stdout)
            self.assertEqual(json.loads(out.read_text(encoding="utf-8"))[0]["review"]["group"], "驳回流程")

    def test_cheatsheet_quotes_the_script_headers_and_errors(self):
        text = (ROOT / "references/script-cheatsheet.md").read_text(encoding="utf-8")
        units = importlib.util.spec_from_file_location("source_units", ROOT / "scripts/source_units.py")
        source_units = importlib.util.module_from_spec(units)
        units.loader.exec_module(source_units)
        baseline = importlib.util.spec_from_file_location("assemble_baseline", ROOT / "scripts/assemble_baseline.py")
        assemble = importlib.util.module_from_spec(baseline)
        baseline.loader.exec_module(assemble)
        self.assertIn("\t".join(source_units.HEADERS), text)
        self.assertIn("\t".join(assemble.BINDINGS), text)
        self.assertIn("\t".join(emit_cases.HEADERS), text)
        for phrase in ("invalid baselineHash", "evidence span > 3 lines",
                       "同一 AC 的场景或优先级不一致", "同一需求的正文不一致",
                       "绑定表表头必须是", "TSV header must be unitId,sourceIds",
                       "TSV header must be caseId", "input overlaps worker directory",
                       "missing assertion or explained setup/cleanup exemption"):
            self.assertIn(phrase, text)


if __name__ == "__main__":
    unittest.main()
