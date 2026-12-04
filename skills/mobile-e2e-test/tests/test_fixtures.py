import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS.parents[1] / "argus/scripts"))
import fixtures  # noqa: E402
from execution import freeze  # noqa: E402
from scheduler import Queue  # noqa: E402

SPEC = {"schemaVersion": 1, "fixtures": [
    {"id": "many-items", "cases": ["C-1", "C-2"], "data": "60 items under the run prefix",
     "create": {"via": "api", "ref": "fixtures/create-items.md"}, "cleanup": {"via": "api", "ref": "fixtures/delete-items.md"},
     "locks": [{"domain": "catalog", "scope": "tenant-a"}]},
    {"id": "approval-role", "cases": ["C-3"], "data": "role and approval workflow created on web",
     "create": {"via": "ui", "platform": "web", "ref": "fixtures/create-role-web.md"},
     "cleanup": {"undeletable": True, "reason": "append-only workflow record"}}]}


class FixtureSpecTest(unittest.TestCase):
    def test_valid_spec_and_named_problems(self):
        self.assertEqual(fixtures.spec_problems(SPEC), [])
        broken = {"schemaVersion": 1, "fixtures": [
            {"id": "x", "cases": [], "create": {"via": "sql", "ref": "r"}, "cleanup": {"undeletable": True}},
            {"id": "x", "cases": ["C"], "create": {"via": "ui", "platform": "desktop", "ref": "r"},
             "cleanup": {"via": "api", "platform": "desktop", "ref": "r"}, "locks": [{"domain": "d"}]}]}
        self.assertEqual(fixtures.spec_problems(broken), [
            "fixtures[0].cases: list the caseIds that use this data",
            "fixtures[0].data: describe what data is prepared",
            "fixtures[0].create.via: ui or api",
            "fixtures[0].cleanup: undeletable data needs a reason",
            "fixtures[1].id: duplicate",
            "fixtures[1].data: describe what data is prepared",
            "fixtures[1].create.platform: web or mobile",
            "fixtures[1].cleanup.platform: web or mobile",
            "fixtures[1].locks[0]: domain and scope required"])

    def test_business_locks_follow_cases(self):
        self.assertEqual(fixtures.business_locks(SPEC, ["C-2"]), ["business:catalog:tenant-a"])
        self.assertEqual(fixtures.business_locks(SPEC, ["C-3"]), [])

    def test_shared_business_lock_is_exclusive_in_scheduler(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inventory = {"hostSlots": ["h1", "h2"], "mobile": [
                {"id": d, "ready": True, "authorized": True, "resources": ["device:" + d, "port:127.0.0.1:" + p]}
                for d, p in (("A1", "8200"), ("A2", "8201"))]}

            def queue(name, case):
                task = {"taskId": name, "kind": "execution", "taskType": "test", "platform": "mobile", "requiresLogin": False,
                        "isolationVerified": True, "resources": fixtures.business_locks(SPEC, [case])}
                plan = freeze({"schemaVersion": 1, "runId": name, "inputHash": "a" * 64, "generationConcurrency": 1,
                               "executionConcurrency": 2, "tasks": [task]},
                              {"execution": {}}, inventory, {})
                path = root / f"{name}.json"
                path.write_text(json.dumps(plan))
                return Queue(path, path.with_suffix(".state"), root / "leases.json")

            self.assertTrue(queue("first", "C-1").operate("claim", worker="w1"))
            self.assertIsNone(queue("second", "C-2").operate("claim", worker="w2"))
            locks = {case: set(fixtures.business_locks(SPEC, [case])) for case in ("C-1", "C-2", "C-3")}
            self.assertTrue(locks["C-1"] & locks["C-2"])
            self.assertFalse(locks["C-1"] & locks["C-3"])


class PrefixAndCalibrationTest(unittest.TestCase):
    def test_prefix_retries_on_collision_and_blocks_when_exhausted(self):
        seen = []
        prefix = fixtures.make_prefix(lambda p: seen.append(p) or len(seen) < 3)
        self.assertEqual(len(seen), 3)
        self.assertEqual(prefix, seen[-1])
        self.assertRegex(prefix, r"^ag-\d{4}-[0-9a-f]{4}$")
        with self.assertRaisesRegex(ValueError, "collide"):
            fixtures.make_prefix(lambda p: True, attempts=2)

    def test_calibration_picks_first_candidate_meeting_target_and_records_version_and_prefix(self):
        evaluate = {"ag-1203-1a2b-品牌A": 59, "ag-1203-1a2b-品牌B": 60}.get
        result = fixtures.calibrate(["ag-1203-1a2b-品牌A", "ag-1203-1a2b-品牌B"], evaluate, lambda v: v >= 60, "v3", "ag-1203-1a2b")
        self.assertEqual(result, {"input": "ag-1203-1a2b-品牌B", "observed": 60, "algorithmVersion": "v3",
                                  "prefix": "ag-1203-1a2b", "tried": 2})
        with self.assertRaisesRegex(ValueError, "no candidate"):
            fixtures.calibrate(["ag-1203-1a2b-品牌A"], evaluate, lambda v: v > 100, "v3", "ag-1203-1a2b")
        with self.assertRaisesRegex(ValueError, "prefix"):
            fixtures.calibrate(["品牌B"], evaluate, lambda v: v >= 60, "v3", "ag-1203-1a2b")

    def test_frozen_calibration_is_reused_until_algorithm_or_prefix_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            fixtures.freeze_calibration(run, "threshold", {"input": "ag-1203-1a2b-品牌B", "observed": 60,
                                                           "algorithmVersion": "v3", "prefix": "ag-1203-1a2b", "tried": 2})
            self.assertEqual(fixtures.frozen_calibration(run, "threshold", "v3", "ag-1203-1a2b")["input"], "ag-1203-1a2b-品牌B")
            self.assertIsNone(fixtures.frozen_calibration(run, "threshold", "v4", "ag-1203-1a2b"))
            self.assertIsNone(fixtures.frozen_calibration(run, "threshold", "v3", "ag-1203-9f9f"))
            self.assertIsNone(fixtures.frozen_calibration(run, "other", "v3", "ag-1203-1a2b"))

    def test_wait_visible_polls_until_found_then_reports_wait(self):
        now, answers = [0.0], iter([None, [], ["B-7"]])
        result = fixtures.wait_visible(lambda: next(answers), timeout=10, interval=2,
                                       clock=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s))
        self.assertEqual(result, {"found": ["B-7"], "attempts": 3, "waitedSeconds": 4.0})
        now[0] = 0.0
        with self.assertRaisesRegex(TimeoutError, "not visible after 3 attempts"):
            fixtures.wait_visible(lambda: None, timeout=5, interval=2,
                                  clock=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s))


class RegistryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run = Path(tmp.name)
        self.registry = fixtures.Registry(self.run)

    def test_rollback_runs_in_reverse_and_reads_back(self):
        self.registry.register("parent", "group", "G1")
        self.registry.register_batch("many-items", "item", ["I1", "I2"])
        self.registry.register("audit-log", "audit", "L1", undeletable="append-only log")
        alive = {"G1", "I1", "I2", "L1"}
        deleted = []

        def delete(entry):
            deleted.append(entry["businessId"])
            if entry["businessId"] != "I1":  # I1 survives delete; read-back must catch it
                alive.discard(entry["businessId"])

        report = self.registry.rollback(delete, lambda entry: entry["businessId"] in alive)
        self.assertEqual(deleted, ["I2", "I1", "G1"])
        self.assertEqual(report["deleted"], ["I2", "G1"])
        self.assertEqual(report["failed"], ["I1"])
        self.assertEqual(report["isolated"], [{"businessId": "L1", "reason": "append-only log"}])
        again = self.registry.rollback(delete, lambda entry: False)
        self.assertEqual((again["deleted"], again["failed"], deleted[-1]), (["I2", "I1", "G1"], [], "I1"))

    def test_delete_error_is_reported_and_rollback_continues(self):
        self.registry.register("f", "item", "A")
        self.registry.register("f", "item", "B")

        def delete(entry):
            if entry["businessId"] == "B":
                raise RuntimeError("409")

        report = self.registry.rollback(delete, lambda entry: entry["businessId"] == "B")
        self.assertEqual((report["deleted"], report["failed"]), (["A"], ["B"]))

    def test_cli_check_locks_and_report(self):
        (self.run / "fixtures.json").write_text(json.dumps(SPEC))
        self.registry.register("many-items", "item", "I1")

        def cli(*args):
            done = subprocess.run([sys.executable, "-B", str(SCRIPTS / "fixtures.py"), *args, str(self.run)],
                                  capture_output=True, text=True)
            return done.returncode, json.loads(done.stdout)

        self.assertEqual(cli("check"), (0, {"status": "VALID", "fixtures": 2}))
        self.assertEqual(cli("locks", "--case", "C-1")[1], {"resources": ["business:catalog:tenant-a"]})
        self.assertEqual(cli("report")[1]["pending"], ["I1"])


if __name__ == "__main__":
    unittest.main()
