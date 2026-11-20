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

    def test_atomic_seal_writes_cases_notes_and_receipt_in_one_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp).resolve()
            cases = run / "cases"
            (cases / "sources").mkdir(parents=True)
            prd = cases / "sources/prd.md"
            prd.write_text("# 审批配置 V1.0\n\n| 版本 | 日期 | 说明 |\n| --- | --- | --- |\n| V1.0 | 2026-11-19 | 初始 |\n\n1. 甲驳回。\n", encoding="utf-8")
            (run / "manifest.json").write_text(json.dumps({"schemaVersion": 1, "runId": "r1"}), encoding="utf-8")
            (cases / "acs.json").write_text(json.dumps([{"acId": "AC-1", "text": "开关关闭", "sourceRef": "run://cases/sources/prd.md:7-7"}]), encoding="utf-8")
            (cases / "scenarios.json").write_text(json.dumps([{"scenarioId": "S1", "acIds": ["AC-1"], "title": "甲驳回"}]), encoding="utf-8")
            (cases / "impact-analysis.json").write_text(json.dumps({
                "sources": [{"sourceId": "PRD", "sourceRef": "run://cases/sources/prd.md", "sourceHash": generation.file_hash(prd)}],
                "sourceUnits": [{"unitId": "U1", "obligationIds": ["OB-1"], "evidenceRef": "run://cases/sources/prd.md:7-7", "sourceExcerpt": "甲驳回", "disposition": "covered"}],
                "obligations": [{"obligationId": "OB-1", "acIds": ["AC-1"], "expected": "待办消失"}],
            }), encoding="utf-8")
            (cases / "decision-table.json").write_text(json.dumps({
                "dimensions": [{"name": "d", "values": ["a", "b"]}],
                "rows": [
                    {"values": {"d": "a"}, "status": "covered", "scenarios": ["S1"], "expected": "待办消失"},
                    {"values": {"d": "b"}, "status": "not_applicable", "reason": "不涉及该分支"},
                ],
            }), encoding="utf-8")
            spec_path = run / "spec.json"
            spec_path.write_text(json.dumps({"tasks": [
                {"taskId": "G1", "group": "驳回流程", "scenarioIds": ["S1"], "caseIds": ["C1"]},
            ]}), encoding="utf-8")
            init_res = generation.init_plan(run, spec=json.loads(spec_path.read_text()), check_draft_gate=True)
            gen_dir = Path(init_res["plan"]).parent

            tsv = gen_dir / "G1.rows.tsv"
            notes = gen_dir / "G1.notes.md"
            notes.write_text("无待确认事项\n", encoding="utf-8")
            # Invalid TSV must fail cleanly without creating attempt dir
            tsv.write_text(self.sample().replace("甲驳回", "长" * 43), encoding="utf-8")
            bad = subprocess.run([sys.executable, str(SCRIPT), "--tsv", str(tsv), "--notes", str(notes),
                                  "--root", str(gen_dir), "--seal", "G1"], capture_output=True, text=True)
            self.assertEqual(bad.returncode, 2, bad.stdout)
            self.assertFalse((gen_dir / "G1/1").exists())

            # TSV placed inside attempt dir must be rejected before writing
            stray_dir = gen_dir / "G1/1"
            stray_dir.mkdir(parents=True)
            stray_tsv = stray_dir / "G1.rows.tsv"
            stray_tsv.write_text(self.sample(), encoding="utf-8")
            bad_loc = subprocess.run([sys.executable, str(SCRIPT), "--tsv", str(stray_tsv), "--notes", str(notes),
                                      "--root", str(gen_dir), "--seal", "G1"], capture_output=True, text=True)
            self.assertEqual(bad_loc.returncode, 2, bad_loc.stdout)
            self.assertIn("独占输出目录", json.loads(bad_loc.stdout)["reason"])
            stray_tsv.unlink()

            # Valid TSV seals atomically in one call
            tsv.write_text(self.sample(), encoding="utf-8")
            ok = subprocess.run([sys.executable, str(SCRIPT), "--tsv", str(tsv), "--notes", str(notes),
                                 "--root", str(gen_dir), "--seal", "G1"], capture_output=True, text=True)
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
            payload = json.loads(ok.stdout)
            self.assertEqual(payload["status"], "PASSED")
            self.assertEqual(payload["attempt"], 1)
            self.assertTrue((gen_dir / "G1/1/cases.json").is_file())
            self.assertTrue((gen_dir / "G1/1/notes.md").is_file())
            self.assertTrue((gen_dir / "G1/1/result.json").is_file())
            self.assertEqual(json.loads((gen_dir / "G1/1/cases.json").read_text(encoding="utf-8"))[0]["review"]["group"], "驳回流程")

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
