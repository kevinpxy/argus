#!/usr/bin/env python3
"""Drive the iOS Settings app through a running WebDriverAgent: Wi-Fi HTTP proxy, airplane mode, opening a URL.

Used by devicenet.py; needs WDA answering on 127.0.0.1:<wdaLocalPort> (wda.py start). UI labels for English and
Chinese system languages live in LABELS; when a device shows other text, extend LABELS rather than the flows.
"""
import json
import urllib.error
import urllib.request

SETTINGS = "com.apple.Preferences"
LABELS = {
    "wifi": ("Wi-Fi", "WLAN", "无线局域网"),
    "info": ("More Info", "更多信息"),
    "configureProxy": ("Configure Proxy", "配置代理"),
    "off": ("Off", "关闭"),
    "manual": ("Manual", "手动"),
    "save": ("Save", "存储", "储存"),
    "airplane": ("Airplane Mode", "飞行模式"),
}
MAX_SWIPES = 5


class SettingsError(RuntimeError):
    pass


def http_json(method, url, body=None, timeout=30):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return json.loads(exc.read() or b"{}")


def _predicate(kind, labels):
    quoted = ", ".join("'" + label.replace("'", "\\'") + "'" for label in labels)
    return f"type == '{kind}' AND (label IN {{{quoted}}} OR name IN {{{quoted}}})"


class Wda:
    def __init__(self, port, request=http_json):
        self.base = f"http://127.0.0.1:{port}"
        self.request = request
        self.sid = None

    def ready(self):
        try:
            return bool(self.request("GET", self.base + "/status").get("value", {}).get("ready", True))
        except OSError:
            return False

    def call(self, method, path, body=None):
        reply = self.request(method, f"{self.base}/session/{self.sid}{path}", body)
        value = reply.get("value")
        if isinstance(value, dict) and value.get("error"):
            if value["error"] == "no such element":
                return None
            raise SettingsError(f"WDA {path}: {value.get('message') or value['error']}")
        return value

    def __enter__(self):
        reply = self.request("POST", self.base + "/session", {"capabilities": {}})
        self.sid = reply.get("sessionId") or (reply.get("value") or {}).get("sessionId")
        if not self.sid:
            raise SettingsError("WDA did not create a session")
        return self

    def __exit__(self, *exc):
        self.request("DELETE", f"{self.base}/session/{self.sid}")

    def relaunch(self, bundle_id):
        self.call("POST", "/wda/apps/terminate", {"bundleId": bundle_id})
        self.call("POST", "/wda/apps/launch", {"bundleId": bundle_id})

    def find(self, kind, key):
        found = self.call("POST", "/element", {"using": "predicate string", "value": _predicate(kind, LABELS[key])})
        return found and (found.get("ELEMENT") or found.get("element-6066-11e4-a52e-4f735466cecf"))

    def find_scrolling(self, kind, key):
        for _ in range(MAX_SWIPES + 1):
            element = self.find(kind, key)
            if element:
                return element
            app = self.call("POST", "/element", {"using": "class name", "value": "XCUIElementTypeApplication"})
            app_id = app and (app.get("ELEMENT") or app.get("element-6066-11e4-a52e-4f735466cecf"))
            self.call("POST", f"/wda/element/{app_id}/swipe", {"direction": "up"})
        raise SettingsError(f"'{'/'.join(LABELS[key])}' not found in Settings")

    def tap(self, element):
        self.call("POST", f"/element/{element}/click")

    def value(self, element):
        return self.call("GET", f"/element/{element}/attribute/value")

    def text_fields(self):
        found = self.call("POST", "/elements", {"using": "class name", "value": "XCUIElementTypeTextField"}) or []
        return [f.get("ELEMENT") or f.get("element-6066-11e4-a52e-4f735466cecf") for f in found]

    def type_into(self, element, text):
        self.call("POST", f"/element/{element}/clear")
        self.call("POST", f"/element/{element}/value", {"value": list(text)})

    def open_url(self, url):
        self.call("POST", "/url", {"url": url})


def _mode(raw):
    for key in ("off", "manual"):
        if raw in LABELS[key]:
            return key
    return "other"


def _open_proxy_page(wda):
    wda.relaunch(SETTINGS)
    wda.tap(wda.find_scrolling("XCUIElementTypeCell", "wifi"))
    wda.tap(wda.find_scrolling("XCUIElementTypeButton", "info"))
    cell = wda.find_scrolling("XCUIElementTypeCell", "configureProxy")
    mode = _mode(wda.value(cell))
    wda.tap(cell)
    return mode


def _write_proxy(wda, mode, host=None, port=None):
    wda.tap(wda.find_scrolling("XCUIElementTypeCell", mode))
    if mode == "manual":
        fields = wda.text_fields()
        if len(fields) < 2:
            raise SettingsError("manual proxy page shows fewer than two text fields (server, port)")
        wda.type_into(fields[0], host)
        wda.type_into(fields[1], str(port))
    wda.tap(wda.find_scrolling("XCUIElementTypeButton", "save"))
    return _mode(wda.value(wda.find_scrolling("XCUIElementTypeCell", "configureProxy")))


def set_wifi_proxy(wda, host, port):
    """Point the current Wi-Fi network at host:port; return the previous setting and the mode read back."""
    mode = _open_proxy_page(wda)
    if mode == "other":
        raise SettingsError("current Wi-Fi proxy is Automatic; ask the user to set it to Off first")
    previous = {"mode": mode}
    if mode == "manual":
        fields = wda.text_fields()
        previous.update(host=wda.value(fields[0]), port=wda.value(fields[1]))
    return previous, _write_proxy(wda, "manual", host, port)


def restore_wifi_proxy(wda, previous):
    _open_proxy_page(wda)
    return _write_proxy(wda, previous["mode"], previous.get("host"), previous.get("port"))


def set_airplane(wda, enabled):
    """Flip the Airplane Mode switch to `enabled`; return the switch value read back ("1"/"0")."""
    wda.relaunch(SETTINGS)
    switch = wda.find_scrolling("XCUIElementTypeSwitch", "airplane")
    if (wda.value(switch) == "1") != enabled:
        wda.tap(switch)
    return wda.value(switch)
