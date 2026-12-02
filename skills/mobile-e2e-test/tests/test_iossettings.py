from pathlib import Path
import re
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import iossettings  # noqa: E402

MODE_LABEL = {"off": "Off", "manual": "Manual", "auto": "Automatic"}


class FakeSettingsDevice:
    """WDA HTTP stand-in for an iPhone's Settings app: Wi-Fi proxy page, airplane switch, Safari URLs."""

    def __init__(self, mode="off", host="", port="", airplane="0", hidden_until_swipe=("Configure Proxy",),
                 swipe_reveals=True):
        self.proxy = {"mode": mode, "host": host, "port": port}
        self.airplane = airplane
        self.hidden = set(hidden_until_swipe)
        self.swipe_reveals = swipe_reveals
        self.pending = None
        self.opened = []
        self.on_url = None

    def __call__(self, method, url, body=None):
        path = re.sub(r"^http://127\.0\.0\.1:\d+(/session/[^/]+)?", "", url)
        if path == "/status":
            return {"value": {"ready": True}}
        if method == "POST" and path == "/session" and body is not None and "capabilities" in body:
            return {"value": {"sessionId": "S"}, "sessionId": "S"}
        if path.startswith("/wda/apps/") or method == "DELETE":
            return {"value": None}
        if path == "/element" and body["using"] == "class name":
            return {"value": {"ELEMENT": "app"}}
        if path == "/element":
            labels = re.findall(r"'([^']+)'", body["value"].split("IN", 1)[1])
            label = labels[0]
            if label in self.hidden:
                return {"value": {"error": "no such element"}}
            return {"value": {"ELEMENT": label}}
        if path.endswith("/swipe"):
            if self.swipe_reveals:
                self.hidden.clear()
            return {"value": None}
        if path == "/elements":
            return {"value": [{"ELEMENT": "server"}, {"ELEMENT": "port"}] if self._page_mode() == "manual" else []}
        element = path.split("/")[2] if path.startswith("/element/") else None
        if path.endswith("/click"):
            return self._click(element)
        if path.endswith("/attribute/value"):
            return {"value": self._value(element)}
        if path.endswith("/clear"):
            self.pending[element] = ""
            return {"value": None}
        if path.endswith("/value"):
            self.pending[element] += "".join(body["value"])
            return {"value": None}
        if path == "/url":
            self.opened.append(body["url"])
            if self.on_url:
                self.on_url(body["url"])
            return {"value": None}
        raise AssertionError(f"unexpected WDA call {method} {path}")

    def _page_mode(self):
        return self.pending["mode"] if self.pending else None

    def _click(self, element):
        if element == "Configure Proxy":
            self.pending = dict(self.proxy, server=self.proxy["host"])
        elif element in ("Off", "Manual") and self.pending is not None:
            self.pending["mode"] = element.lower()
        elif element == "Save":
            self.proxy = {"mode": self.pending["mode"], "host": self.pending.get("server", ""),
                          "port": self.pending.get("port", "")}
            if self.proxy["mode"] == "off":
                self.proxy.update(host="", port="")
            self.pending = None
        elif element == "Airplane Mode":
            self.airplane = "0" if self.airplane == "1" else "1"
        return {"value": None}

    def _value(self, element):
        if element == "Configure Proxy":
            return MODE_LABEL[self.proxy["mode"]]
        if element in ("server", "port"):
            return self.pending["server" if element == "server" else "port"]
        if element == "Airplane Mode":
            return self.airplane
        return None


class IosSettingsTest(unittest.TestCase):
    def wda(self, device):
        return iossettings.Wda(8100, request=device)

    def test_sets_manual_proxy_and_restores_off(self):
        device = FakeSettingsDevice()
        with self.wda(device) as wda:
            previous, readback = iossettings.set_wifi_proxy(wda, "192.0.2.10", 8080)
        self.assertEqual((previous, readback), ({"mode": "off"}, "manual"))
        self.assertEqual(device.proxy, {"mode": "manual", "host": "192.0.2.10", "port": "8080"})
        with self.wda(device) as wda:
            self.assertEqual(iossettings.restore_wifi_proxy(wda, previous), "off")
        self.assertEqual(device.proxy["mode"], "off")

    def test_restores_a_previous_manual_proxy(self):
        device = FakeSettingsDevice(mode="manual", host="10.0.0.9", port="3128")
        with self.wda(device) as wda:
            previous, _ = iossettings.set_wifi_proxy(wda, "192.0.2.10", 8080)
            self.assertEqual(previous, {"mode": "manual", "host": "10.0.0.9", "port": "3128"})
            iossettings.restore_wifi_proxy(wda, previous)
        self.assertEqual(device.proxy, {"mode": "manual", "host": "10.0.0.9", "port": "3128"})

    def test_automatic_proxy_is_left_for_the_user(self):
        device = FakeSettingsDevice(mode="auto")
        with self.wda(device) as wda, self.assertRaises(iossettings.SettingsError):
            iossettings.set_wifi_proxy(wda, "192.0.2.10", 8080)
        self.assertEqual(device.proxy["mode"], "auto")

    def test_missing_control_reports_its_labels(self):
        device = FakeSettingsDevice(hidden_until_swipe=("Wi-Fi",), swipe_reveals=False)
        with self.wda(device) as wda, self.assertRaisesRegex(iossettings.SettingsError, "无线局域网"):
            iossettings.set_wifi_proxy(wda, "192.0.2.10", 8080)

    def test_airplane_switch_converges_to_requested_state(self):
        device = FakeSettingsDevice()
        with self.wda(device) as wda:
            self.assertEqual(iossettings.set_airplane(wda, True), "1")
            self.assertEqual(iossettings.set_airplane(wda, True), "1")
            self.assertEqual(iossettings.set_airplane(wda, False), "0")

    def test_predicate_lists_english_and_chinese_labels(self):
        predicate = iossettings._predicate("XCUIElementTypeCell", iossettings.LABELS["configureProxy"])
        self.assertIn("'Configure Proxy', '配置代理'", predicate)

    def test_exit_preserves_original_error_when_wda_forward_resets(self):
        def flaky(method, url, body=None):
            if method == "POST" and url.endswith("/session"):
                return {"value": {"sessionId": "S"}, "sessionId": "S"}
            if method == "DELETE":
                raise ConnectionResetError("delete failed after reset")
            raise iossettings.SettingsError("original WDA error")

        with self.assertRaisesRegex(iossettings.SettingsError, "original WDA error"):
            with self.wda(flaky) as wda:
                wda.relaunch(iossettings.SETTINGS)

    def test_ready_returns_false_on_truncated_or_http_exception(self):
        import http.client
        import json

        for exc in (http.client.IncompleteRead(b"{"), json.JSONDecodeError("bad", "{", 1)):
            def broken(method, url, body=None, err=exc):
                raise err

            self.assertFalse(self.wda(broken).ready())

    def test_http_json_bypasses_http_proxy_for_localhost(self):
        import http.server
        import os
        import threading

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"value": {"ready": true}}')

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.handle_request, daemon=True)
        thread.start()
        saved = {k: os.environ.get(k) for k in ("HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy")}
        def restore():
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.addCleanup(restore)
        os.environ["HTTP_PROXY"] = "http://127.0.0.1:1"
        os.environ["http_proxy"] = "http://127.0.0.1:1"
        os.environ.pop("NO_PROXY", None)
        os.environ.pop("no_proxy", None)
        reply = iossettings.http_json("GET", f"http://127.0.0.1:{server.server_port}/status", timeout=5)
        self.assertEqual(reply, {"value": {"ready": True}})


if __name__ == "__main__":
    unittest.main()
