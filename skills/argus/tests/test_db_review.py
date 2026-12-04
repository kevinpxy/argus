import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import db_review
import phase_gate
from case_contract import execution_cases
from test_design import DOC, write_cases


def case(cid, title, expected, steps=("打开列表",)):
    return {"id": cid, "group": "列表", "title": title, "priority": "P1", "rules": ["R1"],
            "preconditions": ["已登录"], "steps": list(steps), "expected": [expected]}


class DbReviewTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        (self.project / "mysql-private.json").write_text(
            json.dumps({"host": "db", "database": "app", "username": "ro", "password": "p"}))
        self.run = self.new_run("run")

    def new_run(self, name, platforms=("web",)):
        run = self.root / name
        run.mkdir()
        (run / "manifest.json").write_text(json.dumps({"runId": name, "gates": {}, "platforms": list(platforms)}))
        (run / "argus-model.json").write_text(json.dumps({"runId": name, "sources": {"projectDir": str(self.project)}}))
        doc = dict(DOC, cases=[case("C1", "失效门店隐藏", "失效门店不展示"),
                               case("C2", "退款金额回显", "退款金额与订单一致"),
                               case("C3", "空名称校验", "提示请输入名称")])
        write_cases(run, doc)
        (run / "cases/raw.json").write_text(json.dumps({"text": "确认"}), encoding="utf-8")
        self.cases = execution_cases(doc)
        return run

    def write_checks(self, checks, run=None):
        (run or self.run).joinpath("cases/db-checks.json").write_text(
            json.dumps({"schemaVersion": 1, "checks": checks}, ensure_ascii=False), encoding="utf-8")

    def cli(self, *args, run=None, approved=True):
        """approved=False 时走真实批准校验；其余用例的批准流程由 lifecycle 测试覆盖。"""
        out = io.StringIO()
        patch = mock.patch.object(db_review, "approved_cases", lambda *_: self.cases) if approved else contextlib.nullcontext()
        with patch, contextlib.redirect_stdout(out):
            code = db_review.main([str(run or self.run), *args])
        return code, json.loads(out.getvalue())

    def confirm(self, *extra, run=None):
        return self.cli("confirm", "--raw", "cases/raw.json", "--actor", "测试负责人",
                        "--recorded-at", "2026-12-03T10:00:00+08:00", "--source-ref", "chat:1", *extra, run=run)

    def gaps(self, run=None):
        return phase_gate.db_review_gaps(run or self.run, self.cases)

    def test_without_exceptions_rules_pass_and_later_edits_invalidate(self):
        self.write_checks({"C1": {"level": "required", "reason": "失效状态在库表"},
                           "C2": {"level": "na", "reason": "回显由接口证明"}, "C3": {"level": "na", "reason": "输入校验"}})
        self.cases = [c for c in self.cases if c["caseId"] != "C2"]
        checks = json.loads((self.run / "cases/db-checks.json").read_text(encoding="utf-8"))["checks"]
        del checks["C2"]
        self.write_checks(checks)
        self.assertTrue(self.gaps(), "未核对前门禁阻断")
        self.assertEqual(db_review.check(self.run, self.cases)[0], 0)
        self.assertEqual(self.gaps(), [])
        checks["C1"]["level"] = "na"
        self.write_checks(checks)
        self.assertTrue(self.gaps(), "核对后改清单须重新核对")

    def test_amount_or_permission_case_needs_human_once(self):
        self.write_checks({"C1": {"level": "required", "reason": "失效状态在库表"},
                           "C2": {"level": "na", "reason": "回显由接口证明"}, "C3": {"level": "na", "reason": "输入校验"}})
        code, out = self.cli()
        self.assertEqual((code, out["status"]), (3, "NEEDS_CONFIRMATION"))
        self.assertEqual([s["caseId"] for s in out["exceptions"]["sensitive"]], ["C2"])
        self.assertIn("C2 退款金额回显：不查库", out["question"])
        self.assertNotIn("C1", out["question"], "规则能定的用例不交人看")
        self.assertTrue(self.gaps())

        code, out = self.confirm()
        self.assertEqual((code, out["status"]), (0, "READY"), out)
        self.assertEqual(self.gaps(), [])
        review = json.loads((self.run / "cases/db-review.json").read_text(encoding="utf-8"))
        self.assertEqual(review["confirmation"]["actor"], "测试负责人")

        checks = json.loads((self.run / "cases/db-checks.json").read_text(encoding="utf-8"))["checks"]
        checks["C3"]["reason"] = "纯前端校验"
        self.write_checks(checks)
        self.assertEqual(self.cli()[0], 0, "例外未变时沿用确认，不重复询问")
        checks["C2"]["level"] = "required"
        self.write_checks(checks)
        self.assertEqual(self.cli()[0], 3, "例外的判定变了须重新确认")

    def test_unbuildable_precondition_is_asked(self):
        none = {"index": 0, "via": "none", "entry": "历史归档门店无创建入口"}
        self.write_checks({"C1": {"level": "required", "reason": "失效状态在库表", "data": [none]},
                           "C2": {"level": "required", "reason": "金额在库表"}, "C3": {"level": "na", "reason": "输入校验"}})
        code, out = self.cli()
        self.assertEqual(code, 3)
        self.assertIn("C1 前置 1「已登录」：历史归档门店无创建入口", out["question"])

    def test_cross_platform_data_needs_project_authorization_bound_to_target(self):
        web = {"index": 0, "via": "ui", "platform": "web", "role": "admin", "entry": "后台新建门店后设为失效"}
        checks = {"C1": {"level": "required", "reason": "失效状态在库表", "data": [web]},
                  "C2": {"level": "required", "reason": "金额在库表"}, "C3": {"level": "na", "reason": "输入校验"}}
        app = self.new_run("app", platforms=("mobile",))
        self.write_checks(checks, run=app)
        code, out = self.cli(run=app)
        self.assertEqual((code, out["unauthorizedPlatforms"]), (3, ["web"]))
        self.assertIn("跨端造数", out["question"])
        self.assertEqual(out["missingConfig"], {"web": ["web-private.json"]})
        self.assertEqual(out["configPlatform"], "both")
        self.assertIn("Web 端跨端造数需要的配置未填完", out["question"])
        self.assertNotIn("是否允许", out["question"], "配置未填完时先补配置，不先征求授权")
        self.assertEqual(self.confirm("--authorize-cross", run=app)[1]["status"], "BLOCKED", "目标地址未填不能授权")

        (self.project / "web-private.json").write_text(json.dumps(
            {"baseUrl": "https://test.example", "accounts": {"admin": {"username": "a", "password": ""}}}))
        out = self.cli(run=app)[1]
        self.assertEqual(out["missingConfig"], {"web": ["accounts.admin.password"]})
        (self.project / "web-private.json").write_text(json.dumps(
            {"baseUrl": "https://test.example", "accounts": {"admin": {"username": "a", "password": "p"}}}))
        out = self.cli(run=app)[1]
        self.assertEqual(out["missingConfig"], {})
        self.assertIn("是否允许本项目在 Web 端", out["question"])
        code, out = self.confirm("--authorize-cross", run=app)
        self.assertEqual((code, out["dataAuthorized"]), (0, [{"caseId": "C1", "index": 0, "platform": "web", "role": "admin", "tenant": ""}]), out)
        self.assertEqual(self.gaps(app), [])

        again = self.new_run("app2", platforms=("mobile",))
        self.write_checks(checks, run=again)
        self.assertEqual(self.confirm(run=again)[0], 0, "同项目后续 run 沿用授权")
        (self.project / "web-private.json").write_text(json.dumps({"baseUrl": "https://other.example"}))
        self.assertTrue(any("跨端造数" in g for g in self.gaps(again)), "目标地址变化后授权失效")

    def test_cross_platform_data_names_its_role_and_partner_must_have_that_account(self):
        item = {"index": 0, "via": "ui", "platform": "web", "entry": "后台新建门店后设为失效"}
        checks = {"C1": {"level": "na", "reason": "回执已证明", "data": [item]},
                  "C2": {"level": "na", "reason": "界面可见"}, "C3": {"level": "na", "reason": "输入校验"}}
        app = self.new_run("app", platforms=("mobile",))
        self.write_checks(checks, run=app)
        self.assertEqual(self.cli(run=app)[0], 2, "ui/api 造数须写造数所用角色")

        item.update(role="auditor", tenant="t1")
        self.write_checks(checks, run=app)
        (self.project / "web-private.json").write_text(json.dumps(
            {"baseUrl": "https://test.example", "accounts": {"admin": {"username": "a", "password": "p"}}}))
        out = self.cli(run=app)[1]
        self.assertEqual(out["missingConfig"], {"web": ["accountPools.auditor.t1"]})
        self.assertIn("accountPools.auditor.t1", out["question"])

        (self.project / "web-private.json").write_text(json.dumps(
            {"baseUrl": "https://test.example", "accounts": {"admin": {"username": "a", "password": "p"}},
             "accountPools": {"auditor": {"t1": [{"username": "u", "password": "p"}]}}}))
        self.assertEqual(self.cli(run=app)[1]["missingConfig"], {})

    def test_required_cases_ask_for_mysql_until_configured_or_skipped(self):
        self.write_checks({"C1": {"level": "required", "reason": "失效状态在库表"},
                           "C2": {"level": "na", "reason": "回显由接口证明"}, "C3": {"level": "na", "reason": "输入校验"}})
        self.cases = [c for c in self.cases if c["caseId"] != "C2"]
        checks = json.loads((self.run / "cases/db-checks.json").read_text(encoding="utf-8"))["checks"]
        del checks["C2"]
        self.write_checks(checks)
        (self.project / "mysql-private.json").write_text(json.dumps({"host": "db", "database": "app", "username": "ro"}))
        code, out = db_review.check(self.run, self.cases)
        self.assertEqual((code, out["mysql"]), (3, {"missing": ["password"], "cases": ["C1"]}))
        self.assertIn("MySQL 配置未填完（缺 password）", out["question"])

        self.assertEqual(self.confirm()[1]["status"], "READY", "人员回复跳过后放行，查库用例执行时记 blocked")
        (self.project / "mysql-private.json").write_text(
            json.dumps({"host": "db", "database": "app", "username": "ro", "password": "p"}))
        code, out = db_review.check(self.run, self.cases)
        self.assertEqual((code, out["mysql"]), (0, {}))

    def test_no_required_case_needs_no_mysql(self):
        self.write_checks({"C1": {"level": "na", "reason": "纯界面"}, "C2": {"level": "na", "reason": "回显由接口证明"},
                           "C3": {"level": "na", "reason": "输入校验"}})
        self.cases = [c for c in self.cases if c["caseId"] != "C2"]
        checks = json.loads((self.run / "cases/db-checks.json").read_text(encoding="utf-8"))["checks"]
        del checks["C2"]
        self.write_checks(checks)
        self.assertEqual(db_review.check(self.run, self.cases)[0], 0)

    def test_cli_blocks_before_approval(self):
        code, out = self.cli(approved=False)
        self.assertEqual((code, out["status"]), (2, "BLOCKED"))

    def test_multi_actor_detection_requires_actors_or_human_confirmed_single_actor_reason(self):
        run = self.root / "multi"
        run.mkdir()
        (run / "manifest.json").write_text(json.dumps({"runId": "multi", "gates": {}, "platforms": ["web"]}))
        (run / "argus-model.json").write_text(json.dumps({"runId": "multi", "sources": {"projectDir": str(self.project)}}))
        tc12 = {
            "id": "TC-012", "group": "多人节点", "title": "正向-多人节点任意一人审批即推进", "priority": "P0",
            "rules": ["R1"],
            "preconditions": ["C 节点审批人为甲、乙，审批方式为会签", "甲驳回并选择从当前节点继续审批"],
            "steps": ["发起人再次提交", "乙在待办中审批通过"],
            "expected": ["乙审批通过后流程进入 C 的下一节点，不再等待甲审批"],
        }
        tc_pair = {
            "id": "TC-013", "group": "并发", "title": "正向-双人编辑提示冲突", "priority": "P1",
            "rules": ["R1"],
            "preconditions": ["采购员1与采购员2进入同一订单"],
            "steps": ["采购员1保存", "采购员2保存"],
            "expected": ["采购员2收到版本冲突提示"],
        }
        doc = dict(DOC, cases=[tc12, tc_pair])
        write_cases(run, doc)
        (run / "cases/raw.json").write_text(json.dumps({"text": "确认"}), encoding="utf-8")
        self.cases = execution_cases(doc)

        # 未声明 actors 且未写 singleActorReason 时阻断，防止静默退化成单账号
        self.write_checks({
            "TC-012": {"level": "na", "reason": "界面可见"},
            "TC-013": {"level": "na", "reason": "界面可见"},
        }, run=run)
        code, out = self.cli(run=run)
        self.assertEqual((code, out["status"]), (2, "BLOCKED"), out)
        self.assertTrue(any("TC-012" in g and "actors" in g for g in out["gaps"]), out)
        self.assertTrue(any("TC-013" in g and "采购员1、采购员2" in g for g in out["gaps"]), out)

        # 改写 singleActorReason 时必须交人确认，不能私自绕过
        self.write_checks({
            "TC-012": {"level": "na", "reason": "界面可见", "singleActorReason": "仅后台配置"},
            "TC-013": {"level": "na", "reason": "界面可见", "singleActorReason": "测试跳过"},
        }, run=run)
        code, out = self.cli(run=run)
        self.assertEqual((code, out["status"]), (3, "NEEDS_CONFIRMATION"), out)
        self.assertEqual([s["caseId"] for s in out["exceptions"]["singleActor"]], ["TC-012", "TC-013"])
        self.assertIn("单账号执行", out["question"])
        self.assertEqual(self.confirm(run=run)[0], 0)
        self.assertEqual(self.gaps(run), [])

    def test_same_role_multi_instance_requires_distinct_account_pool_and_data_actor(self):
        run = self.root / "pool"
        run.mkdir()
        (run / "manifest.json").write_text(json.dumps({"runId": "pool", "gates": {}, "platforms": ["web"]}))
        (run / "argus-model.json").write_text(json.dumps({"runId": "pool", "sources": {"projectDir": str(self.project)}}))
        tc12 = {
            "id": "TC-012", "group": "多人节点", "title": "正向-多人节点任意一人审批即推进", "priority": "P0",
            "rules": ["R1"],
            "preconditions": ["C 节点审批人为甲、乙，审批方式为会签", "甲驳回并选择从当前节点继续审批"],
            "steps": ["发起人再次提交", "乙在待办中审批通过"],
            "expected": ["乙审批通过后流程进入 C 的下一节点，不再等待甲审批"],
        }
        doc = dict(DOC, cases=[tc12])
        write_cases(run, doc)
        self.cases = execution_cases(doc)
        actors = [
            {"alias": "发起人", "role": "applicant"},
            {"alias": "甲", "role": "approver"},
            {"alias": "乙", "role": "approver"},
        ]

        # 同角色多实例（approver）造数未写 actor 别名时阻断
        self.write_checks({"TC-012": {
            "level": "na", "reason": "界面可见", "actors": actors,
            "data": [{"index": 1, "via": "ui", "platform": "web", "role": "approver", "entry": "驳回"}],
        }}, run=run)
        self.assertEqual(self.cli(run=run)[0], 2, "同角色多实例造数须写明 actor 别名")

        # 写明 actor 但与声明角色不符时阻断
        self.write_checks({"TC-012": {
            "level": "na", "reason": "界面可见", "actors": actors,
            "data": [{"index": 1, "via": "ui", "platform": "web", "role": "applicant", "actor": "甲", "entry": "驳回"}],
        }}, run=run)
        self.assertEqual(self.cli(run=run)[0], 2)

        # 合法声明 actors 与 data.actor，检查私有账号池是否具备 2 个互异 approver 账号
        self.write_checks({"TC-012": {
            "level": "na", "reason": "界面可见", "actors": actors,
            "data": [{"index": 1, "via": "ui", "platform": "web", "role": "approver", "actor": "甲", "entry": "甲驳回"}],
        }}, run=run)
        (self.project / "web-private.json").write_text(json.dumps({
            "baseUrl": "https://test.example",
            "accounts": {"applicant": {"username": "req1", "password": "p"}},
            "accountPools": {"approver": {"": [
                {"username": "app1", "password": "p", "principalId": "same-person"},
                {"username": "app1-alias", "password": "p", "principalId": "same-person"},
            ]}},
        }))
        code, out = self.cli(run=run)
        self.assertEqual((code, out["status"]), (3, "NEEDS_CONFIRMATION"), out)
        self.assertIn("accountPools.approver（需 2 个不同账号，当前 1 个）", out["missingConfig"]["web"])

        (self.project / "web-private.json").write_text(json.dumps({
            "baseUrl": "https://test.example",
            "accounts": {"applicant": {"username": "req1", "password": "p"}},
            "accountPools": {"approver": {"": [
                {"username": "app1", "password": "p", "principalId": "p1"},
                {"username": "app2", "password": "p", "principalId": "p2"},
            ]}},
        }))
        code, out = self.cli(run=run)
        self.assertEqual((code, out["status"]), (0, "READY"), out)
        self.assertEqual(self.gaps(run), [])


if __name__ == "__main__":
    unittest.main()
