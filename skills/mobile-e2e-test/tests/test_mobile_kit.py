import sys
import tempfile
import unittest
from threading import Event
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/harness"))
import mobile_kit


class FakeDriver:
    def __init__(self, found):
        self.found = found
        self.calls = []

    def find_elements(self, by, value):
        self.calls.append((by, value))
        return self.found.get((by, value), [])


class ServerKeepaliveTest(unittest.TestCase):
    def test_stopping_during_pulse_releases_delegate(self):
        stop = Event()
        with patch.object(mobile_kit.subprocess, "run", side_effect=lambda *a, **kw: stop.set()) as run:
            mobile_kit._keep_server_awake(["delegate"], stop)
        self.assertEqual([call.args[0] for call in run.call_args_list],
                         [["delegate", "start"], ["delegate", "stop"]])

    def test_suppress_heads_up_disables_and_restores_previous_value(self):
        from contextlib import ExitStack
        shell = ["adb", "-s", "dev1", "shell"]
        for previous, expected_restore in (
            ("1", [*shell, "settings", "put", "global", "heads_up_notifications_enabled", "1"]),
            ("null", [*shell, "settings", "delete", "global", "heads_up_notifications_enabled"]),
        ):
            with self.subTest(previous=previous):
                calls = []
                with (patch.object(mobile_kit.subprocess, "check_output", return_value=previous + "\n"),
                      patch.object(mobile_kit.subprocess, "run", side_effect=lambda cmd, **kw: calls.append(cmd))):
                    with ExitStack() as cleanup:
                        mobile_kit._suppress_heads_up(shell, cleanup)
                        self.assertEqual(calls, [[*shell, "settings", "put", "global", "heads_up_notifications_enabled", "0"]])
                self.assertEqual(calls[1], expected_restore)

    def test_suppress_heads_up_skips_when_already_disabled_or_adb_fails(self):
        from contextlib import ExitStack
        shell = ["adb", "-s", "dev1", "shell"]
        with (patch.object(mobile_kit.subprocess, "check_output", return_value="0\n"),
              patch.object(mobile_kit.subprocess, "run") as run):
            with ExitStack() as cleanup:
                mobile_kit._suppress_heads_up(shell, cleanup)
        run.assert_not_called()

        with (patch.object(mobile_kit.subprocess, "check_output", side_effect=OSError("adb missing")),
              patch.object(mobile_kit.subprocess, "run") as run):
            with ExitStack() as cleanup:
                mobile_kit._suppress_heads_up(shell, cleanup)
        run.assert_not_called()


class LocateTest(unittest.TestCase):
    def test_prefers_accessibility_then_id_then_xpath(self):
        driver = FakeDriver({("id", "submit"): ["el"], ("xpath", "//b"): ["x"]})
        spec = {"xpath": "//b", "id": "submit", "accessibility": "Submit"}
        self.assertEqual(mobile_kit.locate(driver, spec, timeout=0), "el")
        self.assertEqual(driver.calls[:2], [("accessibility id", "Submit"), ("id", "submit")])

    def test_ambiguous_or_missing_locator_fails_with_strategies(self):
        with self.assertRaisesRegex(LookupError, "ambiguous.*id"):
            mobile_kit.locate(FakeDriver({("id", "row"): ["a", "b"]}), {"id": "row"}, timeout=0)
        with self.assertRaisesRegex(LookupError, "not found.*accessibility"):
            mobile_kit.locate(FakeDriver({}), {"accessibility": "x"}, timeout=0)
        with self.assertRaisesRegex(ValueError, "unknown locator"):
            mobile_kit.locate(FakeDriver({}), {"css": "x"}, timeout=0)
        with self.assertRaisesRegex(ValueError, "empty"):
            mobile_kit.locate(FakeDriver({}), {}, timeout=0)

    def test_wait_any_returns_first_unique_anchor_and_rejects_ambiguous_or_missing(self):
        driver = FakeDriver({("id", "result-anchor"): ["res-el"]})
        name, el = mobile_kit.wait_any(
            driver,
            {"detail": {"id": "detail-anchor"}, "result": {"id": "result-anchor"}},
            timeout=0,
        )
        self.assertEqual((name, el), ("result", "res-el"))
        with self.assertRaisesRegex(LookupError, "ambiguous.*result.id"):
            mobile_kit.wait_any(FakeDriver({("id", "dup"): ["a", "b"]}), {"result": {"id": "dup"}}, timeout=0)
        with self.assertRaisesRegex(LookupError, "none of the anchors found: a, b"):
            mobile_kit.wait_any(FakeDriver({}), {"a": {"id": "x"}, "b": {"accessibility": "y"}}, timeout=0)
        with self.assertRaisesRegex(ValueError, "non-empty"):
            mobile_kit.wait_any(FakeDriver({}), {}, timeout=0)

    def test_wait_gone_polls_until_element_disappears_or_times_out(self):
        remaining = [["sheet"], ["sheet"], []]
        driver = type("D", (), {"find_elements": lambda self, by, val: remaining.pop(0) if remaining else []})()
        self.assertTrue(mobile_kit.wait_gone(driver, {"id": "sheet"}, timeout=1.0, interval=0.0))
        with self.assertRaisesRegex(TimeoutError, "still present: id"):
            mobile_kit.wait_gone(FakeDriver({("id", "sheet"): ["s"]}), {"id": "sheet"}, timeout=0)

    def test_wait_until_returns_truthy_value_or_raises_timeout(self):
        values = ["", None, "个体-法人"]
        self.assertEqual(mobile_kit.wait_until(lambda: values.pop(0), timeout=1.0, interval=0.0), "个体-法人")
        with self.assertRaisesRegex(TimeoutError, "clipboard unchanged"):
            mobile_kit.wait_until(lambda: False, timeout=0, message="clipboard unchanged")

    def test_hide_keyboard_if_shown_skips_command_when_hidden(self):
        hidden_calls = []
        hidden_driver = type("D", (), {
            "is_keyboard_shown": lambda self: False,
            "hide_keyboard": lambda self: hidden_calls.append("hide"),
        })()
        self.assertFalse(mobile_kit.hide_keyboard_if_shown(hidden_driver))
        self.assertEqual(hidden_calls, [])

        shown_driver = type("D", (), {
            "is_keyboard_shown": lambda self: True,
            "hide_keyboard": lambda self: hidden_calls.append("hide"),
        })()
        self.assertTrue(mobile_kit.hide_keyboard_if_shown(shown_driver))
        self.assertEqual(hidden_calls, ["hide"])


class MobileStateTest(unittest.TestCase):
    def test_reuses_readonly_state_across_passed_cases_and_invalidates_on_drift_failure_or_change(self):
        state = mobile_kit.MobileState()
        prepared = []
        account = {"username": "tester", "password": "secret-value", "tenant": "t1"}

        def prepare():
            prepared.append(len(prepared) + 1)
            return {"snapshot": len(prepared)}

        # Case 1: cold start prepares and caches without retaining raw password.
        state.begin_case("sess-1")
        out1 = state.ensure(("detail", "测试"), prepare=prepare, verify=lambda: True, account=account)
        self.assertEqual((out1, state.case_reuse, len(prepared)), ({"snapshot": 1}, "prepared", 1))
        self.assertNotIn("secret-value", str(state.account))
        state.end_case("passed")

        # Case 2: consecutive read-only case reuses when live anchor verifies.
        state.begin_case("sess-1")
        out2 = state.ensure(("detail", "测试"), prepare=prepare, verify=lambda: True, account=account)
        self.assertEqual((out2, state.case_reuse, len(prepared)), ({"snapshot": 1}, "reused", 1))
        state.end_case("passed")

        # Case 3: pure non-UI case does not disturb or inherit UI state.
        state.begin_case(ui_used=False)
        self.assertIsNone(state.case_reuse)
        state.end_case("passed", ui_used=False)

        # Case 4: live anchor mismatch (LookupError) forces rebuild.
        state.begin_case("sess-1")
        def missing_anchor():
            raise LookupError("not on detail")
        out4 = state.ensure(("detail", "测试"), prepare=prepare, verify=missing_anchor, account=account)
        self.assertEqual((out4, state.case_reuse, len(prepared)), ({"snapshot": 2}, "prepared", 2))
        state.end_case("passed")

        # Case 5: mutating case with keep=False reuses precondition then invalidates for next case.
        state.begin_case("sess-1")
        out5 = state.ensure(("detail", "测试"), prepare=prepare, verify=lambda: True, account=account, keep=False)
        self.assertEqual((out5, state.case_reuse, len(prepared)), ({"snapshot": 2}, "reused", 2))
        state.end_case("passed")

        state.begin_case("sess-1")
        out6 = state.ensure(("detail", "测试"), prepare=prepare, verify=lambda: True, account=account)
        self.assertEqual((out6, state.case_reuse, len(prepared)), ({"snapshot": 3}, "prepared", 3))
        state.end_case("failed")

        # Case 7: after failure, next case must rebuild.
        state.begin_case("sess-1")
        out7 = state.ensure(("detail", "测试"), prepare=prepare, verify=lambda: True, account=account)
        self.assertEqual((out7, state.case_reuse, len(prepared)), ({"snapshot": 4}, "prepared", 4))
        state.end_case("passed")

        # Case 8: session change or account change invalidates.
        state.begin_case("sess-2")
        out8 = state.ensure(("detail", "测试"), prepare=prepare, verify=lambda: True, account=account)
        self.assertEqual((out8, state.case_reuse, len(prepared)), ({"snapshot": 5}, "prepared", 5))
        state.end_case("passed")

        state.begin_case("sess-2")
        other = {"username": "other", "password": "pw", "tenant": "t1"}
        out9 = state.ensure(("detail", "测试"), prepare=prepare, verify=lambda: True, account=other)
        self.assertEqual((out9, state.case_reuse, len(prepared)), ({"snapshot": 6}, "prepared", 6))
        state.end_case("passed")

        # Case 10: UI test that did not declare/touch mobile_state invalidates automatically.
        state.begin_case("sess-2")
        state.end_case("passed", ui_used=True)
        state.begin_case("sess-2")
        out11 = state.ensure(("detail", "测试"), prepare=prepare, verify=lambda: True, account=other)
        self.assertEqual((out11, state.case_reuse, len(prepared)), ({"snapshot": 7}, "prepared", 7))


class MobileAssertionsTest(unittest.TestCase):
    def element(self, text="", x=10, y=10, width=50, height=20, displayed=True):
        return type("Element", (), {"text": text, "rect": {"x": x, "y": y, "width": width, "height": height},
                                    "is_displayed": lambda self: displayed})()

    def assertions(self, keyboard=False):
        driver = type("Driver", (), {"is_keyboard_shown": lambda self: keyboard,
                                    "get_window_rect": lambda self: {"x": 0, "y": 0, "width": 400, "height": 800}})()
        return mobile_kit.MobileAssertions(driver)

    def test_exact_text_checks_literals_without_normalization_or_raw_customer_text(self):
        checks = self.assertions()
        checks.exact_text(0, self.element("确认"), "确认")
        for actual in ("确认 ", "确定", "确\n认"):
            with self.subTest(actual=actual), self.assertRaises(AssertionError):
                checks.exact_text(0, self.element(actual), "确认")
        for actual in ("--", "—"):
            with self.subTest(actual=actual), self.assertRaises(AssertionError):
                checks.exact_text(0, self.element(actual), "-")
        self.assertNotIn("确认", str(checks.checks))
        self.assertTrue(checks.checks[0]["passed"])
        self.assertTrue(all(not check["passed"] for check in checks.checks[1:]))

    def test_unobscured_fails_clipping_keyboard_overlay_and_hidden_targets(self):
        checks = self.assertions(keyboard=True)
        keyboard = {"x": 0, "y": 500, "width": 400, "height": 300}
        checks.unobscured(0, [self.element(y=480)], keyboard=keyboard)
        for targets, overlays in (([self.element(y=490)], ()), ([self.element(y=790)], ()),
                                  ([self.element(displayed=False)], ()),
                                  ([self.element()], ({"x": 20, "y": 10, "width": 10, "height": 10},))):
            with self.subTest(targets=targets), self.assertRaises(AssertionError):
                checks.unobscured(0, targets, keyboard=keyboard, occluders=overlays)
        with self.assertRaisesRegex(LookupError, "keyboard bounds unavailable"):
            checks.unobscured(0, [self.element()])

    def test_alignment_requires_each_row_and_explicit_finite_tolerance(self):
        checks = self.assertions()
        checks.aligned(0, [self.element(), self.element(y=12)], tolerance=2)
        with self.assertRaises(AssertionError):
            checks.aligned(0, [self.element(), self.element(y=13)], tolerance=2)
        for value in (-1, float("nan"), float("inf")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                checks.aligned(0, [self.element(), self.element()], tolerance=value)
        with self.assertRaises(ValueError):
            checks.aligned(0, [self.element()])

    def test_evidence_verdict_is_recomputed_and_all_repeated_checks_must_pass(self):
        checks = self.assertions()
        check = checks.exact_text(0, self.element("one"), "one")
        record = {"outcome": "passed", "requiredChecks": [{"index": 0, "kind": "exact_text"}],
                  "assertionChecks": [check]}
        self.assertEqual(mobile_kit.mobile_check_gaps(record), [])
        self.assertTrue(mobile_kit.mobile_check_gaps({**record, "assertionChecks": []}))
        self.assertEqual(mobile_kit.mobile_check_gaps({**record, "assertionChecks": [check, check]}), [])
        forged = {**check, "actualHash": "0" * 64, "passed": True}
        self.assertTrue(mobile_kit.mobile_check_gaps({**record, "assertionChecks": [forged]}))
        self.assertEqual(mobile_kit.mobile_check_gaps({"outcome": "passed"}), [])
        malformed = {"index": 0, "kind": "aligned", "rects": ["invalid"], "passed": True}
        self.assertTrue(mobile_kit.mobile_check_gaps({"outcome": "passed",
            "requiredChecks": [{"index": 0, "kind": "aligned"}], "assertionChecks": [malformed]}))


class EdgeInputTest(unittest.TestCase):
    def test_edge_inputs_cover_whitespace_newline_length_and_special(self):
        values = mobile_kit.edge_inputs("abc", max_length=5)
        self.assertEqual(values["empty"], "")
        self.assertEqual(values["padded"], "  abc  ")
        self.assertEqual(values["padded"].strip(), "abc")
        self.assertIn("\n", values["newline"])
        self.assertEqual(len(values["at_max"]), 5)
        self.assertEqual(len(values["over_max"]), 6)
        self.assertTrue(set(values["special"]) - set("abcdefghijklmnopqrstuvwxyz0123456789"))


class CapsTest(unittest.TestCase):
    def test_android_caps_carry_device_ports_and_permission_mode(self):
        target = {"platform": "android", "deviceId": "s1", "appId": "com.example", "appPath": "/a.apk",
                  "systemPort": 8200, "chromedriverPort": 9515}
        caps = mobile_kit.build_caps(target, auto_permissions=True)
        self.assertEqual(caps["platformName"], "Android")
        self.assertEqual(caps["appium:automationName"], "UiAutomator2")
        self.assertEqual((caps["appium:udid"], caps["appium:appPackage"]), ("s1", "com.example"))
        self.assertEqual((caps["appium:systemPort"], caps["appium:chromedriverPort"]), (8200, 9515))
        self.assertTrue(caps["appium:autoGrantPermissions"])
        self.assertTrue(caps["appium:noReset"])
        self.assertNotIn("appium:app", caps)

    def test_android_caps_bound_each_command_and_skip_idle_waits(self):
        target = {"platform": "android", "deviceId": "s1", "appId": "com.example", "appPath": "/a.apk"}
        caps = mobile_kit.build_caps(target)
        self.assertEqual(caps["appium:uiautomator2ServerReadTimeout"], 20000)
        self.assertEqual(caps["appium:settings"], {"waitForIdleTimeout": 0, "disableIdLocatorAutocompletion": True})
        tight = mobile_kit.build_caps(target, command_timeout_ms=8000)
        self.assertEqual(tight["appium:uiautomator2ServerReadTimeout"], 8000)

    def test_ios_caps_include_wda_signing_only_on_physical_device(self):
        target = {"platform": "ios", "deviceId": "u1", "appId": "com.example", "appPath": "/a.ipa",
                  "wdaLocalPort": 8100, "derivedDataPath": "/wda", "xcodeOrgId": "T",
                  "xcodeSigningId": "Apple Development", "updatedWDABundleId": "com.example.wda"}
        caps = mobile_kit.build_caps(target, auto_permissions=False)
        self.assertEqual(caps["appium:automationName"], "XCUITest")
        self.assertEqual(caps["appium:bundleId"], "com.example")
        self.assertEqual(caps["appium:xcodeOrgId"], "T")
        self.assertFalse(caps["appium:autoAcceptAlerts"])
        self.assertEqual(caps["appium:wdaConnectionTimeout"], 20000)
        self.assertNotIn("appium:settings", caps)
        simulator = mobile_kit.build_caps({**target, "virtualDevice": True}, auto_permissions=True)
        self.assertNotIn("appium:xcodeOrgId", simulator)
        self.assertTrue(simulator["appium:autoAcceptAlerts"])

    def test_ios_prebuilt_wda_caps_attach_to_running_wda_without_signing(self):
        target = {"platform": "ios", "deviceId": "u1", "appId": "com.example", "appPath": "/a.ipa",
                  "wdaLocalPort": 8100, "mjpegServerPort": 9100,
                  "prebuiltWDABundleId": "com.corp.WebDriverAgentRunner.xctrunner"}
        caps = mobile_kit.build_caps(target)
        self.assertEqual(caps["appium:webDriverAgentUrl"], "http://127.0.0.1:8100")
        self.assertEqual(caps["appium:mjpegServerPort"], 9100)
        for key in ("wdaLocalPort", "derivedDataPath", "xcodeOrgId", "updatedWDABundleId", "prebuiltWDABundleId"):
            self.assertNotIn("appium:" + key, caps)


def pages(*screens):
    """Simulate a viewport: each advance shows the next screen; the last screen repeats."""
    state = {"i": 0}

    def read():
        return [{"id": key} for key in screens[min(state["i"], len(screens) - 1)]]

    def advance():
        state["i"] += 1
        return state["i"] < len(screens) + 2

    return read, advance


class CollectListTest(unittest.TestCase):
    def test_scroll_mode_dedupes_overlap_and_stops_when_nothing_new(self):
        read, advance = pages(["1", "2", "3"], ["3", "4", "5"], ["5", "6"])
        result = mobile_kit.collect_list(read, advance, key=lambda item: item["id"])
        self.assertEqual([i["id"] for i in result["items"]], ["1", "2", "3", "4", "5", "6"])
        self.assertEqual(result["duplicates"], [])
        self.assertTrue(result["reachedEnd"])

    def test_scroll_mode_reports_item_reappearing_after_it_scrolled_away(self):
        read, advance = pages(["1", "2"], ["3", "4"], ["1", "5"])
        result = mobile_kit.collect_list(read, advance, key=lambda item: item["id"])
        self.assertEqual(result["duplicates"], ["1"])
        self.assertEqual([i["id"] for i in result["items"]], ["1", "2", "3", "4", "5"])

    def test_same_key_twice_in_one_viewport_is_a_duplicate(self):
        read, advance = pages(["1", "1", "2"])
        result = mobile_kit.collect_list(read, advance, key=lambda item: item["id"])
        self.assertEqual(result["duplicates"], ["1"])

    def test_recycled_views_with_new_business_ids_are_new_items(self):
        # Recycled cells keep their element handles; collection keys only on business IDs.
        screens = [[("cell-0", "a"), ("cell-1", "b")], [("cell-0", "c"), ("cell-1", "d")]]
        state = {"i": 0}
        read = lambda: [{"element": e, "id": k} for e, k in screens[min(state["i"], 1)]]

        def advance():
            state["i"] += 1
            return True

        result = mobile_kit.collect_list(read, advance, key=lambda item: item["id"])
        self.assertEqual([i["id"] for i in result["items"]], ["a", "b", "c", "d"])

    def test_pages_mode_treats_any_repeat_across_pages_as_duplicate(self):
        screens = [["1", "2"], ["2", "3"]]
        state = {"i": 0}
        read = lambda: [{"id": k} for k in screens[state["i"]]]

        def advance():
            if state["i"] + 1 >= len(screens):
                return False
            state["i"] += 1
            return True

        result = mobile_kit.collect_list(read, advance, key=lambda item: item["id"], mode="pages")
        self.assertEqual(result["duplicates"], ["2"])
        self.assertTrue(result["reachedEnd"])

    def test_round_budget_exhaustion_is_not_reported_as_end(self):
        state = {"i": 0}

        def read():
            return [{"id": str(state["i"])}]

        def advance():
            state["i"] += 1
            return True

        result = mobile_kit.collect_list(read, advance, key=lambda item: item["id"], max_rounds=5)
        self.assertFalse(result["reachedEnd"])
        self.assertEqual(len(result["items"]), 5)


class LifecycleAndEvidenceTest(unittest.TestCase):
    def test_deeplink_uses_platform_app_key(self):
        calls = []
        driver = type("D", (), {"execute_script": lambda self, *a: calls.append(a)})()
        mobile_kit.open_deeplink(driver, "example://item/1", "com.example.app", "android")
        mobile_kit.open_deeplink(driver, "example://item/1", "com.example.ios", "ios")
        self.assertEqual(calls, [("mobile: deepLink", {"url": "example://item/1", "package": "com.example.app"}),
                                 ("mobile: deepLink", {"url": "example://item/1", "bundleId": "com.example.ios"})])

    def test_permission_dialog_is_clicked_explicitly_or_reported_absent(self):
        button = type("B", (), {"clicked": False, "click": lambda self: setattr(self, "clicked", True)})()
        allow = mobile_kit.ANDROID_PERMISSION_BUTTONS[True][0]
        self.assertTrue(mobile_kit.answer_permission(FakeDriver({("id", allow): [button]}), "android"))
        self.assertTrue(button.clicked)
        self.assertFalse(mobile_kit.answer_permission(FakeDriver({}), "android", timeout=0.01))

    def test_toast_without_node_returns_none_for_screenshot_fallback(self):
        self.assertIsNone(mobile_kit.read_toast(FakeDriver({}), timeout=0.01))
        toast = type("T", (), {"text": "saved"})()
        self.assertEqual(mobile_kit.read_toast(FakeDriver({("xpath", "//android.widget.Toast"): [toast]})), "saved")

    def test_failure_evidence_keeps_collecting_when_one_source_fails(self):
        class Driver:
            page_source = "<hierarchy/>"

            def get_screenshot_as_file(self, path):
                raise RuntimeError("session gone")

            def get_log(self, kind):
                return [{"message": kind + " line"}]

        with tempfile.TemporaryDirectory() as tmp:
            saved = mobile_kit.save_failure_evidence(Driver(), tmp, "android")
            self.assertEqual(saved["screenshotError"], "RuntimeError")
            self.assertEqual(Path(saved["device"]).read_text(), "logcat line")
            self.assertEqual(Path(saved["page-source"]).read_text(), "<hierarchy/>")

    def test_foreground_app_reports_package_mismatch_and_falls_back_to_page_source(self):
        hijacked = type("D", (), {
            "capabilities": {"appium:appPackage": "cn.yunfunsuite.sales"},
            "current_package": "com.heytap.browser",
        })()
        self.assertEqual(
            mobile_kit.foreground_app(hijacked, "android"),
            {"actual": "com.heytap.browser", "expected": "cn.yunfunsuite.sales", "matches": False},
        )
        fallback = type("D", (), {"capabilities": {}})()
        xml = '<hierarchy><android.widget.FrameLayout package="com.heytap.browser" /></hierarchy>'
        self.assertEqual(
            mobile_kit.foreground_app(fallback, "android", expected="cn.yunfunsuite.sales", page_source=xml),
            {"actual": "com.heytap.browser", "expected": "cn.yunfunsuite.sales", "matches": False},
        )
        ios_driver = type("D", (), {
            "capabilities": {"appium:bundleId": "com.example.app"},
            "execute_script": lambda self, cmd: {"bundleId": "com.example.app"} if cmd == "mobile: activeAppInfo" else {},
        })()
        self.assertEqual(
            mobile_kit.foreground_app(ios_driver, "ios"),
            {"actual": "com.example.app", "expected": "com.example.app", "matches": True},
        )
        minimal = type("D", (), {"capabilities": {}, "page_source": "<page/>"})()
        self.assertIsNone(mobile_kit.foreground_app(minimal, "android"))


class ClipboardAndPasteTest(unittest.TestCase):
    def test_wda_bundle_id_resolves_prebuilt_updated_and_default(self):
        self.assertEqual(
            mobile_kit.wda_bundle_id({"prebuiltWDABundleId": "cn.example.app.xctrunner"}),
            "cn.example.app.xctrunner",
        )
        self.assertEqual(
            mobile_kit.wda_bundle_id({"updatedWDABundleId": "com.example.wda"}),
            "com.example.wda.xctrunner",
        )
        self.assertEqual(
            mobile_kit.wda_bundle_id({"updatedWDABundleId": "com.example.wda.xctrunner"}),
            "com.example.wda.xctrunner",
        )
        self.assertEqual(mobile_kit.wda_bundle_id({}), mobile_kit.DEFAULT_WDA_BUNDLE_ID)

    def test_ios_set_clipboard_foregrounds_wda_via_go_ios_verifies_and_returns_to_aut(self):
        events = []

        class IOSDriver:
            capabilities = {"udid": "U1", "bundleId": "cn.example.app"}
            _argus_wda_bundle_id = "cn.example.app.xctrunner"

            def __init__(self):
                self.clipboard = ""

            def set_clipboard_text(self, text):
                events.append(("set_clipboard", text))
                self.clipboard = text

            def get_clipboard_text(self):
                events.append(("get_clipboard", self.clipboard))
                return self.clipboard

            def activate_app(self, bundle_id):
                events.append(("activate_app", bundle_id))

        def fake_run(cmd, **kw):
            events.append(("run", cmd))
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

        driver = IOSDriver()
        with (patch.object(mobile_kit.shutil, "which", side_effect=lambda name: "/bin/ios" if name == "ios" else None),
              patch.object(mobile_kit.subprocess, "run", side_effect=fake_run)):
            mobile_kit.set_clipboard(driver, "肯德基", "ios")

        self.assertEqual(events, [
            ("run", ["/bin/ios", "launch", "cn.example.app.xctrunner", "--udid=U1"]),
            ("set_clipboard", "肯德基"),
            ("get_clipboard", "肯德基"),
            ("activate_app", "cn.example.app"),
        ])

    def test_ios_set_clipboard_falls_back_to_devicectl_and_restores_aut_on_pasteboard_rejection(self):
        events = []

        class RejectingDriver:
            capabilities = {"appium:udid": "U2", "appium:bundleId": "cn.example.app",
                            "appium:updatedWDABundleId": "com.corp.wda"}

            def set_clipboard_text(self, text):
                events.append(("set_clipboard", text))

            def get_clipboard_text(self):
                return ""

            def activate_app(self, bundle_id):
                events.append(("activate_app", bundle_id))

        def fake_run(cmd, **kw):
            events.append(("run", cmd))
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

        with (patch.object(mobile_kit.shutil, "which", side_effect=lambda name: "/usr/bin/xcrun" if name == "xcrun" else None),
              patch.object(mobile_kit.subprocess, "run", side_effect=fake_run),
              patch.object(mobile_kit, "wait_until", side_effect=TimeoutError("pasteboard did not retain text"))):
            with self.assertRaisesRegex(RuntimeError, "pasteboard did not retain text"):
                mobile_kit.set_clipboard(RejectingDriver(), "text", "ios")

        self.assertEqual(events[0], ("run", ["/usr/bin/xcrun", "devicectl", "device", "process", "launch",
                                             "--device", "U2", "com.corp.wda.xctrunner"]))
        self.assertEqual(events[-1], ("activate_app", "cn.example.app"))

    def test_android_and_ios_simulator_set_clipboard_skip_wda_foregrounding(self):
        calls = []

        class SimpleDriver:
            _argus_target_virtual = True

            def set_clipboard_text(self, text):
                calls.append(text)

        with patch.object(mobile_kit.subprocess, "run") as run:
            mobile_kit.set_clipboard(SimpleDriver(), "a", "android")
            mobile_kit.set_clipboard(SimpleDriver(), "b", "ios")
        self.assertEqual(calls, ["a", "b"])
        run.assert_not_called()

    def test_ios_paste_writes_clipboard_holds_element_and_clicks_paste_menu(self):
        events = []
        paste_btn = type("Btn", (), {"click": lambda self: events.append("click_paste")})()
        field = type("El", (), {"id": "el-1", "click": lambda self: events.append("click_field")})()

        class IOSDriver:
            capabilities = {"udid": "U1", "bundleId": "cn.example.app"}
            _argus_wda_bundle_id = "cn.example.app.xctrunner"

            def __init__(self):
                self.clipboard = ""

            def set_clipboard_text(self, text):
                self.clipboard = text
                events.append(("set_clipboard", text))

            def get_clipboard_text(self):
                return self.clipboard

            def activate_app(self, bundle_id):
                events.append(("activate_app", bundle_id))

            def execute_script(self, script, args):
                events.append((script, args))

            def find_elements(self, by, value):
                return [paste_btn] if (by, value) == ("accessibility id", "Paste") else []

        with (patch.object(mobile_kit.shutil, "which", side_effect=lambda name: "/bin/ios" if name == "ios" else None),
              patch.object(mobile_kit.subprocess, "run",
                           return_value=type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})())):
            mobile_kit.paste(IOSDriver(), field, "肯德基", "ios")

        self.assertEqual(events, [
            ("set_clipboard", "肯德基"),
            ("activate_app", "cn.example.app"),
            "click_field",
            ("mobile: touchAndHold", {"elementId": "el-1", "duration": 1.0}),
            "click_paste",
        ])


def _make_png(width, height, bg, rects, *, color_type=6, filter_type=0):
    """Build a minimal 8-bit PNG (RGB or RGBA) with solid ink rectangles for typography unit tests."""
    import struct
    import zlib

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    bpp = 4 if color_type == 6 else 3
    pixels = []
    for y in range(height):
        row = bytearray()
        for x in range(width):
            color = bg
            for rx0, ry0, rx1, ry1, fg in rects:
                if rx0 <= x < rx1 and ry0 <= y < ry1:
                    color = fg
            row.extend(color[:bpp])
        pixels.append(row)

    raw = bytearray()
    prev = bytearray(width * bpp)
    for row in pixels:
        raw.append(filter_type)
        if filter_type == 0:
            raw.extend(row)
        elif filter_type == 1:
            for i, val in enumerate(row):
                left = row[i - bpp] if i >= bpp else 0
                raw.append((val - left) & 0xFF)
        elif filter_type == 2:
            for i, val in enumerate(row):
                raw.append((val - prev[i]) & 0xFF)
        elif filter_type == 3:
            for i, val in enumerate(row):
                left = row[i - bpp] if i >= bpp else 0
                raw.append((val - ((left + prev[i]) >> 1)) & 0xFF)
        elif filter_type == 4:
            for i, val in enumerate(row):
                left = row[i - bpp] if i >= bpp else 0
                up = prev[i]
                up_left = prev[i - bpp] if i >= bpp else 0
                raw.append((val - mobile_kit._paeth(left, up, up_left)) & 0xFF)
        prev = row

    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    return (mobile_kit.PNG_SIGNATURE
            + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(bytes(raw)))
            + chunk(b"IEND", b""))


class TypographyMeasurementTest(unittest.TestCase):
    def _driver(self, png, *, win_w, win_h, caps=None):
        return type("Driver", (), {
            "capabilities": caps or {},
            "get_screenshot_as_png": lambda self: png,
            "get_window_rect": lambda self: {"x": 0, "y": 0, "width": win_w, "height": win_h},
        })()

    def _el(self, x, y, w, h, text=""):
        return type("El", (), {"rect": {"x": x, "y": y, "width": w, "height": h}, "text": text})()

    def test_measures_three_android_fields_and_writes_attempt_evidence_without_customer_text(self):
        # Android @3x (pixelRatio=3.0): 14dp CJK ink ≈ 12dp = 36px, 14dp ASCII ink ≈ 10dp = 30px;
        # line height = 20dp = 60px. 16dp CJK ink ≈ 14dp = 42px (fails 14dp ±1dp).
        white = (255, 255, 255, 255)
        ink = (30, 30, 30, 255)
        png = _make_png(
            300, 260, white,
            [
                (20, 22, 140, 58, ink),    # 36px ink -> 12dp / 0.86 = 13.95dp (PASS 14dp)
                (20, 92, 120, 128, ink),   # 36px ink -> 12dp / 0.86 = 13.95dp (PASS 14dp)
                (20, 165, 100, 195, ink),  # 30px ink -> 10dp / 0.72 = 13.89dp (PASS 14dp ASCII)
            ],
            color_type=6, filter_type=4,
        )
        driver = self._driver(png, win_w=300, win_h=260, caps={"platformName": "Android", "pixelRatio": 3.0})
        fields = [
            ("客户名称", self._el(10, 10, 150, 60, "保密客户甲"), 14),
            ("负责人", self._el(10, 80, 150, 60, "张三"), 14),
            ("相似度", self._el(10, 150, 120, 60, "85%"), 14),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            res = mobile_kit.measure_typography(driver, fields, evidence_dir=tmp)
            self.assertTrue(res["passed"], res)
            self.assertEqual([m["field"] for m in res["measurements"]], ["客户名称", "负责人", "相似度"])
            self.assertEqual(res["measurements"][0]["lineHeightDp"], 20.0)
            self.assertEqual(res["measurements"][0]["inkHeightPx"], 36)
            self.assertAlmostEqual(res["measurements"][0]["estimatedFontDp"], 13.95, places=2)
            self.assertEqual(res["measurements"][2]["inkHeightPx"], 30)
            self.assertAlmostEqual(res["measurements"][2]["estimatedFontDp"], 13.89, places=2)
            ev_json = Path(res["evidenceFile"]).read_text(encoding="utf-8")
            self.assertNotIn("保密客户甲", ev_json)
            self.assertTrue(Path(res["screenshot"]).is_file())

    def test_detects_16dp_regression_against_14dp_expectation_and_supports_all_png_filters(self):
        white = (255, 255, 255)
        ink = (20, 20, 20)
        for ftype in (0, 1, 2, 3, 4):
            with self.subTest(filter_type=ftype):
                # 16dp CJK @3x -> ink 42px (14dp / 0.86 = 16.28dp > 15dp -> FAIL)
                png = _make_png(200, 100, white, [(20, 15, 120, 57, ink)], color_type=2, filter_type=ftype)
                driver = self._driver(png, win_w=200, win_h=100, caps={"platformName": "Android", "pixelRatio": 3.0})
                res = mobile_kit.measure_typography(driver, ("负责人", self._el(10, 5, 140, 72, "李四"), 14))
                self.assertFalse(res["passed"])
                m = res["measurements"][0]
                self.assertEqual(m["inkHeightPx"], 42)
                self.assertFalse(m["inkPass"])
                self.assertGreater(m["estimatedFontDp"], 15.0)

    def test_ios_logical_point_coordinates_scale_to_screenshot_pixels(self):
        white = (255, 255, 255, 255)
        ink = (0, 0, 0, 255)
        # Window 100x100pt, screenshot 300x300px (@3x): element rect (10,10,60,20)pt -> (30,30,180,60)px
        png = _make_png(300, 300, white, [(40, 42, 160, 78, ink)], color_type=6, filter_type=1)
        driver = self._driver(png, win_w=100, win_h=100, caps={"platformName": "iOS"})
        res = mobile_kit.measure_typography(driver, ("相似度", self._el(10, 10, 60, 20, "中文"), 14))
        self.assertTrue(res["passed"], res)
        self.assertEqual((res["coordScale"], res["density"]), (3.0, 3.0))
        self.assertEqual(res["measurements"][0]["lineHeightDp"], 20.0)
        self.assertEqual(res["measurements"][0]["inkHeightPx"], 36)

    def test_invalid_inputs_are_rejected(self):
        driver = self._driver(b"not-a-png", win_w=100, win_h=100)
        with self.assertRaises(ValueError):
            mobile_kit.measure_typography(driver, [])
        with self.assertRaises(ValueError):
            mobile_kit.measure_typography(driver, ("x", self._el(0, 0, 10, 10), 0))
        with self.assertRaises(ValueError):
            mobile_kit.measure_typography(driver, ("x", self._el(0, 0, 10, 10), 14))


if __name__ == "__main__":
    unittest.main()
