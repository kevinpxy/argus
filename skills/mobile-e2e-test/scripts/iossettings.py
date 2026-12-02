#!/usr/bin/env python3
"""Drive the iOS Settings app through a running WebDriverAgent: Wi-Fi HTTP proxy, airplane mode, opening a URL.

Used by devicenet.py; needs WDA answering on 127.0.0.1:<wdaLocalPort> (wda.py start). UI labels for English and
Chinese system languages live in LABELS; when a device shows other text, extend LABELS rather than the flows.
"""
import http.client
import json
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

SETTINGS = "com.apple.Preferences"
LABELS = {
    "wifi": ("Wi-Fi", "WLAN", "无线局域网"),
    "info": ("More Info", "更多信息"),
    "configureProxy": ("Configure Proxy", "配置代理"),
    "off": ("Off", "关闭"),
    "manual": ("Manual", "手动"),
    "save": ("Save", "存储", "储存", "保存"),
    "airplane": ("Airplane Mode", "飞行模式"),
}
ELEMENT_NAMES = {
    "wifi": ("com.apple.settings.wifi",),
    "airplane": ("com.apple.settings.airplaneMode",),
}
MAX_SWIPES = 5
LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class SettingsError(RuntimeError):
    pass


def http_json(method, url, body=None, timeout=30):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with LOCAL_OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        raw = exc.read()
    except http.client.HTTPException as exc:
        raise SettingsError(f"WDA transport error on {method} {url}: {exc}") from exc
    try:
        return json.loads(raw or b"{}")
    except json.JSONDecodeError as exc:
        raise SettingsError(f"WDA returned invalid JSON on {method} {url}: {exc}") from exc


def _predicate(kind, labels, names=()):
    kinds = (kind,) if isinstance(kind, str) else tuple(kind)
    type_clause = " OR ".join(f"type == '{k}'" for k in kinds)
    if len(kinds) > 1:
        type_clause = f"({type_clause})"
    quoted = ", ".join("'" + label.replace("'", "\\'") + "'" for label in (*labels, *names))
    return f"{type_clause} AND (label IN {{{quoted}}} OR name IN {{{quoted}}})"


class Wda:
    def __init__(self, port, request=http_json):
        self.base = f"http://127.0.0.1:{port}"
        self.request = request
        self.sid = None

    def ready(self):
        try:
            return bool(self.request("GET", self.base + "/status").get("value", {}).get("ready", True))
        except (SettingsError, OSError, http.client.HTTPException, ValueError):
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

    def __exit__(self, exc_type, exc, tb):
        if not self.sid:
            return
        try:
            self.request("DELETE", f"{self.base}/session/{self.sid}")
        except (SettingsError, OSError, http.client.HTTPException, ValueError):
            if exc_type is None:
                raise
        finally:
            self.sid = None

    def relaunch(self, bundle_id):
        self.call("POST", "/wda/apps/terminate", {"bundleId": bundle_id})
        self.call("POST", "/wda/apps/launch", {"bundleId": bundle_id})

    def find(self, kind, key):
        pred = _predicate(kind, LABELS[key], ELEMENT_NAMES.get(key, ()))
        found = self.call("POST", "/element", {"using": "predicate string", "value": pred})
        return found and (found.get("ELEMENT") or found.get("element-6066-11e4-a52e-4f735466cecf"))

    def find_all(self, kind, key):
        pred = _predicate(kind, LABELS[key], ELEMENT_NAMES.get(key, ()))
        found = self.call("POST", "/elements", {"using": "predicate string", "value": pred}) or []
        return [e.get("ELEMENT") or e.get("element-6066-11e4-a52e-4f735466cecf") for e in found]

    def find_scrolling(self, kind, key):
        for _ in range(MAX_SWIPES + 1):
            element = self.find(kind, key)
            if element:
                if element in LABELS[key] or element in ELEMENT_NAMES.get(key, ()):
                    return element
                rect = self.call("GET", f"/element/{element}/rect")
                if isinstance(rect, dict) and rect.get("x", 0) > 0 and rect.get("y", 0) <= 880:
                    return element
            app = self.call("POST", "/element", {"using": "class name", "value": "XCUIElementTypeApplication"})
            app_id = app and (app.get("ELEMENT") or app.get("element-6066-11e4-a52e-4f735466cecf"))
            self.call("POST", f"/wda/element/{app_id}/swipe", {"direction": "up"})
            time.sleep(0.5)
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


def _read_proxy_mode(wda, cell):
    raw = wda.value(cell)
    mode = _mode(raw)
    if mode != "other" or raw not in LABELS["configureProxy"]:
        return mode
    # iOS 18+/26 renders Configure Proxy as a StaticText inside an unnamed Cell; the current mode is a sibling StaticText.
    src = wda.call("GET", "/source")
    if isinstance(src, str) and src.lstrip().startswith("<"):
        root = ET.fromstring(src)
        for container in root.iter("XCUIElementTypeCell"):
            texts = [el.attrib.get("label") or el.attrib.get("value") or ""
                     for el in container.iter("XCUIElementTypeStaticText")]
            if any(t in LABELS["configureProxy"] for t in texts):
                for t in texts:
                    if t not in LABELS["configureProxy"]:
                        return _mode(t)
    return "other"


def _tap_topmost_info(wda):
    # Wi-Fi list shows "More Info" for every nearby network; the connected network is always topmost.
    if wda.find_all("XCUIElementTypeButton", "info"):
        src = wda.call("GET", "/source")
        if isinstance(src, str) and src.lstrip().startswith("<"):
            root = ET.fromstring(src)
            candidates = [
                el for el in root.iter("XCUIElementTypeButton")
                if (el.attrib.get("label") in LABELS["info"] or el.attrib.get("name") in LABELS["info"])
                and el.attrib.get("x") and el.attrib.get("y")
            ]
            if candidates:
                top = min(candidates, key=lambda el: int(el.attrib["y"]))
                x = int(top.attrib["x"]) + int(top.attrib.get("width", 26)) / 2
                y = int(top.attrib["y"]) + int(top.attrib.get("height", 26)) / 2
                wda.call("POST", "/wda/tap", {"x": x, "y": y})
                return
    wda.tap(wda.find_scrolling("XCUIElementTypeButton", "info"))


def _open_proxy_page(wda):
    wda.relaunch(SETTINGS)
    wda.tap(wda.find_scrolling(("XCUIElementTypeCell", "XCUIElementTypeButton"), "wifi"))
    time.sleep(0.5)
    _tap_topmost_info(wda)
    time.sleep(0.5)
    cell = wda.find_scrolling(("XCUIElementTypeCell", "XCUIElementTypeStaticText"), "configureProxy")
    mode = _read_proxy_mode(wda, cell)
    wda.tap(cell)
    time.sleep(0.5)
    if not wda.find(("XCUIElementTypeCell", "XCUIElementTypeStaticText"), "manual"):
        wda.tap(cell)
        time.sleep(0.5)
    return mode


def _write_proxy(wda, mode, host=None, port=None):
    wda.tap(wda.find_scrolling(("XCUIElementTypeCell", "XCUIElementTypeStaticText"), mode))
    if mode == "manual":
        time.sleep(0.3)
        fields = wda.text_fields()
        if len(fields) < 2:
            raise SettingsError("manual proxy page shows fewer than two text fields (server, port)")
        wda.type_into(fields[0], host)
        wda.type_into(fields[1], str(port))
    save_btn = wda.find_scrolling("XCUIElementTypeButton", "save")
    save_enabled = True if save_btn in LABELS["save"] else wda.call("GET", f"/element/{save_btn}/enabled")
    if save_enabled is False:
        back = wda.call("POST", "/element", {"using": "predicate string", "value": "name == 'BackButton'"})
        if back:
            wda.tap(back.get("ELEMENT") or back.get("element-6066-11e4-a52e-4f735466cecf"))
    else:
        wda.tap(save_btn)
    time.sleep(0.5)
    cell = wda.find_scrolling(("XCUIElementTypeCell", "XCUIElementTypeStaticText"), "configureProxy")
    return _read_proxy_mode(wda, cell)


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
        # iOS 18+/26 switch elements span the full row width; center tap misses the toggle knob on the right.
        if (wda.value(switch) == "1") != enabled:
            rect = wda.call("GET", f"/element/{switch}/rect")
            if isinstance(rect, dict) and rect.get("width", 0) > 80:
                wda.call("POST", "/wda/tap", {"x": rect["x"] + rect["width"] - 35, "y": rect["y"] + rect["height"] / 2})
                time.sleep(0.5)
    return wda.value(switch)
