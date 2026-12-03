"""Business-neutral Appium helpers shared by every Argus mobile harness.

Driver-facing helpers take an Appium driver; pure helpers (locate strategy order, edge inputs,
capabilities, list collection) are unit-tested without a device.
"""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import math
import os
import re
from contextlib import contextmanager, ExitStack
import shutil
import struct
import subprocess
import tempfile
from threading import Event
import time
from pathlib import Path
import zlib

# Strategy order: stable accessibility/resource IDs first, platform-native queries next, XPath last.
STRATEGIES = (
    ("accessibility", "accessibility id"),
    ("id", "id"),
    ("uiautomator", "-android uiautomator"),
    ("predicate", "-ios predicate string"),
    ("classChain", "-ios class chain"),
    ("xpath", "xpath"),
)
PASTE_LABELS = ("Paste", "粘贴")
DEFAULT_WDA_BUNDLE_ID = "com.facebook.WebDriverAgentRunner.xctrunner"
ANDROID_PERMISSION_BUTTONS = {
    True: ("com.android.permissioncontroller:id/permission_allow_foreground_only_button",
           "com.android.permissioncontroller:id/permission_allow_button",
           "com.android.permissioncontroller:id/permission_allow_one_time_button"),
    False: ("com.android.permissioncontroller:id/permission_deny_button",
            "com.android.permissioncontroller:id/permission_deny_and_dont_ask_again_button"),
}


def _ordered_locators(spec):
    unknown = set(spec) - {name for name, _ in STRATEGIES}
    if unknown:
        raise ValueError("unknown locator strategy: " + ", ".join(sorted(unknown)))
    order = [(name, by, spec[name]) for name, by in STRATEGIES if name in spec]
    if not order:
        raise ValueError("locator spec cannot be empty")
    return order


def locate(driver, spec, timeout=10.0, interval=0.2):
    """Return the single element matched by the highest-priority strategy in spec."""
    order = _ordered_locators(spec)
    deadline = time.monotonic() + timeout
    while True:
        for name, by, value in order:
            found = driver.find_elements(by, value)
            if len(found) == 1:
                return found[0]
            if len(found) > 1:
                raise LookupError(f"ambiguous locator {name}: {len(found)} matches")
        if time.monotonic() >= deadline:
            raise LookupError("not found by " + ", ".join(name for name, _, _ in order))
        time.sleep(interval)


def wait_any(driver, specs, timeout=10.0, interval=0.2):
    """Wait until one named anchor in specs matches uniquely; returns (name, element)."""
    if not isinstance(specs, dict) or not specs:
        raise ValueError("specs must be a non-empty {name: locator_spec} mapping")
    ordered = [(label, _ordered_locators(spec)) for label, spec in specs.items()]
    deadline = time.monotonic() + timeout
    while True:
        for label, order in ordered:
            for name, by, value in order:
                found = driver.find_elements(by, value)
                if len(found) == 1:
                    return label, found[0]
                if len(found) > 1:
                    raise LookupError(f"ambiguous locator {label}.{name}: {len(found)} matches")
        if time.monotonic() >= deadline:
            raise LookupError("none of the anchors found: " + ", ".join(specs))
        time.sleep(interval)


def wait_gone(driver, spec, timeout=10.0, interval=0.2):
    """Wait until no strategy in spec matches any element."""
    order = _ordered_locators(spec)
    deadline = time.monotonic() + timeout
    while True:
        if all(not driver.find_elements(by, value) for _, by, value in order):
            return True
        if time.monotonic() >= deadline:
            raise TimeoutError("still present: " + ", ".join(name for name, _, _ in order))
        time.sleep(interval)


def wait_until(predicate, timeout=10.0, interval=0.2, message="condition not met"):
    """Poll predicate until it returns a truthy value; raises TimeoutError on deadline."""
    deadline = time.monotonic() + timeout
    while True:
        value = predicate()
        if value:
            return value
        if time.monotonic() >= deadline:
            raise TimeoutError(message)
        time.sleep(interval)


def hide_keyboard_if_shown(driver):
    """Dismiss the soft keyboard only when shown, avoiding slow unconditional hideKeyboard calls."""
    try:
        if not driver.is_keyboard_shown():
            return False
        driver.hide_keyboard()
        return True
    except Exception:
        return False


class MobileState:
    """Tracks reusable read-only UI precondition state across tests in one driver session."""

    def __init__(self):
        self.key = None
        self.account = None
        self.session_id = None
        self.current_session_id = None
        self.data = None
        self.last_outcome = None
        self.case_reuse = None
        self._touched_in_case = False

    @staticmethod
    def account_key(account):
        if isinstance(account, dict):
            raw = f"{account.get('username', '')}\0{account.get('tenant', '')}".encode("utf-8")
            return hashlib.sha256(raw).hexdigest()
        return account

    def invalidate(self):
        self._touched_in_case = True
        self.key = None
        self.account = None
        self.session_id = None
        self.data = None

    def begin_case(self, session_id=None, *, ui_used=True):
        self.case_reuse = None
        self._touched_in_case = False
        if not ui_used:
            return
        self.current_session_id = session_id
        if self.session_id is not None and session_id != self.session_id:
            self.invalidate()
            self._touched_in_case = False

    def end_case(self, outcome, *, ui_used=True):
        if outcome != "passed":
            self.last_outcome = outcome
            self.invalidate()
            return
        if not ui_used:
            return
        self.last_outcome = "passed"
        if not self._touched_in_case:
            self.invalidate()

    def can_reuse(self, key, *, account=None, session_id=None):
        sid = self.current_session_id if session_id is None else session_id
        return (
            self.last_outcome == "passed"
            and self.key is not None
            and self.key == key
            and self.account == self.account_key(account)
            and self.session_id == sid
        )

    def mark(self, key, *, account=None, session_id=None, data=None):
        sid = self.current_session_id if session_id is None else session_id
        self._touched_in_case = True
        self.key = key
        self.account = self.account_key(account)
        self.session_id = sid
        self.data = data

    def ensure(self, key, *, prepare, verify, account=None, session_id=None, keep=True):
        sid = self.current_session_id if session_id is None else session_id
        self._touched_in_case = True
        if self.can_reuse(key, account=account, session_id=sid):
            try:
                verified = verify()
            except (LookupError, TimeoutError):
                verified = False
            if verified:
                data = self.data if self.data is not None else verified
                self.case_reuse = "reused"
                if not keep:
                    self.invalidate()
                return data
        self.invalidate()
        data = prepare()
        self.case_reuse = "prepared"
        if keep:
            self.mark(key, account=account, session_id=sid, data=data)
        return data


CHECK_KINDS = {"exact_text", "unobscured", "aligned"}


def required_checks(item):
    checks = [entry for mark in item.iter_markers("mobile_checks") for entry in mark.args]
    if any(not isinstance(entry, (tuple, list)) or len(entry) != 2
           or type(entry[0]) is not int or entry[0] < 0
           or not isinstance(entry[1], str) or entry[1] not in CHECK_KINDS for entry in checks):
        raise ValueError("mobile_checks needs (assertion index, check kind) pairs")
    rows = [{"index": index, "kind": kind} for index, kind in checks]
    if len({(row["index"], row["kind"]) for row in rows}) != len(rows):
        raise ValueError("duplicate mobile_checks requirement")
    return rows


def _rect(value):
    rect = value if isinstance(value, dict) else getattr(value, "rect", None)
    if (not isinstance(rect, dict) or any(type(rect.get(k)) not in (int, float)
            or not math.isfinite(rect[k]) for k in ("x", "y", "width", "height"))
            or rect["width"] <= 0 or rect["height"] <= 0):
        raise ValueError("bounds must contain finite x/y and positive width/height")
    return {k: rect[k] for k in ("x", "y", "width", "height")}


def check_passed(check):
    """Recompute the verdict from recorded observations, including at the execution gate."""
    kind = check["kind"]
    if kind == "exact_text":
        for key in ("actualHash", "expectedHash"):
            if len(check[key]) != 64 or any(c not in "0123456789abcdef" for c in check[key]):
                raise ValueError("invalid literal hash")
        return check["actualHash"] == check["expectedHash"]
    rects = [_rect(rect) for rect in check["rects"]]
    if kind == "unobscured":
        if not rects or len(check["displayed"]) != len(rects) or any(type(v) is not bool for v in check["displayed"]):
            raise ValueError("unobscured needs displayed flags for every target")
        view = _rect(check["viewport"])
        overlays = [_rect(rect) for rect in check["occluders"]]
        return all(check["displayed"]) and all(
            rect["x"] >= view["x"] and rect["y"] >= view["y"]
            and rect["x"] + rect["width"] <= view["x"] + view["width"]
            and rect["y"] + rect["height"] <= view["y"] + view["height"]
            and not any(rect["x"] < overlay["x"] + overlay["width"]
                        and rect["x"] + rect["width"] > overlay["x"]
                        and rect["y"] < overlay["y"] + overlay["height"]
                        and rect["y"] + rect["height"] > overlay["y"] for overlay in overlays)
            for rect in rects)
    if kind == "aligned":
        edge, tolerance = check["edge"], check["tolerance"]
        if len(rects) < 2 or edge not in ("left", "right", "top", "bottom", "center_x", "center_y"):
            raise ValueError("aligned needs at least two elements and a valid edge")
        if type(tolerance) not in (int, float) or not math.isfinite(tolerance) or tolerance < 0:
            raise ValueError("alignment tolerance must be finite and nonnegative")
        axis, size = ("x", "width") if edge in ("left", "right", "center_x") else ("y", "height")
        factor = 0.5 if edge.startswith("center_") else 1 if edge in ("right", "bottom") else 0
        positions = [rect[axis] + factor * rect[size] for rect in rects]
        return max(positions) - min(positions) <= tolerance
    raise ValueError("unknown mobile check kind")


def mobile_check_gaps(record):
    """Legacy records stay valid; declared checks must prove every passed attempt."""
    requirements, checks = record.get("requiredChecks", []), record.get("assertionChecks", [])
    if not isinstance(requirements, list) or not isinstance(checks, list):
        return ["invalid mobile assertion evidence"]
    try:
        required = {(row["index"], row["kind"]) for row in requirements}
        if len(required) != len(requirements) or any(type(index) is not int or index < 0 or kind not in CHECK_KINDS
                                                     for index, kind in required):
            raise ValueError("invalid required checks")
        observed = set()
        for check in checks:
            key = (check["index"], check["kind"])
            if type(check["index"]) is not int or key not in required or type(check.get("passed")) is not bool:
                raise ValueError("unbound mobile check")
            passed = check_passed(check)
            if passed != check["passed"] or not passed and record["outcome"] not in ("failed", "error"):
                raise ValueError("mobile check verdict disagrees with observations")
            observed.add(key)
        if record["outcome"] == "passed" and required != observed:
            raise ValueError("missing required mobile checks")
    except (KeyError, TypeError, ValueError) as error:
        return [str(error)]
    return []


class MobileAssertions:
    def __init__(self, driver, unavailable=None):
        self.driver, self.unavailable, self.checks = driver, unavailable, []

    def _record(self, index, kind, **observation):
        check = {"index": index, "kind": kind, **observation}
        check["passed"] = check_passed(check)
        self.checks.append(check)
        if not check["passed"]:
            raise AssertionError(f"mobile assertion {index}: {kind} failed")
        return check

    def exact_text(self, index, element, expected):
        # Keep customer text out of raw results; preserve literal equality without normalization.
        hash_text = lambda value: hashlib.sha256(value.encode("utf-8")).hexdigest()
        return self._record(index, "exact_text", actualHash=hash_text(element.text), expectedHash=hash_text(expected))

    def unobscured(self, index, elements, *, viewport=None, occluders=(), keyboard=None):
        if self.driver.is_keyboard_shown() and keyboard is None:
            message = "keyboard bounds unavailable; cannot prove unobscured targets"
            if self.unavailable:
                self.unavailable(message)
            raise LookupError(message)
        elements = list(elements)
        overlays = list(occluders) + ([keyboard] if keyboard is not None else [])
        return self._record(index, "unobscured", rects=[_rect(e) for e in elements],
                            displayed=[e.is_displayed() for e in elements],
                            viewport=_rect(viewport if viewport is not None else self.driver.get_window_rect()),
                            occluders=[_rect(e) for e in overlays])

    def aligned(self, index, elements, *, edge="center_y", tolerance=2):
        return self._record(index, "aligned", rects=[_rect(e) for e in elements], edge=edge, tolerance=tolerance)


CJK_RE = re.compile(r"[\u4e00-\u9fff]")
DEFAULT_CJK_INK_SCALE = 0.86
DEFAULT_ASCII_INK_SCALE = 0.72
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _paeth(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def _unfilter_scanline(ftype, raw, prev, bpp):
    out = bytearray(len(raw))
    if ftype == 0:
        out[:] = raw
    elif ftype == 1:
        for i, byte in enumerate(raw):
            out[i] = (byte + (out[i - bpp] if i >= bpp else 0)) & 0xFF
    elif ftype == 2:
        for i, byte in enumerate(raw):
            out[i] = (byte + prev[i]) & 0xFF
    elif ftype == 3:
        for i, byte in enumerate(raw):
            left = out[i - bpp] if i >= bpp else 0
            out[i] = (byte + ((left + prev[i]) >> 1)) & 0xFF
    elif ftype == 4:
        for i, byte in enumerate(raw):
            left = out[i - bpp] if i >= bpp else 0
            up = prev[i]
            up_left = prev[i - bpp] if i >= bpp else 0
            out[i] = (byte + _paeth(left, up, up_left)) & 0xFF
    else:
        raise ValueError(f"unsupported PNG filter type: {ftype}")
    return out


def _row_slice_rgb(row, color_type, palette, x0, x1):
    out = bytearray((x1 - x0) * 3)
    if color_type == 2:
        out[:] = row[x0 * 3:x1 * 3]
    elif color_type == 6:
        for i, x in enumerate(range(x0, x1)):
            base = x * 4
            out[i * 3:i * 3 + 3] = row[base:base + 3]
    elif color_type == 0:
        for i, x in enumerate(range(x0, x1)):
            v = row[x]
            out[i * 3:i * 3 + 3] = (v, v, v)
    elif color_type == 4:
        for i, x in enumerate(range(x0, x1)):
            v = row[x * 2]
            out[i * 3:i * 3 + 3] = (v, v, v)
    elif color_type == 3:
        for i, x in enumerate(range(x0, x1)):
            base = row[x] * 3
            out[i * 3:i * 3 + 3] = palette[base:base + 3]
    else:
        raise ValueError(f"unsupported PNG color type: {color_type}")
    return bytes(out)


def _decode_png_boxes(png_bytes, boxes):
    """Return ((img_w, img_h), [(box_w, box_h, rgb_bytes), ...]) for clamped pixel boxes."""
    if not isinstance(png_bytes, (bytes, bytearray)) or not png_bytes.startswith(PNG_SIGNATURE):
        raise ValueError("invalid PNG screenshot data")
    try:
        from PIL import Image  # optional fast path
    except ImportError:
        Image = None
    if Image is not None:
        with Image.open(io.BytesIO(png_bytes)) as img:
            width, height = img.size
            rgb = img.convert("RGB")
            crops = []
            for x0, y0, x1, y1 in boxes:
                cx0, cy0 = max(0, min(width, x0)), max(0, min(height, y0))
                cx1, cy1 = max(cx0, min(width, x1)), max(cy0, min(height, y1))
                crops.append((cx1 - cx0, cy1 - cy0, rgb.crop((cx0, cy0, cx1, cy1)).tobytes() if cx1 > cx0 and cy1 > cy0 else b""))
            return (width, height), crops

    pos = len(PNG_SIGNATURE)
    width = height = bit_depth = color_type = interlace = None
    palette = b""
    idat = bytearray()
    while pos + 8 <= len(png_bytes):
        length, kind = struct.unpack(">I4s", png_bytes[pos:pos + 8])
        data = png_bytes[pos + 8:pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            width, height, bit_depth, color_type, comp, flt, interlace = struct.unpack(">IIBBBBB", data)
            if bit_depth != 8 or comp != 0 or flt != 0 or interlace != 0:
                raise ValueError(f"unsupported PNG format: depth={bit_depth} interlace={interlace}")
        elif kind == b"PLTE":
            palette = data
        elif kind == b"IDAT":
            idat.extend(data)
        elif kind == b"IEND":
            break
    if width is None or height is None:
        raise ValueError("PNG missing IHDR")
    bpp = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color_type)
    if bpp is None:
        raise ValueError(f"unsupported PNG color type: {color_type}")
    clamped = []
    for x0, y0, x1, y1 in boxes:
        cx0, cy0 = max(0, min(width, x0)), max(0, min(height, y0))
        cx1, cy1 = max(cx0, min(width, x1)), max(cy0, min(height, y1))
        clamped.append((cx0, cy0, cx1, cy1))
    max_y = max((cy1 for _, _, _, cy1 in clamped), default=0)
    buffers = [bytearray() for _ in clamped]
    if max_y > 0:
        stride = width * bpp
        raw_stream = zlib.decompress(bytes(idat))
        prev = bytearray(stride)
        offset = 0
        for y in range(max_y):
            ftype = raw_stream[offset]
            scanline = raw_stream[offset + 1:offset + 1 + stride]
            offset += 1 + stride
            row = _unfilter_scanline(ftype, scanline, prev, bpp)
            prev = row
            for idx, (cx0, cy0, cx1, cy1) in enumerate(clamped):
                if cy0 <= y < cy1 and cx1 > cx0:
                    buffers[idx].extend(_row_slice_rgb(row, color_type, palette, cx0, cx1))
    crops = [(cx1 - cx0, cy1 - cy0, bytes(buf)) for (cx0, cy0, cx1, cy1), buf in zip(clamped, buffers)]
    return (width, height), crops


def _median_channel(values):
    ordered = sorted(values)
    return ordered[len(ordered) // 2]


def _measure_box_ink(box_w, box_h, rgb_bytes, *, bg_threshold=28):
    """Estimate background RGB from box edges and measure vertical ink span in pixels."""
    if box_w <= 0 or box_h <= 0 or len(rgb_bytes) < box_w * box_h * 3:
        return {"backgroundRgb": [0, 0, 0], "inkHeightPx": 0, "inkBoundsPx": None}
    rs, gs, bs = [], [], []
    for x in range(box_w):
        for y in (0, box_h - 1):
            idx = (y * box_w + x) * 3
            rs.append(rgb_bytes[idx])
            gs.append(rgb_bytes[idx + 1])
            bs.append(rgb_bytes[idx + 2])
    for y in range(1, box_h - 1):
        for x in (0, box_w - 1):
            idx = (y * box_w + x) * 3
            rs.append(rgb_bytes[idx])
            gs.append(rgb_bytes[idx + 1])
            bs.append(rgb_bytes[idx + 2])
    bg_r, bg_g, bg_b = _median_channel(rs), _median_channel(gs), _median_channel(bs)
    top = bottom = None
    row_bytes = box_w * 3
    for y in range(box_h):
        base = y * row_bytes
        for x in range(box_w):
            idx = base + x * 3
            if (abs(rgb_bytes[idx] - bg_r) >= bg_threshold
                    or abs(rgb_bytes[idx + 1] - bg_g) >= bg_threshold
                    or abs(rgb_bytes[idx + 2] - bg_b) >= bg_threshold):
                if top is None:
                    top = y
                bottom = y
                break
    ink_px = (bottom - top + 1) if top is not None else 0
    return {
        "backgroundRgb": [bg_r, bg_g, bg_b],
        "inkHeightPx": ink_px,
        "inkBoundsPx": {"top": top, "bottom": bottom} if top is not None else None,
    }


def _resolve_density(driver, coord_scale, *, platform=None, density=None):
    if density is not None:
        if type(density) not in (int, float) or not math.isfinite(density) or density <= 0:
            raise ValueError("density must be a finite positive number")
        return float(density)
    caps = getattr(driver, "capabilities", None) or {}
    plat = (platform or str(caps.get("platformName") or "")).lower()
    if plat == "ios":
        return float(coord_scale)
    pixel_ratio = caps.get("pixelRatio") or caps.get("appium:pixelRatio")
    if isinstance(pixel_ratio, (int, float)) and math.isfinite(pixel_ratio) and pixel_ratio > 0:
        return float(pixel_ratio)
    dpi = caps.get("deviceScreenDensity") or caps.get("appium:deviceScreenDensity")
    if isinstance(dpi, (int, float)) and math.isfinite(dpi) and dpi > 0:
        return round(float(dpi) / 160.0, 4)
    getter = getattr(driver, "get_display_density", None)
    if callable(getter):
        try:
            dpi = getter()
            if isinstance(dpi, (int, float)) and math.isfinite(dpi) and dpi > 0:
                return round(float(dpi) / 160.0, 4)
        except Exception:
            pass
    udid = caps.get("udid") or caps.get("appium:udid")
    if plat == "android" and isinstance(udid, str) and udid.strip():
        try:
            out = subprocess.check_output(
                ["adb", "-s", udid, "shell", "wm", "density"], text=True, timeout=5,
            )
            match = re.search(r"Override density:\s*(\d+)", out) or re.search(r"Physical density:\s*(\d+)", out)
            if match:
                return round(int(match.group(1)) / 160.0, 4)
        except (subprocess.SubprocessError, OSError):
            pass
    return float(coord_scale)


def _normalize_typography_fields(fields):
    if isinstance(fields, dict):
        return [fields]
    if (isinstance(fields, tuple) and len(fields) in (3, 4)
            and isinstance(fields[0], str) and type(fields[2]) in (int, float)):
        item = {"field": fields[0], "element": fields[1], "expectedDp": fields[2]}
        if len(fields) == 4:
            item["expectedLineHeightDp"] = fields[3]
        return [item]
    items = []
    for entry in fields:
        if isinstance(entry, dict):
            items.append(entry)
        elif isinstance(entry, (tuple, list)) and len(entry) in (3, 4):
            item = {"field": entry[0], "element": entry[1], "expectedDp": entry[2]}
            if len(entry) == 4:
                item["expectedLineHeightDp"] = entry[3]
            items.append(item)
        else:
            raise ValueError("each typography field must be (field, element, expected_dp) or a spec dict")
    if not items:
        raise ValueError("fields cannot be empty")
    return items


def _write_bytes_atomic(path, content):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    with os.fdopen(fd, "wb") as stream:
        stream.write(content)
    os.replace(tmp, path)


def measure_typography(driver, fields, *, evidence_dir=None, platform=None, density=None,
                       tolerance_dp=1.0, bg_threshold=28, ink_scale=None,
                       filename="typography.json", screenshot_name="typography.png"):
    """Measure element line height, screenshot ink height and estimated font size (dp/pt) for one or more fields.

    fields: (field_name, element_or_locator_or_rect, expected_dp[, expected_line_height_dp]), a spec dict,
    or a sequence of them. When evidence_dir is provided, saves the screenshot and JSON report there.
    """
    if type(tolerance_dp) not in (int, float) or not math.isfinite(tolerance_dp) or tolerance_dp < 0:
        raise ValueError("tolerance_dp must be finite and nonnegative")
    specs = _normalize_typography_fields(fields)
    resolved = []
    for spec in specs:
        field_name = spec.get("field")
        expected_dp = spec.get("expectedDp")
        if not isinstance(field_name, str) or not field_name.strip():
            raise ValueError("field name must be non-empty text")
        if type(expected_dp) not in (int, float) or not math.isfinite(expected_dp) or expected_dp <= 0:
            raise ValueError(f"{field_name}: expectedDp must be a finite positive number")
        target = spec.get("element")
        if target is None and "locator" in spec:
            target = locate(driver, spec["locator"])
        elif isinstance(target, dict) and set(target) <= {name for name, _ in STRATEGIES}:
            target = locate(driver, target)
        elif target is None and "rect" in spec:
            target = spec["rect"]
        rect = _rect(target)
        sample_text = spec.get("text")
        if sample_text is None and not isinstance(target, dict):
            try:
                sample_text = getattr(target, "text", None)
            except Exception:
                sample_text = None
        resolved.append((field_name.strip(), spec, rect, sample_text))

    png_bytes = driver.get_screenshot_as_png()
    window = driver.get_window_rect()
    win_w = window["width"] if isinstance(window, dict) and window.get("width") else 0

    # First pass needs image width to map element rect coords to screenshot pixels; read IHDR fast.
    if not isinstance(png_bytes, (bytes, bytearray)) or len(png_bytes) < 24 or not png_bytes.startswith(PNG_SIGNATURE):
        raise ValueError("invalid PNG screenshot data")
    img_w, img_h = struct.unpack(">II", png_bytes[16:24])
    coord_scale = round(img_w / win_w, 4) if win_w > 0 else 1.0
    px_per_dp = _resolve_density(driver, coord_scale, platform=platform, density=density)

    boxes = []
    for _, _, rect, _ in resolved:
        x0 = int(round(rect["x"] * coord_scale))
        y0 = int(round(rect["y"] * coord_scale))
        x1 = int(round((rect["x"] + rect["width"]) * coord_scale))
        y1 = int(round((rect["y"] + rect["height"]) * coord_scale))
        boxes.append((x0, y0, x1, y1))

    (decoded_w, decoded_h), crops = _decode_png_boxes(png_bytes, boxes)
    measurements = []
    for (field_name, spec, rect, sample_text), (box_w, box_h, rgb_bytes) in zip(resolved, crops):
        expected_dp = float(spec["expectedDp"])
        field_tol = float(spec.get("toleranceDp", tolerance_dp))
        expected_lh = spec.get("expectedLineHeightDp")
        if expected_lh is not None and (type(expected_lh) not in (int, float)
                                        or not math.isfinite(expected_lh) or expected_lh <= 0):
            raise ValueError(f"{field_name}: expectedLineHeightDp must be a finite positive number")
        scale_override = spec.get("inkScale", ink_scale)
        if scale_override is not None:
            if type(scale_override) not in (int, float) or not math.isfinite(scale_override) or scale_override <= 0:
                raise ValueError(f"{field_name}: inkScale must be a finite positive number")
            ratio = float(scale_override)
        elif isinstance(sample_text, str) and sample_text.strip() and not CJK_RE.search(sample_text):
            ratio = DEFAULT_ASCII_INK_SCALE
        else:
            ratio = DEFAULT_CJK_INK_SCALE
        ink = _measure_box_ink(box_w, box_h, rgb_bytes, bg_threshold=bg_threshold)
        box_height_px = round(rect["height"] * coord_scale, 2)
        line_height_dp = round(box_height_px / px_per_dp, 2)
        ink_height_px = ink["inkHeightPx"]
        ink_height_dp = round(ink_height_px / px_per_dp, 2)
        estimated_font_dp = round(ink_height_dp / ratio, 2) if ink_height_px > 0 else 0.0
        ink_pass = ink_height_px > 0 and abs(estimated_font_dp - expected_dp) <= field_tol
        if expected_lh is not None:
            line_height_pass = abs(line_height_dp - float(expected_lh)) <= field_tol
        else:
            line_height_pass = (expected_dp - field_tol) <= line_height_dp <= (expected_dp * 1.85 + field_tol)
        measurements.append({
            "field": field_name,
            "expectedDp": expected_dp,
            "toleranceDp": field_tol,
            "expectedLineHeightDp": float(expected_lh) if expected_lh is not None else None,
            "rect": rect,
            "boxHeightPx": box_height_px,
            "lineHeightDp": line_height_dp,
            "inkHeightPx": ink_height_px,
            "inkHeightDp": ink_height_dp,
            "inkBoundsPx": ink["inkBoundsPx"],
            "inkScale": ratio,
            "estimatedFontDp": estimated_font_dp,
            "fontDeltaDp": round(estimated_font_dp - expected_dp, 2),
            "backgroundRgb": ink["backgroundRgb"],
            "inkPass": ink_pass,
            "lineHeightPass": line_height_pass,
            "passed": ink_pass and line_height_pass,
        })

    result = {
        "schemaVersion": 1,
        "density": px_per_dp,
        "coordScale": coord_scale,
        "imageSize": {"width": decoded_w, "height": decoded_h},
        "passed": all(m["passed"] for m in measurements),
        "measurements": measurements,
    }
    if evidence_dir is not None:
        ev_dir = Path(evidence_dir)
        shot_path = ev_dir / screenshot_name
        json_path = ev_dir / filename
        _write_bytes_atomic(shot_path, bytes(png_bytes))
        result["screenshot"] = str(shot_path)
        result["evidenceFile"] = str(json_path)
        _write_bytes_atomic(json_path, (json.dumps(result, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    return result


def edge_inputs(base, max_length):
    """Generic boundary values for a text field whose maximum length is max_length."""
    filler = (base * (max_length // max(len(base), 1) + 2))[:max_length + 1]
    return {
        "empty": "",
        "spaces": "   ",
        "padded": f"  {base}  ",
        "newline": f"{base}\n{base}",
        "at_max": filler[:max_length],
        "over_max": filler,
        "special": f"{base}<>&'\"%_\\😀",
    }


def type_text(element, text):
    element.clear()
    element.send_keys(text)


def wda_bundle_id(target):
    """Return the installed WebDriverAgent runner bundle ID for an iOS target."""
    prebuilt = target.get("prebuiltWDABundleId")
    if prebuilt:
        return prebuilt
    updated = target.get("updatedWDABundleId")
    if updated:
        return updated if updated.endswith(".xctrunner") else f"{updated}.xctrunner"
    return DEFAULT_WDA_BUNDLE_ID


def _ios_wda_bundle_id(driver, explicit=None):
    if explicit:
        return explicit
    attached = getattr(driver, "_argus_wda_bundle_id", None)
    if attached:
        return attached
    caps = getattr(driver, "capabilities", None) or {}
    updated = caps.get("updatedWDABundleId") or caps.get("appium:updatedWDABundleId")
    if updated:
        return updated if updated.endswith(".xctrunner") else f"{updated}.xctrunner"
    return DEFAULT_WDA_BUNDLE_ID


def _foreground_wda(driver, wda_bundle, udid):
    """Bring WDA to foreground on iOS physical devices so pasted allows UIPasteboard writes.

    XCTest's activateApplicationWithBundleId: hangs when WDA self-activates on iOS 17+/26+,
    so prefer host-side go-ios / devicectl launch (which foregrounds the running WDA process
    without terminating it) and fall back to activate_app only when neither host CLI exists.
    """
    commands = []
    if udid:
        ios_bin = shutil.which("ios")
        if ios_bin:
            commands.append([ios_bin, "launch", wda_bundle, f"--udid={udid}"])
        xcrun_bin = shutil.which("xcrun")
        if xcrun_bin:
            commands.append([xcrun_bin, "devicectl", "device", "process", "launch", "--device", udid, wda_bundle])
    if not commands:
        driver.activate_app(wda_bundle)
        return
    errors = []
    for command in commands:
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=15)
        except (subprocess.SubprocessError, OSError) as error:
            errors.append(f"{command[0]}: {error}")
            continue
        if result.returncode == 0:
            return
        detail = (result.stderr or result.stdout or "").strip()
        errors.append(f"{command[0]} (exit {result.returncode}): {detail[:200]}")
    raise RuntimeError(f"failed to foreground WDA {wda_bundle}: " + "; ".join(errors))


def set_clipboard(driver, text, platform, *, wda_bundle_id=None):
    """Write text to the device clipboard; on iOS real devices, foreground WDA so pasted accepts it."""
    if platform == "android" or getattr(driver, "_argus_target_virtual", False):
        driver.set_clipboard_text(text)
        return
    caps = getattr(driver, "capabilities", None) or {}
    udid = caps.get("udid") or caps.get("appium:udid")
    app_id = caps.get("bundleId") or caps.get("appium:bundleId")
    if not app_id:
        fg = foreground_app(driver, "ios")
        app_id = fg["actual"] if fg else None
    wda_bundle = _ios_wda_bundle_id(driver, wda_bundle_id)
    _foreground_wda(driver, wda_bundle, udid)
    try:
        def write_and_verify():
            driver.set_clipboard_text(text)
            return driver.get_clipboard_text() == text

        try:
            wait_until(
                write_and_verify,
                timeout=3.0,
                interval=0.15,
                message=f"iOS clipboard write failed for WDA {wda_bundle}: pasteboard did not retain text",
            )
        except TimeoutError as error:
            raise RuntimeError(str(error)) from error
    finally:
        if app_id and app_id != wda_bundle:
            driver.activate_app(app_id)


def _find_paste_button(driver):
    for label in PASTE_LABELS:
        found = driver.find_elements("accessibility id", label)
        if found:
            return found[0]
    return None


def paste(driver, element, text, platform, *, wda_bundle_id=None):
    """Put text on the device clipboard and paste it through the system paste action."""
    set_clipboard(driver, text, platform, wda_bundle_id=wda_bundle_id)
    element.click()
    if platform == "android":
        driver.press_keycode(279)  # KEYCODE_PASTE
        return
    driver.execute_script("mobile: touchAndHold", {"elementId": element.id, "duration": 1.0})
    try:
        button = wait_until(lambda: _find_paste_button(driver), timeout=2.0, interval=0.2)
    except TimeoutError as error:
        raise LookupError("system paste menu not found") from error
    button.click()


def select_option(driver, opener, option, timeout=10.0):
    """Open a single-select control and choose the option; callers assert the echoed value."""
    locate(driver, opener, timeout).click()
    locate(driver, option, timeout).click()


def collect_list(read_visible, advance, key, mode="scroll", settle_rounds=2, max_rounds=500):
    """Collect a long list while scrolling (mode="scroll") or paging (mode="pages").

    read_visible() returns the items currently rendered; key(item) returns the business ID used for
    de-duplication, so recycled cells are keyed by content rather than element handles. advance()
    scrolls or turns the page and returns False when it cannot move. In scroll mode, overlap with the
    previous viewport is expected; an ID that returns after scrolling away, or repeats inside one
    viewport, is a duplicate. In pages mode every repeat across pages is a duplicate.
    """
    seen, duplicates, previous, idle = {}, [], set(), 0
    for rounds in range(1, max_rounds + 1):
        current = []
        new = 0
        for item in read_visible():
            item_key = key(item)
            if item_key in current or (item_key in seen and (mode == "pages" or item_key not in previous)):
                if item_key not in duplicates:
                    duplicates.append(item_key)
            if item_key in current:
                continue
            current.append(item_key)
            if item_key not in seen:
                seen[item_key] = item
                new += 1
        previous = set(current)
        if mode == "scroll":
            idle = 0 if new else idle + 1
            if idle >= settle_rounds:
                return {"items": list(seen.values()), "duplicates": duplicates, "reachedEnd": True, "rounds": rounds}
        if advance() is False:
            return {"items": list(seen.values()), "duplicates": duplicates, "reachedEnd": True, "rounds": rounds}
    return {"items": list(seen.values()), "duplicates": duplicates, "reachedEnd": False, "rounds": max_rounds}


def swipe_up(driver, fraction=0.6):
    """Scroll the main content by a fraction of the screen height."""
    size = driver.get_window_size()
    x, top, bottom = size["width"] // 2, int(size["height"] * 0.2), int(size["height"] * (0.2 + fraction))
    driver.swipe(x, bottom, x, top, 400)
    return True


def build_caps(target, auto_permissions=True, new_command_timeout=300, command_timeout_ms=20000):
    """Appium capabilities for one configured target; the app is launched, never (re)installed here.

    command_timeout_ms bounds every command the Appium server forwards to the device, so a hung
    page source or idle wait fails fast instead of blocking the session for minutes. Android skips
    UiAutomator idle waits (animated apps never go idle; locate() polls instead) and matches the id
    strategy against the literal resource-id, which is what React Native testID produces.
    """
    caps = {"appium:udid": target["deviceId"], "appium:noReset": True, "appium:fullReset": False,
            "appium:newCommandTimeout": new_command_timeout}
    if target["platform"] == "android":
        caps.update({"platformName": "Android", "appium:automationName": "UiAutomator2",
                     "appium:appPackage": target["appId"], "appium:autoGrantPermissions": auto_permissions,
                     "appium:uiautomator2ServerReadTimeout": command_timeout_ms,
                     "appium:settings": {"waitForIdleTimeout": 0, "disableIdLocatorAutocompletion": True}})
        keys = ("systemPort", "chromedriverPort", "mjpegServerPort")
    else:
        caps.update({"platformName": "iOS", "appium:automationName": "XCUITest",
                     "appium:bundleId": target["appId"], "appium:autoAcceptAlerts": auto_permissions,
                     "appium:wdaConnectionTimeout": command_timeout_ms})
        if target.get("prebuiltWDABundleId"):
            caps["appium:webDriverAgentUrl"] = f"http://127.0.0.1:{target['wdaLocalPort']}"
            keys = ("mjpegServerPort",)
        else:
            keys = ("wdaLocalPort", "derivedDataPath", "mjpegServerPort")
            if not target.get("virtualDevice"):
                keys += ("xcodeOrgId", "xcodeSigningId", "updatedWDABundleId")
    caps.update({"appium:" + k: target[k] for k in keys if target.get(k) not in (None, "")})
    return caps


def _keep_server_awake(command, stop):
    # ColorOS 会在数秒内再次冻结一直留在后台的 instrumentation。
    while not stop.is_set():
        try:
            subprocess.run([*command, "start"], check=True, timeout=5)
            stop.wait(2)
        finally:
            subprocess.run([*command, "stop"], check=True, timeout=5)
        stop.wait(1)


def _suppress_heads_up(shell, cleanup):
    """Temporarily disable Android heads-up notification banners during a session and restore on exit."""
    try:
        previous = subprocess.check_output(
            [*shell, "settings", "get", "global", "heads_up_notifications_enabled"],
            text=True, timeout=5,
        ).strip()
        if previous == "0":
            return
        subprocess.run(
            [*shell, "settings", "put", "global", "heads_up_notifications_enabled", "0"],
            check=True, timeout=5, capture_output=True,
        )
    except (subprocess.SubprocessError, OSError):
        return

    def restore():
        cmd = ([*shell, "settings", "delete", "global", "heads_up_notifications_enabled"]
               if previous in ("", "null")
               else [*shell, "settings", "put", "global", "heads_up_notifications_enabled", previous])
        try:
            subprocess.run(cmd, timeout=5, capture_output=True)
        except (subprocess.SubprocessError, OSError):
            pass

    cleanup.callback(restore)


@contextmanager
def open_session(server_url, caps):
    from appium import webdriver
    from appium.options.common import AppiumOptions

    with ExitStack() as cleanup:
        driver = webdriver.Remote(server_url, options=AppiumOptions().load_capabilities(caps))
        try:
            if caps["platformName"] == "Android":
                shell = ["adb", "-s", caps["appium:udid"], "shell"]

                def read(*args):
                    return subprocess.check_output([*shell, *args], text=True, timeout=5).strip()

                _suppress_heads_up(shell, cleanup)
                if (read("getprop", "sys.hans.enable") == "true"
                        and "set-foreground-service-delegate" in read("am", "help")):
                    user = read("am", "get-current-user")
                    command = [*shell, "am", "set-foreground-service-delegate", "--user", user,
                               "io.appium.uiautomator2.server"]
                    stop = Event()
                    pool = cleanup.enter_context(ThreadPoolExecutor(max_workers=1))
                    worker = pool.submit(_keep_server_awake, command, stop)
                    cleanup.callback(worker.result)
                    cleanup.callback(stop.set)
                app_id = caps["appium:appPackage"]
                if driver.current_package != app_id:
                    driver.activate_app(app_id)
                    deadline = time.monotonic() + 10
                    while driver.current_package != app_id:
                        if time.monotonic() >= deadline:
                            raise RuntimeError(f"目标应用未进入前台: {app_id}")
                        time.sleep(0.25)
            yield driver
        finally:
            driver.quit()


def to_background(driver, seconds):
    """Send the app to background for seconds, then return to foreground."""
    driver.background_app(seconds)


def restart(driver, app_id):
    """Kill the app process and relaunch it, keeping app data."""
    driver.terminate_app(app_id)
    driver.activate_app(app_id)


def open_deeplink(driver, url, app_id, platform):
    args = {"url": url, "package": app_id} if platform == "android" else {"url": url, "bundleId": app_id}
    driver.execute_script("mobile: deepLink", args)


def answer_permission(driver, platform, accept=True, timeout=5.0):
    """Answer a system permission dialog explicitly; returns False when no dialog appeared."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if platform == "ios":
            try:
                driver.execute_script("mobile: alert", {"action": "accept" if accept else "dismiss"})
                return True
            except Exception:  # no alert yet; the driver raises NoSuchAlert
                pass
        else:
            for resource_id in ANDROID_PERMISSION_BUTTONS[accept]:
                found = driver.find_elements("id", resource_id)
                if found:
                    found[0].click()
                    return True
        time.sleep(0.3)
    return False


def read_toast(driver, timeout=3.0):
    """Return toast text when the platform exposes it as a node, else None (then use a screenshot)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = driver.find_elements("xpath", "//android.widget.Toast")
        if found:
            return found[0].text
        time.sleep(0.2)
    return None


def foreground_app(driver, platform, expected=None, page_source=None):
    """Return active app identity on failure so foreground hijacks (e.g. notification -> browser) are explicit."""
    caps = getattr(driver, "capabilities", None) or {}
    if expected is None:
        keys = ("appPackage", "appium:appPackage") if platform == "android" else ("bundleId", "appium:bundleId")
        expected = next((caps.get(k) for k in keys if caps.get(k)), None)
    actual = None
    if platform == "android":
        try:
            actual = getattr(driver, "current_package", None)
        except Exception:
            actual = None
        if not isinstance(actual, str) or not actual.strip():
            xml = page_source
            if xml is None:
                try:
                    xml = driver.page_source
                except Exception:
                    xml = None
            match = re.search(r'\bpackage="([^"]+)"', xml or "")
            actual = match.group(1) if match else None
    elif platform == "ios":
        try:
            info = driver.execute_script("mobile: activeAppInfo")
            if isinstance(info, dict):
                actual = info.get("bundleId")
        except Exception:
            actual = None
    if not isinstance(actual, str) or not actual.strip():
        return None
    actual = actual.strip()
    result = {"actual": actual}
    if expected:
        result.update(expected=expected, matches=actual == expected)
    return result


def save_failure_evidence(driver, directory, platform):
    """Screenshot, page source and device log for a failed attempt; returns run-relative names."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    saved = {}
    for name, action in (("screenshot.png", lambda p: driver.get_screenshot_as_file(str(p))),
                         ("page-source.xml", lambda p: p.write_text(driver.page_source, encoding="utf-8")),
                         ("device.log", lambda p: p.write_text(device_log(driver, platform), encoding="utf-8"))):
        try:
            action(directory / name)
            saved[name.split(".")[0]] = str(directory / name)
        except Exception as error:  # keep collecting the remaining evidence
            saved[name.split(".")[0] + "Error"] = type(error).__name__
    return saved


def device_log(driver, platform):
    entries = driver.get_log("logcat" if platform == "android" else "syslog")
    return "\n".join(str(entry.get("message", entry)) for entry in entries)
