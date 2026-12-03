import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import db_review
import phase_gate
from case_contract import execution_cases
from db_review import ReviewApp, review_state
from test_design import DOC, write_cases


def case(cid, title, expected, steps=("打开列表",)):
    return {"id": cid, "group": "列表", "title": title, "priority": "P1", "rules": ["R1"],
            "preconditions": ["已登录"], "steps": list(steps), "expected": [expected]}


class DbReviewPageTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run = Path(tmp.name).resolve() / "run"
        self.project = Path(tmp.name).resolve() / "project"
        self.project.mkdir()
        self.run.mkdir()
        (self.run / "manifest.json").write_text(json.dumps({"runId": "r1", "gates": {}}))
        (self.run / "argus-model.json").write_text(json.dumps({"runId": "r1", "sources": {"projectDir": str(self.project)}}))
        doc = dict(DOC, cases=[case("C1", "失效门店隐藏", "失效门店不展示"),
                               case("C2", "出库", "提示出库成功", steps=("点击出库",)),
                               case("C3", "空名称校验", "提示请输入名称")])
        write_cases(self.run, doc)
        self.cases = execution_cases(doc)
        self.write_checks({"C1": {"level": "required", "reason": "失效状态在库表"},
                           "C2": {"level": "na", "reason": "只看提示"}, "C3": {"level": "na", "reason": "输入校验"}})
        self.app = ReviewApp(self.run, self.cases)
        self.app.port = 8765
        self.auth = {"X-Argus-Token": self.app.token, "Origin": "http://127.0.0.1:8765"}

    def write_checks(self, checks):
        (self.run / "cases/db-checks.json").write_text(
            json.dumps({"schemaVersion": 1, "checks": checks}, ensure_ascii=False), encoding="utf-8")

    def post(self, path, body, headers=None):
        code, _, out, _ = self.app.handle("POST", path, headers or self.auth, json.dumps(body).encode())
        return code, json.loads(out)

    def test_page_requires_token_and_same_origin(self):
        self.assertEqual(self.app.handle("GET", "/", {})[0], 403)
        self.assertEqual(self.app.handle("GET", f"/?token={self.app.token}", {})[0], 200)
        self.assertEqual(self.post("/api/save", {}, {**self.auth, "Origin": "http://evil.test"})[0], 403)

    def test_state_lists_model_decision_and_mysql_readiness(self):
        state = review_state(self.run, self.cases)
        rows = {r["caseId"]: r for r in state["cases"]}
        self.assertEqual((rows["C1"]["level"], rows["C1"]["reason"]), ("required", "失效状态在库表"))
        self.assertEqual(state["mysql"], "NOT_CONFIGURED")
        (self.project / "mysql-private.json").write_text(json.dumps({"host": "db", "database": "d", "username": "u"}))
        self.assertEqual(review_state(self.run, self.cases)["mysql"], "INCOMPLETE")
        (self.project / "mysql-private.json").write_text(
            json.dumps({"host": "db", "database": "d", "username": "u", "password": "p"}))
        self.assertEqual(review_state(self.run, self.cases)["mysql"], "FILLED")

    def test_human_unchecks_and_supplements_then_receipt_binds_cases_and_checks(self):
        self.assertTrue(phase_gate.db_review_gaps(self.run, self.cases))
        for body in ({"removed": {"C1": " "}}, {"removed": {"C3": "x"}},
                     {"added": {"C1": "重复"}}, {"added": {"C2": ""}}, {"added": {"C9": "x"}}):
            with self.subTest(body=body):
                self.assertEqual(self.post("/api/save", body)[0], 400)
                self.assertFalse(self.app.done.is_set())
        code, receipt = self.post("/api/save", {"removed": {"C1": "门店列表由前端常量控制"},
                                                "added": {"C2": "出库后库存数量在库表"}})
        self.assertEqual(code, 200, receipt)
        self.assertEqual((receipt["required"], receipt["mysql"]), (["C2"], "NOT_CONFIGURED"))
        checks = json.loads((self.run / "cases/db-checks.json").read_text(encoding="utf-8"))["checks"]
        self.assertEqual(checks["C1"]["level"], "na")
        self.assertIn("人工补充", checks["C2"]["reason"])
        self.assertEqual(phase_gate.db_review_gaps(self.run, self.cases), [])

        self.assertTrue(phase_gate.db_review_gaps(self.run, self.cases[:2]), "已批准用例变动后回执失效")
        checks["C3"] = {"level": "required", "reason": "模型事后改动"}
        self.write_checks(checks)
        self.assertTrue(phase_gate.db_review_gaps(self.run, self.cases))

    def test_saving_confirms_data_plan_and_authorizes_cross_platform_builds(self):
        (self.run / "manifest.json").write_text(json.dumps({"runId": "r1", "gates": {}, "platforms": ["mobile"]}))
        web = {"index": 0, "via": "ui", "platform": "web", "entry": "后台门店管理新建后设为失效"}
        app = {"index": 0, "via": "ui", "platform": "mobile", "entry": "App 内提交出库单"}
        self.write_checks({"C1": {"level": "required", "reason": "失效状态在库表", "data": [web]},
                           "C2": {"level": "na", "reason": "只看提示", "data": [app]},
                           "C3": {"level": "na", "reason": "输入校验"}})
        state = review_state(self.run, self.cases)
        row = {r["caseId"]: r for r in state["cases"]}["C1"]
        self.assertEqual((row["preconditions"], row["data"]), (["已登录"], [web]))
        self.assertEqual(state["crossConfig"], {"web": "NOT_CONFIGURED"})

        code, receipt = self.post("/api/save", {"removed": {"C1": "库表状态已由造数回执证明"}})
        self.assertEqual(code, 200, receipt)
        authorized = [{"caseId": "C1", "index": 0, "platform": "web"}]
        self.assertEqual(receipt["dataAuthorized"], authorized)
        review = json.loads((self.run / "cases/db-review.json").read_text(encoding="utf-8"))
        self.assertEqual(review["dataAuthorized"], authorized)
        checks = json.loads((self.run / "cases/db-checks.json").read_text(encoding="utf-8"))["checks"]
        self.assertEqual(checks["C1"]["data"], [web], "取消查库不改造数计划")
        self.assertEqual(phase_gate.db_review_gaps(self.run, self.cases), [])

    def test_cancel_keeps_checks_unchanged(self):
        before = (self.run / "cases/db-checks.json").read_bytes()
        self.assertEqual(self.post("/api/cancel", {})[1]["status"], "CANCELLED")
        self.assertTrue(self.app.done.is_set())
        self.assertEqual((self.run / "cases/db-checks.json").read_bytes(), before)

    def test_cli_blocks_before_approval(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(db_review.main([str(self.run), "--no-open"]), 2)
        self.assertEqual(json.loads(out.getvalue())["status"], "BLOCKED")


if __name__ == "__main__":
    unittest.main()
