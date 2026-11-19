import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import subtype_probe  # noqa: E402


class SubtypeProbeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.baseline = self.root / "baseline"
        (self.baseline / "src/enums").mkdir(parents=True)
        (self.baseline / "src/service").mkdir(parents=True)
        (self.root / "cases/exploration").mkdir(parents=True)

        (self.baseline / "src/enums/DispatchModeEnum.java").write_text(
            "public enum DispatchModeEnum {\n"
            "  IMMEDIATE,\n"
            "  SCHEDULED,\n"
            "  BATCH\n"
            "}\n",
            encoding="utf-8",
        )
        (self.baseline / "src/enums/DisplayLabelEnum.java").write_text(
            "public enum DisplayLabelEnum {\n"
            "  OK,\n"
            "  WARN\n"
            "}\n",
            encoding="utf-8",
        )
        (self.baseline / "src/service/OrderDispatcherService.java").write_text(
            "import enums.DispatchModeEnum;\n"
            "import enums.DisplayLabelEnum;\n"
            "public class OrderDispatcherService {\n"
            "  public void run(DispatchModeEnum mode) {\n"
            "    if (mode == DispatchModeEnum.IMMEDIATE) {\n"
            "      executeNow();\n"
            "    } else if (mode == DispatchModeEnum.SCHEDULED) {\n"
            "      enqueueTimer();\n"
            "    }\n"
            "  }\n"
            "  public String labelOf(DisplayLabelEnum l) {\n"
            "    if (l == DisplayLabelEnum.OK) {\n"
            "      return \"正常\";\n"
            "    }\n"
            "    if (l == DisplayLabelEnum.WARN) {\n"
            "      return \"告警\";\n"
            "    }\n"
            "    return \"\";\n"
            "  }\n"
            "}\n",
            encoding="utf-8",
        )
        (self.root / "cases/exploration.md").write_text(
            "# 轻量探索\n"
            "核心服务位于 src/service/OrderDispatcherService.java:4-11 ，涉及 DispatchModeEnum 与 DisplayLabelEnum。\n",
            encoding="utf-8",
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_scan_detects_logic_branches_and_ignores_literal_display_helper(self):
        res = subtype_probe.scan_run(self.root)
        self.assertEqual(res["status"], "SCANNED")
        parents = {c["parent"]: c for c in res["candidates"]}
        self.assertIn("DispatchModeEnum", parents)
        self.assertNotIn("DisplayLabelEnum", parents)
        self.assertEqual(parents["DispatchModeEnum"]["suggestedDiffersIn"], "flow_or_state")
        self.assertEqual(parents["DispatchModeEnum"]["branchedValues"], ["IMMEDIATE", "SCHEDULED"])

    def test_verify_blocks_dishonest_same_flow_and_omitted_cited_enum(self):
        # 1. Omitted DispatchModeEnum completely from subtypes.json
        errs = subtype_probe.verify_subtypes(self.root, [])
        self.assertTrue(any("DispatchModeEnum" in e and "未写入" in e for e in errs), errs)

        # 2. Falsely claiming same_flow without usageSites or against real branches
        bad_subtypes = [
            {
                "parent": "DispatchModeEnum",
                "values": ["IMMEDIATE", "SCHEDULED", "BATCH"],
                "evidence": "src/enums/DispatchModeEnum.java:1",
                "differsIn": "same_flow",
                "sameFlowReason": "假设所有调度方式共享一条执行路径，不需要拆分场景",
            }
        ]
        errs2 = subtype_probe.verify_subtypes(self.root, bad_subtypes)
        self.assertTrue(any("usageSites" in e for e in errs2), errs2)
        self.assertTrue(any("存在控制流/状态分支" in e for e in errs2), errs2)

        # 3. Falsely claiming display_only when service logic mutates behavior
        bad_subtypes[0]["differsIn"] = "display_only"
        bad_subtypes[0]["usageSites"] = ["src/service/OrderDispatcherService.java:5"]
        errs3 = subtype_probe.verify_subtypes(self.root, bad_subtypes)
        self.assertTrue(any("存在控制流/状态分支" in e for e in errs3), errs3)

    def test_verify_allows_genuine_display_only_and_flow_or_state_split(self):
        subtypes = [
            {
                "parent": "DispatchModeEnum",
                "values": ["IMMEDIATE", "SCHEDULED", "BATCH"],
                "evidence": "src/enums/DispatchModeEnum.java:1",
                "usageSites": ["src/service/OrderDispatcherService.java:5"],
                "differsIn": "flow_or_state",
            },
            {
                "parent": "DisplayLabelEnum",
                "values": ["OK", "WARN"],
                "evidence": "src/enums/DisplayLabelEnum.java:1",
                "usageSites": ["src/service/OrderDispatcherService.java:12"],
                "differsIn": "display_only",
                "sameFlowReason": "仅在 labelOf 中映射为前端展示文案字符串，无状态机与流程分支",
            },
        ]
        errs = subtype_probe.verify_subtypes(self.root, subtypes)
        self.assertEqual(errs, [], errs)

    def test_cli_verify_returns_exit_code_2_on_violation(self):
        (self.root / "cases/exploration/subtypes.json").write_text(
            json.dumps({
                "schemaVersion": 1,
                "subtypes": [
                    {
                        "parent": "DispatchModeEnum",
                        "values": ["IMMEDIATE", "SCHEDULED", "BATCH"],
                        "evidence": "src/enums/DispatchModeEnum.java:1",
                        "differsIn": "same_flow",
                    }
                ],
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "subtype_probe.py"), str(self.root), "--verify"],
            capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["status"], "BLOCKED")
        self.assertTrue(any("DispatchModeEnum" in e for e in payload["errors"]))

    def test_scan_and_verify_catch_imported_prd_domain_enum_not_named_in_exploration(self):
        (self.baseline / "src/enums/SignDirectionEnum.java").write_text(
            "public enum SignDirectionEnum {\n"
            "  BEFORE(\"before\", \"向前加签\"),\n"
            "  AFTER(\"after\", \"向后加签\");\n"
            "}\n",
            encoding="utf-8",
        )
        (self.baseline / "src/service/OrderDispatcherService.java").write_text(
            "import enums.DispatchModeEnum;\n"
            "import enums.DisplayLabelEnum;\n"
            "import enums.SignDirectionEnum;\n"
            "public class OrderDispatcherService {\n"
            "  public void run(DispatchModeEnum mode) {\n"
            "    if (mode == DispatchModeEnum.IMMEDIATE) {\n"
            "      executeNow();\n"
            "    } else if (mode == DispatchModeEnum.SCHEDULED) {\n"
            "      enqueueTimer();\n"
            "    }\n"
            "  }\n"
            "  public void sign(SignDirectionEnum dir) {\n"
            "    if (dir == SignDirectionEnum.BEFORE) {\n"
            "      pauseParent();\n"
            "    } else if (dir == SignDirectionEnum.AFTER) {\n"
            "      completeParent();\n"
            "    }\n"
            "  }\n"
            "}\n",
            encoding="utf-8",
        )
        (self.root / "cases/acs.json").write_text(
            json.dumps([{"acId": "AC-1", "text": "加签处理人驳回后继续审批"}], ensure_ascii=False),
            encoding="utf-8",
        )
        (self.root / "cases/exploration.md").write_text(
            "# 轻量探索\n核心逻辑见 src/service/OrderDispatcherService.java:4-11\n",
            encoding="utf-8",
        )
        res = subtype_probe.scan_run(self.root)
        parents = {c["parent"]: c for c in res["candidates"]}
        self.assertIn("SignDirectionEnum", parents)
        errs = subtype_probe.verify_subtypes(self.root, [
            {
                "parent": "DispatchModeEnum", "values": ["IMMEDIATE", "SCHEDULED", "BATCH"],
                "evidence": "src/enums/DispatchModeEnum.java:1", "differsIn": "flow_or_state",
            }
        ])
        self.assertTrue(any("SignDirectionEnum" in e and "未写入" in e for e in errs), errs)


if __name__ == "__main__":
    unittest.main()
