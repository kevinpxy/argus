import importlib.util
import json
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import Mock, patch
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
SCRIPTS = SKILL / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SKILL.parent / "argus/scripts"))
import results
from common import digest, file_hash

SPEC = textwrap.dedent('''
    import pytest

    @pytest.mark.case("C-1")
    def test_passes():
        assert True

    @pytest.mark.case("C-2")
    def test_fails():
        assert 1 == 2, "visible value differs"

    @pytest.mark.case("C-3")
    @pytest.mark.needs("network-observe", "ui")
    def test_needs_proxy():
        assert True
''')


def run(*args, cwd=None):
    return subprocess.run([sys.executable, "-B", *map(str, args)], capture_output=True, text=True, cwd=cwd)


class HarnessTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run_dir = Path(self.tmp.name) / "run"
        self.run_dir.mkdir()
        result = run(SCRIPTS / "scaffold.py", self.run_dir)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.harness = self.run_dir / "harness"
        (self.harness / "tests").mkdir(exist_ok=True)
        (self.harness / "tests/test_sample.py").write_text(SPEC)

    def test_scaffold_keeps_existing_files(self):
        (self.harness / "conftest.py").write_text("# customized\n")
        result = run(SCRIPTS / "scaffold.py", self.run_dir)
        self.assertEqual(result.returncode, 0)
        self.assertEqual((self.harness / "conftest.py").read_text(), "# customized\n")
        self.assertIn("conftest.py", json.loads(result.stdout)["kept"])
        self.assertEqual(json.loads(result.stdout)["differsFromTemplate"], ["conftest.py"])

    def test_discovery_writes_case_and_automation_ref(self):
        # Missing network-rules.json blocks discovery when a test declares network-observe.
        blocked = run(SCRIPTS / "discover.py", self.run_dir)
        self.assertEqual(blocked.returncode, 2)
        self.assertIn("network-rules.json", blocked.stdout)
        self.assertFalse((self.run_dir / "cases/discovered.txt").exists())

        (self.run_dir / "network-rules.json").write_text(json.dumps({
            "schemaVersion": 1,
            "observe": [{"name": "items", "host": "api.example.test", "path": "/v1/items"}],
            "faults": [],
        }))
        result = run(SCRIPTS / "discover.py", self.run_dir)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        discovered = json.loads((self.run_dir / "cases/discovered.txt").read_text())
        self.assertEqual(discovered[0], {"caseId": "C-1", "automationRef": "harness/tests/test_sample.py::test_passes"})
        self.assertEqual([d["caseId"] for d in discovered], ["C-1", "C-2", "C-3"])

    def test_discovery_exports_mobile_check_markers(self):
        (self.harness / "tests/test_sample.py").write_text(textwrap.dedent("""
            import pytest

            @pytest.mark.case("C1")
            @pytest.mark.mobile_checks((0, "exact_text"))
            def test_label():
                assert "a" != "b"
        """))
        result = run(SCRIPTS / "discover.py", self.run_dir)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        row, = json.loads((self.run_dir / "cases/discovered.txt").read_text())
        self.assertEqual(row["requiredChecks"], [{"index": 0, "kind": "exact_text"}])

    def test_discovery_blocks_placeholder_stubs_and_uncovered_network_faults(self):
        (self.run_dir / "network-rules.json").write_text(json.dumps({
            "schemaVersion": 1,
            "observe": [{"name": "items", "host": "api.example.test", "path": "/v1/items"}],
            "faults": [],
        }))
        (self.harness / "tests/test_stubs.py").write_text(textwrap.dedent('''
            import pytest

            @pytest.mark.case("C-STUB-1")
            @pytest.mark.needs("network-observe")
            def test_assert_false_stub():
                """Docstring does not make a stub real."""
                assert False, "Requires network-observe"

            @pytest.mark.case("C-STUB-2")
            @pytest.mark.needs("network-fault")
            def test_skip_stub():
                pytest.skip("waiting for proxy")

            @pytest.mark.case("C-FAULT-REAL")
            @pytest.mark.needs("network-fault")
            def test_real_fault_without_rule():
                value = 1 + 1
                assert value == 2
        '''))
        result = run(SCRIPTS / "discover.py", self.run_dir)
        self.assertEqual(result.returncode, 2)
        problems = " ".join(json.loads(result.stdout)["problems"])
        self.assertIn("C-STUB-1", problems)
        self.assertIn("C-STUB-2", problems)
        self.assertIn("placeholder test body", problems)
        self.assertIn("missing fault rule covering network-fault case C-FAULT-REAL", problems)
        self.assertNotIn("C-FAULT-REAL (harness/tests/test_stubs.py::test_real_fault_without_rule): placeholder", problems)

    def test_discovery_blocks_fixed_sleep_and_page_source_polling_but_allows_single_snapshot(self):
        (self.harness / "tests/app_login.py").write_text(textwrap.dedent('''
            import time
            from time import sleep as snooze

            def parse_xml(driver):
                return driver.page_source

            def slow_nav(driver):
                for _ in range(3):
                    if "anchor" in driver.page_source:
                        return
                    time.sleep(0.5)
                snooze(0.3)
        '''))
        (self.harness / "tests/test_sample.py").write_text(textwrap.dedent('''
            import time
            import pytest
            import mobile_kit
            import app_login

            @pytest.mark.case("C-1")
            def test_sleep_and_loop_source(driver):
                time.sleep(0.2)
                for _ in range(2):
                    _ = app_login.parse_xml(driver)
                mobile_kit.wait_until(lambda: "done" in driver.page_source)
                assert True

            @pytest.mark.case("C-2")
            def test_single_snapshot_ok(driver):
                snap = driver.page_source
                for token in ("a", "b"):
                    assert token in snap
        '''))
        result = run(SCRIPTS / "discover.py", self.run_dir)
        self.assertEqual(result.returncode, 2)
        problems = json.loads(result.stdout)["problems"]
        joined = "\n".join(problems)
        self.assertIn("harness/tests/app_login.py:10: avoid polling page_source", joined)
        self.assertIn("harness/tests/app_login.py:12: avoid fixed time.sleep()", joined)
        self.assertIn("harness/tests/app_login.py:13: avoid fixed time.sleep()", joined)
        self.assertIn("harness/tests/test_sample.py:9: avoid fixed time.sleep()", joined)
        self.assertIn("harness/tests/test_sample.py:11: avoid polling page_source", joined)
        self.assertIn("harness/tests/test_sample.py:12: avoid polling page_source", joined)
        self.assertNotIn("test_sample.py:17", joined)

        # Clean helper + single snapshot outside loops passes discovery.
        (self.harness / "tests/app_login.py").write_text("def parse_xml(driver):\n    return driver.page_source\n")
        (self.harness / "tests/test_sample.py").write_text(textwrap.dedent('''
            import pytest
            import app_login

            @pytest.mark.case("C-2")
            def test_single_snapshot_ok(driver):
                snap = app_login.parse_xml(driver)
                assert "ok" in snap
        '''))
        clean = run(SCRIPTS / "discover.py", self.run_dir)
        self.assertEqual(clean.returncode, 0, clean.stdout + clean.stderr)

    def test_mobile_state_fixture_tracks_reuse_and_auto_invalidates_across_cases(self):
        (self.run_dir / "capabilities.json").write_text(json.dumps({"available": []}))
        (self.harness / "tests/conftest.py").write_text(textwrap.dedent('''
            import pytest

            class Driver:
                session_id = "sess-1"
                capabilities = {"platformName": "Android"}
                page_source = "<page/>"
                def start_recording_screen(self):
                    return None
                def stop_recording_screen(self):
                    return ""
                def get_screenshot_as_file(self, path):
                    return False
                def get_log(self, kind):
                    return []

            @pytest.fixture(scope="session")
            def driver():
                return Driver()

            @pytest.fixture(scope="session")
            def target():
                return {"platform": "android"}
        '''))
        (self.harness / "tests/test_sample.py").write_text(textwrap.dedent('''
            import pytest

            PREPARES = []

            def ensure_detail(mobile_state, keep=True):
                return mobile_state.ensure(
                    ("detail", "demo"),
                    account=("default", ""),
                    verify=lambda: True,
                    prepare=lambda: PREPARES.append(1) or {"n": len(PREPARES)},
                    keep=keep,
                )

            @pytest.mark.case("C-1")
            def test_first_prepares(driver, mobile_state):
                assert ensure_detail(mobile_state)["n"] == 1

            @pytest.mark.case("C-2")
            @pytest.mark.needs("ios-device")
            def test_blocked_keeps_state(driver, mobile_state):
                assert ensure_detail(mobile_state)["n"] == 1

            @pytest.mark.case("C-3")
            def test_reuses_after_blocked(driver, mobile_state):
                assert ensure_detail(mobile_state)["n"] == 1

            @pytest.mark.case("C-4")
            def test_failure_invalidates(driver, mobile_state):
                assert ensure_detail(mobile_state)["n"] == 1
                assert False, "simulated failure"

            @pytest.mark.case("C-5")
            def test_rebuilds_after_failure(driver, mobile_state):
                assert ensure_detail(mobile_state)["n"] == 2

            @pytest.mark.case("C-6")
            def test_keep_false_reuses_then_invalidates(driver, mobile_state):
                assert ensure_detail(mobile_state, keep=False)["n"] == 2

            @pytest.mark.case("C-7")
            def test_rebuilds_after_keep_false(driver, mobile_state):
                assert ensure_detail(mobile_state)["n"] == 3

            @pytest.mark.case("C-8")
            def test_unmanaged_ui_invalidates(driver):
                assert driver.session_id == "sess-1"

            @pytest.mark.case("C-9")
            def test_rebuilds_after_unmanaged_ui(driver, mobile_state):
                assert ensure_detail(mobile_state)["n"] == 4
        '''))
        result = run("-m", "pytest", "-q", "-p", "no:cacheprovider", cwd=self.harness)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        raw = json.loads((self.run_dir / "evidence/appium-results.json").read_text())
        by_id = {row["caseId"]: row for row in raw["runs"][0]["tests"]}
        self.assertEqual(by_id["C-1"]["stateReuse"], "prepared")
        self.assertEqual(by_id["C-2"]["outcome"], "blocked")
        self.assertEqual(by_id["C-3"]["stateReuse"], "reused")
        self.assertEqual(by_id["C-4"]["outcome"], "failed")
        self.assertEqual(by_id["C-5"]["stateReuse"], "prepared")
        self.assertEqual(by_id["C-6"]["stateReuse"], "reused")
        self.assertEqual(by_id["C-7"]["stateReuse"], "prepared")
        self.assertNotIn("stateReuse", by_id["C-8"])
        self.assertEqual(by_id["C-9"]["stateReuse"], "prepared")

    def test_network_summary_fixture_reads_case_jsonl(self):
        (self.run_dir / "evidence/network").mkdir(parents=True)
        (self.run_dir / "evidence/network/C-NET.jsonl").write_text(
            json.dumps({"name": "search", "durationMs": 120, "query": {"q": "kfc"}, "requestBody": None, "status": 200}) + "\n"
        )
        (self.harness / "tests/test_sample.py").write_text(textwrap.dedent('''
            import pytest

            @pytest.mark.case("C-NET")
            def test_reads_proxy_summary(network_summary):
                data = network_summary()
                assert data["search"]["count"] == 1
                assert data["search"]["statuses"] == [200]
        '''))
        result = run("-m", "pytest", "-q", "-p", "no:cacheprovider", cwd=self.harness)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Argus 执行后必做交付", result.stdout)
        self.assertIn("results.py", result.stdout)
        self.assertIn("--phase execution", result.stdout)
        self.assertIn("--phase delivery", result.stdout)
        self.assertIn("cleanup.py", result.stdout)
        self.assertIn("--phase report", result.stdout)
        disc = run(SCRIPTS / "discover.py", self.run_dir)
        self.assertEqual(disc.returncode, 0, disc.stdout + disc.stderr)
        self.assertNotIn("Argus 执行后必做交付", disc.stdout)

    def test_login_as_keeps_each_same_role_instance_in_binding_order(self):
        from execution import account_resources
        pool = [{"username": u, "password": "TEST-SECRET", "loginPolicyVerified": True} for u in ("a1", "a2")]
        binding = {"accountRefs": [["accountPools", "admin", "", 1], ["accountPools", "admin", "", 0]],
                   "resources": [r for a in pool for r in account_resources(a)]}
        (self.run_dir / "binding.json").write_text(json.dumps(binding))
        (self.harness / "tests/conftest.py").write_text(textwrap.dedent(f'''
            import pytest

            @pytest.fixture(scope="session")
            def private():
                return {{"accountPools": {{"admin": {{"": {pool!r}}}}}}}

            @pytest.fixture(scope="session")
            def driver():
                return None
        '''))
        (self.harness / "tests/app_login.py").write_text("LOGINS = []\ndef login(driver, account):\n    LOGINS.append(account['username'])\n")
        (self.harness / "tests/test_sample.py").write_text(textwrap.dedent('''
            import pytest
            import app_login

            @pytest.mark.case("C-1")
            def test_two_admins(login_as):
                login_as("admin", actor="甲")
                login_as("admin", instance=1, actor="乙")
                assert app_login.LOGINS == ["a2", "a1"]
        '''))
        run("-m", "pytest", "-q", "-p", "no:cacheprovider", f"--binding={self.run_dir / 'binding.json'}", cwd=self.harness)
        raw_text = (self.run_dir / "evidence/appium-results.json").read_text()
        self.assertNotIn("TEST-SECRET", raw_text)
        self.assertNotIn('"a1"', raw_text)
        self.assertNotIn('"a2"', raw_text)
        raw = json.loads(raw_text)
        test_row = raw["runs"][0]["tests"][0]
        self.assertEqual(test_row["outcome"], "passed", raw)
        self.assertEqual([a["alias"] for a in test_row["actors"]], ["甲", "乙"])
        self.assertEqual(test_row["actors"][0]["identities"], account_resources(pool[1]))
        self.assertEqual(test_row["actors"][1]["identities"], account_resources(pool[0]))

    def test_precondition_ids_fixture_records_receipt_or_blocks(self):
        receipt = self.run_dir / "evidence/preconditions/C-DATA.json"
        receipt.parent.mkdir(parents=True)
        receipt.write_text(json.dumps({"schemaVersion": 1, "caseId": "C-DATA",
                                       "items": [{"index": 0, "source": "sql", "ids": ["L-CONVERTED"]}]}))
        (self.harness / "tests/test_sample.py").write_text(textwrap.dedent('''
            import pytest

            @pytest.mark.case("C-DATA")
            def test_reads_ids(precondition_ids):
                assert precondition_ids == {0: ["L-CONVERTED"]}

            @pytest.mark.case("C-NONE")
            def test_missing_receipt(precondition_ids):
                pass
        '''))
        run("-m", "pytest", "-q", "-p", "no:cacheprovider", cwd=self.harness)
        raw = json.loads((self.run_dir / "evidence/appium-results.json").read_text())
        tests = {t["caseId"]: t for t in raw["runs"][0]["tests"]}
        self.assertEqual(tests["C-DATA"]["outcome"], "passed")
        self.assertEqual(tests["C-DATA"]["preconditionHash"], file_hash(receipt))
        self.assertEqual(tests["C-NONE"]["outcome"], "blocked")
        self.assertIn("evidence/preconditions/C-NONE.json", tests["C-NONE"]["blockedReason"])

    def test_discovery_blocks_missing_or_duplicate_case_markers(self):
        (self.harness / "tests/test_extra.py").write_text(
            "import pytest\n\ndef test_unmarked():\n    pass\n\n"
            "@pytest.mark.case('C-1')\ndef test_again():\n    pass\n")
        result = run(SCRIPTS / "discover.py", self.run_dir)
        self.assertEqual(result.returncode, 2)
        self.assertIn("test_unmarked", result.stdout)
        self.assertIn("duplicate caseId C-1", result.stdout)
        self.assertFalse((self.run_dir / "cases/discovered.txt").exists())

    def test_runner_writes_raw_results_and_blocks_missing_capability(self):
        (self.run_dir / "capabilities.json").write_text(json.dumps({"available": ["ui"]}))
        run("-m", "pytest", "-q", "-p", "no:cacheprovider", cwd=self.harness)
        raw = json.loads((self.run_dir / "evidence/appium-results.json").read_text())
        tests = {t["caseId"]: t for t in raw["runs"][0]["tests"]}
        self.assertEqual(tests["C-1"]["outcome"], "passed")
        self.assertEqual(tests["C-2"]["outcome"], "failed")
        self.assertIn("visible value differs", tests["C-2"]["error"])
        self.assertEqual(tests["C-3"]["outcome"], "blocked")
        self.assertEqual(tests["C-3"]["blockedReason"], "missing capability: network-observe")
        self.assertEqual(tests["C-1"]["nodeId"], "tests/test_sample.py::test_passes")
        self.assertTrue(all(test["uiDriverUsed"] is False for test in tests.values()))

        first_hash = tests["C-1"]["scriptHash"]
        self.assertEqual({test["scriptHash"] for test in tests.values()}, {first_hash})

        with (self.harness / "tests/test_sample.py").open("a") as spec:
            spec.write("\n# locator repaired\n")
        run("-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_sample.py::test_fails", cwd=self.harness)
        raw = json.loads((self.run_dir / "evidence/appium-results.json").read_text())
        self.assertEqual(len(raw["runs"]), 2)
        self.assertNotEqual(raw["runs"][1]["tests"][0]["scriptHash"], first_hash)

    def test_targeted_retry_checks_all_published_specs_and_helpers_before_fixtures(self):
        files = ("test_sample.py", "test_other.py", "app_login.py")
        (self.harness / "tests/test_other.py").write_text(
            "import pytest\n@pytest.mark.case('C-4')\ndef test_other():\n    assert True\n")
        (self.harness / "tests/app_login.py").write_text("def login():\n    return True\n")
        (self.harness / "tests/conftest.py").write_text(textwrap.dedent('''
            import pytest
            from pathlib import Path

            @pytest.fixture(autouse=True)
            def device_access():
                Path("device-accessed").touch()
        '''))
        plan = {"runId": "R1", "tasks": [{"taskId": str(i), "specFile": name}
                                           for i, name in enumerate(files)]}
        scripts = self.run_dir / "cases/scripts"
        scripts.mkdir(parents=True)
        (scripts / "plan.json").write_text(json.dumps(plan))
        (self.run_dir / "manifest.json").write_text(json.dumps({"runId": "R1"}))
        for task in plan["tasks"]:
            directory = scripts / task["taskId"]
            directory.mkdir()
            receipt = {"state": "Published", "runId": "R1", "planHash": digest(plan), **task,
                       "specFileHash": file_hash(self.harness / "tests" / task["specFile"])}
            for name in ("published.json", "result.json"):
                (directory / name).write_text(json.dumps(receipt))
        args = ("-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_sample.py::test_passes")
        result = run(*args, cwd=self.harness)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        accessed = self.harness / "device-accessed"
        self.assertTrue(accessed.is_file())
        accessed.unlink()
        raw = self.run_dir / "evidence/appium-results.json"
        original_raw = raw.read_bytes()
        for name in files:
            with self.subTest(changed=name):
                path = self.harness / "tests" / name
                original = path.read_text()
                path.write_text(original + "\n# changed after publication\n")
                result = run(*args, cwd=self.harness)
                self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
                self.assertIn("invalid published spec/module", result.stderr)
                self.assertFalse(accessed.exists())
                self.assertEqual(raw.read_bytes(), original_raw)
                path.write_text(original)

    def test_dynamic_function_driver_use_survives_teardown_and_needs_no_assertion_marker(self):
        (self.harness / "tests/conftest.py").write_text(textwrap.dedent("""
            import pytest

            @pytest.fixture
            def driver():
                yield object()
        """))
        (self.harness / "tests/test_sample.py").write_text(textwrap.dedent("""
            import pytest

            @pytest.mark.case("C-DYNAMIC")
            def test_dynamic(request):
                assert request.getfixturevalue("driver") is not None
        """))
        result = run("-m", "pytest", "-q", "-p", "no:cacheprovider", cwd=self.harness)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        raw = json.loads((self.run_dir / "evidence/appium-results.json").read_text())
        record, = raw["runs"][0]["tests"]
        self.assertTrue(record["uiDriverUsed"])
        self.assertTrue(record["evidenceDir"].startswith("evidence/cases/C-DYNAMIC/"))
        self.assertNotIn("assertionChecks", record)

    def test_required_checks_fail_closed_even_if_checks_are_missing_or_failure_is_caught(self):
        (self.harness / "tests/conftest.py").write_text(textwrap.dedent('''
            import pytest

            class Driver:
                def start_recording_screen(self):
                    return None
                def stop_recording_screen(self):
                    return ""
                def get_screenshot_as_file(self, path):
                    return False
                page_source = "<page/>"
                def get_log(self, kind):
                    return []
                def is_keyboard_shown(self):
                    return True

            @pytest.fixture
            def driver():
                return Driver()

            @pytest.fixture
            def target():
                return {"platform": "android"}
        '''))
        (self.harness / "tests/test_sample.py").write_text(textwrap.dedent('''
            import pytest

            @pytest.mark.case("C-MISSING")
            @pytest.mark.mobile_checks((0, "exact_text"))
            def test_missing():
                assert True

            @pytest.mark.case("C-CAUGHT")
            @pytest.mark.mobile_checks((0, "exact_text"))
            def test_caught(mobile_assertions, target):
                element = type("Element", (), {"text": "请选择"})()
                try:
                    mobile_assertions.exact_text(0, element, "请选择项目")
                except AssertionError:
                    pytest.skip("later state unavailable")

            @pytest.mark.case("C-EXACT")
            @pytest.mark.mobile_checks((0, "exact_text"))
            def test_exact(mobile_assertions, target):
                element = type("Element", (), {"text": "请选择项目"})()
                mobile_assertions.exact_text(0, element, "请选择项目")

            @pytest.mark.case("C-UNKNOWN")
            @pytest.mark.mobile_checks((0, "unobscured"))
            def test_unknown_keyboard(mobile_assertions, target):
                mobile_assertions.unobscured(0, [])
        '''))
        result = run("-m", "pytest", "-q", "-p", "no:cacheprovider", cwd=self.harness)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        raw = json.loads((self.run_dir / "evidence/appium-results.json").read_text())
        records = {row["caseId"]: row for row in raw["runs"][0]["tests"]}
        self.assertEqual(records["C-MISSING"]["outcome"], "failed")
        self.assertEqual(records["C-CAUGHT"]["outcome"], "failed")
        self.assertEqual(records["C-EXACT"]["outcome"], "passed")
        self.assertEqual(records["C-UNKNOWN"]["outcome"], "blocked")
        self.assertFalse(records["C-MISSING"]["uiDriverUsed"])
        self.assertTrue(all(records[cid]["uiDriverUsed"] for cid in ("C-CAUGHT", "C-EXACT", "C-UNKNOWN")))
        self.assertIn("page-source", records["C-UNKNOWN"]["evidence"])
        self.assertFalse(records["C-CAUGHT"]["assertionChecks"][0]["passed"])
        self.assertEqual(results.convert(raw, self.run_dir)[0]["status"], "failed")
        self.assertNotIn("请选择项目", json.dumps(raw, ensure_ascii=False))

    def test_failed_ui_case_records_foreground_app_mismatch(self):
        (self.harness / "tests/conftest.py").write_text(textwrap.dedent('''
            import pytest
            from pathlib import Path

            class Driver:
                capabilities = {"platformName": "Android", "appium:appPackage": "cn.yunfunsuite.sales"}
                current_package = "com.heytap.browser"
                page_source = '<hierarchy><android.widget.FrameLayout package="com.heytap.browser"/></hierarchy>'
                def start_recording_screen(self):
                    return None
                def stop_recording_screen(self):
                    return ""
                def get_screenshot_as_file(self, path):
                    Path(path).write_bytes(b"png")
                def get_log(self, kind):
                    return []

            @pytest.fixture
            def driver():
                return Driver()

            @pytest.fixture
            def target():
                return {"platform": "android", "appId": "cn.yunfunsuite.sales"}
        '''))
        (self.harness / "tests/test_sample.py").write_text(textwrap.dedent('''
            import pytest

            @pytest.mark.case("C-HIJACK")
            def test_hijacked(driver, target):
                assert False, "Search did not settle"
        '''))
        result = run("-m", "pytest", "-q", "-p", "no:cacheprovider", cwd=self.harness)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        raw = json.loads((self.run_dir / "evidence/appium-results.json").read_text())
        record, = raw["runs"][0]["tests"]
        self.assertEqual(record["foregroundApp"], {
            "actual": "com.heytap.browser",
            "expected": "cn.yunfunsuite.sales",
            "matches": False,
        })
        converted = results.convert(raw, self.run_dir)
        self.assertEqual(converted[0]["status"], "failed")

    def test_measure_typography_fixture_writes_attempt_evidence_and_raw_results(self):
        (self.harness / "tests/conftest.py").write_text(textwrap.dedent('''
            import struct
            import zlib
            import pytest

            def _png():
                w, h = 200, 100
                def chunk(kind, data):
                    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
                raw = bytearray()
                for y in range(h):
                    raw.append(0)
                    for x in range(w):
                        c = (20, 20, 20) if (20 <= x < 120 and 22 <= y < 58) else (255, 255, 255)
                        raw.extend(c)
                ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
                return b"\\x89PNG\\r\\n\\x1a\\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw))) + chunk(b"IEND", b"")

            class Driver:
                capabilities = {"platformName": "Android", "pixelRatio": 3.0}
                page_source = "<hierarchy/>"
                def start_recording_screen(self):
                    return None
                def stop_recording_screen(self):
                    return ""
                def get_screenshot_as_png(self):
                    return _png()
                def get_window_rect(self):
                    return {"x": 0, "y": 0, "width": 200, "height": 100}
                def get_log(self, kind):
                    return []

            @pytest.fixture
            def driver():
                return Driver()

            @pytest.fixture
            def target():
                return {"platform": "android", "appId": "com.example.app"}
        '''))
        (self.harness / "tests/test_sample.py").write_text(textwrap.dedent('''
            import pytest

            @pytest.mark.case("C-TYPO")
            def test_font_size(measure_typography):
                el = type("El", (), {"rect": {"x": 10, "y": 10, "width": 140, "height": 60}, "text": "相似度"})()
                res = measure_typography([("相似度", el, 14)])
                assert res["passed"]
        '''))
        result = run("-m", "pytest", "-q", "-p", "no:cacheprovider", cwd=self.harness)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        raw = json.loads((self.run_dir / "evidence/appium-results.json").read_text())
        record, = raw["runs"][0]["tests"]
        self.assertTrue(record["uiDriverUsed"])
        self.assertEqual(record["outcome"], "passed")
        self.assertEqual(len(record["typography"]), 1)
        self.assertEqual(record["typography"][0]["field"], "相似度")
        self.assertTrue(record["typography"][0]["passed"])
        ev_file = self.run_dir / record["evidence"]["typography"]
        ev_shot = self.run_dir / record["evidence"]["typographyScreenshot"]
        self.assertTrue(ev_file.is_file())
        self.assertTrue(ev_shot.is_file())
        self.assertEqual(results.convert(raw, self.run_dir)[0]["status"], "passed")

    def recording_cases(self, *, start_error=None, stop_error=None, scope="session", fail=False, caps=None,
                        mjpeg=None):
        (self.harness / "tests/conftest.py").write_text(textwrap.dedent(f'''
            import base64
            import json
            from pathlib import Path
            import pytest

            RUN = Path(__file__).resolve().parents[2]
            CALLS = RUN / "calls.json"

            class Driver:
                capabilities = {caps or {}!r}

                def command(self, name, error):
                    calls = json.loads(CALLS.read_text()) if CALLS.exists() else []
                    calls.append(name)
                    CALLS.write_text(json.dumps(calls))
                    if error:
                        raise RuntimeError(error)

                def start_recording_screen(self):
                    self.command("start", {start_error!r})

                def stop_recording_screen(self):
                    self.command("stop", {stop_error!r})
                    return base64.b64encode(b"video").decode()

                def get_screenshot_as_file(self, path):
                    Path(path).write_bytes(b"screenshot")

                page_source = "<page/>"

                def get_log(self, kind):
                    return [{{"message": "device log"}}]

            @pytest.fixture(scope={scope!r})
            def driver():
                return Driver()

            @pytest.fixture
            def target():
                return {{"platform": "android"}}
        '''))
        if mjpeg is not None:
            with (self.harness / "tests/conftest.py").open("a") as output:
                output.write(textwrap.dedent(f'''

                    import subprocess
                    from unittest.mock import patch

                    class Encoder:
                        def __init__(self, command, **kwargs):
                            self.command = command
                            self.returncode = None
                            self.stderr = kwargs["stderr"]
                            if {mjpeg!r} == "missing":
                                raise FileNotFoundError("ffmpeg unavailable")
                            Path(command[-1]).write_bytes(b"video")
                            commands = RUN / "mjpeg-calls.json"
                            calls = json.loads(commands.read_text()) if commands.exists() else []
                            calls.append(command)
                            commands.write_text(json.dumps(calls))

                        def communicate(self, data, timeout):
                            assert data == b"q\\n" and timeout == 10
                            self.returncode = 1 if {mjpeg!r} == "failed" else 0
                            if self.returncode:
                                self.stderr.write(b"stream disconnected")

                        def poll(self):
                            return self.returncode

                    @pytest.fixture(scope="session", autouse=True)
                    def encoder():
                        with patch.object(subprocess, "Popen", Encoder):
                            yield
                '''))
        (self.harness / "tests/test_sample.py").write_text(textwrap.dedent(f'''
            import pytest

            @pytest.mark.case("C-1")
            def test_first(driver):
                assert True

            @pytest.mark.case("C-2")
            def test_second(driver, target):
                assert {not fail!r}, "business failure"
        '''))
        result = run("-m", "pytest", "-q", "-p", "no:cacheprovider", cwd=self.harness)
        raw = json.loads((self.run_dir / "evidence/appium-results.json").read_text())
        tests = raw["runs"][0]["tests"]
        calls_file = self.run_dir / "calls.json"
        calls = json.loads(calls_file.read_text()) if calls_file.exists() else []
        self.assertEqual((self.run_dir / "evidence/network/current-case").read_text(), "")
        return result, tests, calls

    def test_confirmed_recording_unavailability_is_cached_for_the_session(self):
        messages = (
            "No screen recordings have been stored on the device so far",
            "The expected screen record file '/sdcard/recording.mp4' does not exist after 5000ms",
        )
        for message in messages:
            for phase in ("start", "stop"):
                with self.subTest(message=message, phase=phase):
                    result, tests, calls = self.recording_cases(**{phase + "_error": message})
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual([test["outcome"] for test in tests], ["passed", "passed"])
                    self.assertEqual(calls, ["start"] if phase == "start" else ["start", "stop"])
                    for test in tests:
                        self.assertIn(message, test["evidence"]["videoError"])
                        self.assertNotIn("video", test["evidence"])
                    (self.run_dir / "calls.json").unlink()
                    (self.run_dir / "evidence/appium-results.json").unlink()

    def test_recording_unavailability_does_not_leak_to_a_new_driver(self):
        result, tests, calls = self.recording_cases(
            start_error="No screen recordings have been stored on the device so far", scope="function")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls, ["start", "start"])

    def test_unknown_recording_errors_still_fail_and_clear_the_case_marker(self):
        for phase in ("start", "stop"):
            with self.subTest(phase=phase):
                result, tests, calls = self.recording_cases(**{phase + "_error": "session disconnected"})
                self.assertEqual(result.returncode, 1)
                self.assertEqual([test["outcome"] for test in tests], ["error", "error"])
                self.assertTrue(all("session disconnected" in test["error"] for test in tests))
                self.assertEqual(calls, ["start", "start"] if phase == "start" else ["start", "stop"] * 2)
                (self.run_dir / "calls.json").unlink()
                (self.run_dir / "evidence/appium-results.json").unlink()

    def test_business_failure_keeps_its_evidence_when_recording_is_unavailable(self):
        result, tests, calls = self.recording_cases(
            stop_error="No screen recordings have been stored on the device so far", fail=True)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(tests[1]["outcome"], "failed")
        self.assertIn("business failure", tests[1]["error"])
        for name in ("screenshot", "page-source", "device"):
            self.assertTrue((self.run_dir / tests[1]["evidence"][name]).is_file())

    def test_available_recording_is_saved_for_each_case(self):
        result, tests, calls = self.recording_cases(caps={"platformName": "Android"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls, ["start", "stop"] * 2)
        for test in tests:
            self.assertEqual((self.run_dir / test["evidence"]["video"]).read_bytes(), b"video")

    def test_android_mjpeg_records_each_case_without_device_recording(self):
        for key in ("mjpegServerPort", "appium:mjpegServerPort"):
            with self.subTest(key=key):
                result, tests, calls = self.recording_cases(
                    caps={"platformName": "Android", key: 9201}, mjpeg="success")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(calls, [])
                commands = json.loads((self.run_dir / "mjpeg-calls.json").read_text())
                self.assertEqual(len(commands), 2)
                self.assertTrue(all("http://127.0.0.1:9201" in command for command in commands))
                self.assertTrue(all(command[command.index("-f") + 1] == "mjpeg" for command in commands))
                for test in tests:
                    self.assertEqual(test["outcome"], "passed")
                    self.assertEqual((self.run_dir / test["evidence"]["video"]).read_bytes(), b"video")
                    self.assertNotIn("videoError", test["evidence"])
                (self.run_dir / "mjpeg-calls.json").unlink()
                (self.run_dir / "evidence/appium-results.json").unlink()

    def test_ios_with_mjpeg_port_keeps_device_recording(self):
        result, tests, calls = self.recording_cases(
            caps={"platformName": "iOS", "mjpegServerPort": 9201}, mjpeg="success")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls, ["start", "stop"] * 2)
        self.assertFalse((self.run_dir / "mjpeg-calls.json").exists())

    def test_android_mjpeg_errors_keep_business_outcomes_and_failure_evidence(self):
        for error, message in (("missing", "ffmpeg unavailable"), ("failed", "stream disconnected")):
            with self.subTest(error=error):
                result, tests, calls = self.recording_cases(
                    caps={"platformName": "Android", "mjpegServerPort": 9201}, mjpeg=error, fail=True)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual([test["outcome"] for test in tests], ["passed", "failed"])
                self.assertEqual(calls, [])
                for test in tests:
                    self.assertIn(message, test["evidence"]["videoError"])
                    self.assertNotIn("video", test["evidence"])
                for name in ("screenshot", "page-source", "device"):
                    self.assertTrue((self.run_dir / tests[1]["evidence"][name]).is_file())
                self.assertEqual(list((self.run_dir / "evidence/cases").rglob("*.mp4")), [])
                (self.run_dir / "evidence/appium-results.json").unlink()


class MjpegRecordingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(SCRIPTS / "harness"))
        spec = importlib.util.spec_from_file_location("mobile_harness", SCRIPTS / "harness/conftest.py")
        cls.harness = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.harness)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)

    def test_concurrent_recordings_use_distinct_files(self):
        with patch.object(self.harness.subprocess, "Popen"):
            first = self.harness.start_mjpeg_recording(9201, self.directory)
            second = self.harness.start_mjpeg_recording(9201, self.directory)
        self.assertNotEqual(first[2], second[2])
        for process, log, video in (first, second):
            log.close()

    def test_empty_output_and_encoder_failure_remove_video(self):
        for returncode, content in ((0, b""), (1, b"broken mp4")):
            with self.subTest(returncode=returncode):
                video = self.directory / "video.mp4"
                video.write_bytes(content)
                process = Mock(returncode=returncode)
                process.poll.return_value = returncode
                with tempfile.TemporaryFile() as log:
                    with self.assertRaisesRegex(RuntimeError, "produced no video"):
                        self.harness.stop_mjpeg_recording((process, log, video))
                self.assertFalse(video.exists())

    def test_hung_encoder_is_killed_reaped_and_not_published(self):
        video = self.directory / "video.mp4"
        video.write_bytes(b"incomplete mp4")
        process = Mock()
        process.communicate.side_effect = subprocess.TimeoutExpired("ffmpeg", 10)
        process.poll.return_value = None
        with tempfile.TemporaryFile() as log:
            with self.assertRaisesRegex(RuntimeError, "did not stop within 10s"):
                self.harness.stop_mjpeg_recording((process, log, video))
        process.kill.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=5)
        self.assertFalse(video.exists())


class ResultsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run_dir = Path(self.tmp.name)

    def raw(self):
        def test(case, outcome, **extra):
            return {"caseId": case, "nodeId": f"tests/t.py::{case}", "outcome": outcome, "durationMs": 5,
                    "startedAt": "2026-11-26T00:00:00+00:00", **extra}
        return {"schemaVersion": 1, "runner": "pytest-appium", "runs": [
            {"startedAt": "t1", "finishedAt": "t2", "tests": [
                test("C-1", "passed"), test("C-2", "failed", error="boom"),
                test("C-3", "blocked", blockedReason="missing capability: x")]},
            {"startedAt": "t3", "finishedAt": "t4", "tests": [test("C-2", "passed")]}]}

    def test_convert_groups_attempts_and_marks_flaky(self):
        raw = self.raw()
        converted = {item["caseId"]: item for item in results.convert(raw, self.run_dir)}
        self.assertEqual(converted["C-1"]["status"], "passed")
        self.assertEqual(converted["C-2"]["status"], "flaky")
        self.assertEqual(converted["C-2"]["diagnosisRef"], "evidence/diagnosis/C-2-1.md")
        self.assertEqual([a["status"] for a in converted["C-2"]["attempts"]], ["failed", "passed"])
        self.assertEqual(converted["C-2"]["attempts"][0]["resultHash"], digest(raw["runs"][0]["tests"][1]))
        self.assertEqual(converted["C-3"]["status"], "blocked")
        self.assertEqual(converted["C-3"]["blockedReason"], "missing capability: x")
        self.assertNotIn("diagnosisRef", converted["C-1"])

    def test_new_layout_run_points_diagnosis_into_case_evidence(self):
        (self.run_dir / "run-config.json").write_text("{}")
        converted = {item["caseId"]: item for item in results.convert(self.raw(), self.run_dir)}
        self.assertEqual(converted["C-2"]["diagnosisRef"], "evidence/C-2/diagnosis-1.md")

    def test_failure_fixed_by_script_repair_counts_as_passed(self):
        def test(outcome, script):
            return {"caseId": "C-9", "nodeId": "tests/t.py::C-9", "outcome": outcome, "durationMs": 5,
                    "startedAt": "2026-11-26T00:00:00+00:00", "scriptHash": script}
        def status(*attempts):
            raw = {"schemaVersion": 1, "runner": "pytest-appium", "runs": [
                {"startedAt": "t", "finishedAt": "t", "tests": [test(o, h)]} for o, h in attempts]}
            return results.convert(raw, self.run_dir)[0]

        repaired = status(("failed", "a"), ("failed", "b"), ("passed", "c"))
        self.assertEqual(repaired["status"], "passed")
        self.assertEqual(repaired["diagnosisRef"], "evidence/diagnosis/C-9-1.md")
        self.assertEqual(status(("failed", "a"), ("passed", "a"))["status"], "flaky")
        self.assertEqual(status(("failed", "a"), ("failed", "c"), ("passed", "c"))["status"], "flaky")
        self.assertEqual(status(("failed", None), ("passed", "c"))["status"], "flaky")

    def test_cli_writes_results_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            (run_dir / "evidence").mkdir()
            (run_dir / "evidence/appium-results.json").write_text(json.dumps(self.raw()))
            result = run(SCRIPTS / "results.py", run_dir)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            payload = json.loads(result.stdout)
            self.assertEqual(payload["status"], "WRITTEN")
            steps_text = "\n".join(payload["nextSteps"])
            self.assertIn("--phase execution", steps_text)
            self.assertIn("bug-reporter", steps_text)
            self.assertIn("--phase delivery", steps_text)
            self.assertIn("cleanup.py", steps_text)
            self.assertIn("--phase report", steps_text)
            written = json.loads((run_dir / "results.json").read_text())
            self.assertEqual(len(written["results"]), 3)

    def test_invalid_raw_output_is_rejected(self):
        for raw in ({}, {"schemaVersion": 1, "runs": []},
                    {"schemaVersion": 1, "runs": [{"tests": [{"caseId": "C-1", "outcome": "ok"}]}]}):
            with self.assertRaises(ValueError):
                results.convert(raw, self.run_dir)


if __name__ == "__main__":
    unittest.main()
