"""端测前的本机查库与造数确认页：人员核对需 SQL 核验的用例并确认造数计划，保存即授权其中的跨端造数。"""
from __future__ import annotations

import argparse
import hmac
import json
import os
import secrets
import sys
import threading
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from common import digest, file_hash, run_layout, safe_path, write_json_atomic
from case_contract import DB_CHECKS, DB_REVIEW, load_cases
from ensure_run import blank_fields, mobile_fields, private_file, web_fields
from lifecycle import approved_cases
from phase_gate import db_check_gaps, load_db_checks, read_json

PAGE = Path(__file__).resolve().with_name("db_review_page.html")


PRIVATE_CHECKS = {
    "mysql": ("mysql-private.json", lambda data: blank_fields(data, ["host", "database", "username", "password"])),
    "web": ("web-private.json", web_fields),
    "mobile": ("mobile-private.json", mobile_fields),
}


def private_status(run: Path, kind: str) -> str:
    """只看项目私有文件是否填全，不连接：FILLED / NOT_CONFIGURED / INCOMPLETE / UNREADABLE。"""
    project_dir = ((read_json(run_layout.path(run, "config")) or {}).get("sources") or {}).get("projectDir")
    if not project_dir:
        return "NOT_CONFIGURED"
    name, check = PRIVATE_CHECKS[kind]
    return private_file(Path(project_dir), name, False, create_templates=False, check=check)["status"]


def mysql_status(run: Path) -> str:
    return private_status(run, "mysql")


def cross_items(run: Path, checks: dict) -> list[dict]:
    """造数计划里由被测端以外的一端走真实流程造的数据，即本次确认授权的跨端造数。"""
    tested = set((read_json(run / "manifest.json") or {}).get("platforms") or ["web"])
    return [{"caseId": cid, "index": item["index"], "platform": item["platform"]}
            for cid, entry in checks.items() for item in entry.get("data") or []
            if item.get("via") in ("ui", "api") and item.get("platform") not in tested]


def cross_config(run: Path, checks: dict) -> dict[str, str]:
    return {p: private_status(run, p) for p in sorted({i["platform"] for i in cross_items(run, checks)})}


def review_state(run: Path, cases: list[dict]) -> dict:
    checks = load_db_checks(run)
    rows = [{"caseId": case["caseId"], "title": case["title"], "group": case["group"],
             "expected": [a["expected"] for a in case["assertions"]],
             "preconditions": case.get("fixtures") or [], "data": checks[case["caseId"]].get("data") or [],
             "level": checks[case["caseId"]]["level"], "reason": checks[case["caseId"]]["reason"]}
            for case in cases]
    return {"feature": load_cases(run).get("feature") or "", "cases": rows, "mysql": mysql_status(run),
            "crossConfig": cross_config(run, checks)}


def _notes(value, label: str) -> dict[str, str]:
    if not isinstance(value, dict):
        raise ValueError(f"{label} 格式错误")
    notes = {str(cid): str(note or "").strip() for cid, note in value.items()}
    blank = [cid for cid, note in notes.items() if not note]
    if blank:
        raise ValueError(f"{label}须填写原因：{'、'.join(blank)}")
    return notes


def apply_review(run: Path, cases: list[dict], body: dict) -> dict:
    """人工取消项改为 na、补充项改为 required，写回清单与绑定已批准用例的确认回执。"""
    checks = load_db_checks(run)
    ids = [case["caseId"] for case in cases]
    required = {cid for cid in ids if checks[cid]["level"] == "required"}
    removed = _notes(body.get("removed") or {}, "取消勾选的用例")
    added = _notes(body.get("added") or {}, "补充的用例")
    if set(removed) - required:
        raise ValueError(f"不在需查库清单中：{'、'.join(sorted(set(removed) - required))}")
    if set(added) - (set(ids) - required):
        raise ValueError(f"不能作为补充项：{'、'.join(sorted(set(added) - (set(ids) - required)))}")
    for cid, note in removed.items():
        checks[cid] = {**checks[cid], "level": "na", "reason": "人工确认无需查库：" + note}
    for cid, note in added.items():
        checks[cid] = {**checks[cid], "level": "required", "reason": "人工补充：" + note}
    write_json_atomic(safe_path(run, DB_CHECKS), {"schemaVersion": 1, "checks": checks})
    write_json_atomic(safe_path(run, DB_REVIEW), {
        "schemaVersion": 1, "actorType": "human", "mode": "web-form",
        "reviewedAt": datetime.now(timezone.utc).isoformat(), "casesHash": digest(cases),
        "checksHash": file_hash(safe_path(run, DB_CHECKS)), "removed": removed, "added": added,
        "dataAuthorized": cross_items(run, checks)})
    final = sorted(cid for cid in ids if checks[cid]["level"] == "required")
    return {"schemaVersion": 1, "status": "SAVED", "required": final,
            "removed": sorted(removed), "added": sorted(added), "mysql": mysql_status(run) if final else "N/A",
            "dataAuthorized": cross_items(run, checks), "crossConfig": cross_config(run, checks)}


class ReviewApp:
    """一次性本机页面路由：只认本轮 token，POST 额外校验 Origin。"""

    def __init__(self, run: Path, cases: list[dict]):
        self.run = run
        self.cases = cases
        self.port = 0
        self.token = secrets.token_urlsafe(32)
        self.done = threading.Event()
        self.receipt: dict | None = None

    def _json(self, code: int, data: dict) -> tuple[int, str, bytes, bool]:
        return code, "application/json; charset=utf-8", json.dumps(data, ensure_ascii=False).encode("utf-8"), False

    def _authorized(self, path: str, headers: dict, post: bool) -> bool:
        lower = {k.lower(): v for k, v in headers.items()}
        token = lower.get("x-argus-token") or (parse_qs(urlsplit(path).query).get("token") or [""])[0]
        if not token or not hmac.compare_digest(token, self.token):
            return False
        return not post or lower.get("origin", "") in ("", f"http://127.0.0.1:{self.port}")

    def handle(self, method: str, path: str, headers: dict, body: bytes = b"") -> tuple[int, str, bytes, bool]:
        route = urlsplit(path).path
        if not self._authorized(path, headers, method == "POST"):
            return self._json(403, {"error": "forbidden"})
        if method == "GET" and route in ("/", "/index.html"):
            return 200, "text/html; charset=utf-8", PAGE.read_bytes(), False
        if method == "GET" and route == "/api/state":
            return self._json(200, review_state(self.run, self.cases))
        if method != "POST":
            return self._json(404, {"error": "not found"})
        if route == "/api/cancel":
            self.receipt = {"schemaVersion": 1, "status": "CANCELLED"}
        elif route == "/api/save":
            try:
                self.receipt = apply_review(self.run, self.cases, json.loads(body.decode("utf-8") or "{}"))
            except ValueError as exc:
                return self._json(400, {"error": str(exc)})
        else:
            return self._json(404, {"error": "not found"})
        self.done.set()
        return (*self._json(200, self.receipt)[:3], True)


def serve(run: Path, cases: list[dict], port: int, timeout: int, open_browser: bool) -> tuple[int, dict]:
    app = ReviewApp(run, cases)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def _dispatch(self, method: str):
            length = int(self.headers.get("Content-Length") or "0") if method == "POST" else 0
            code, ctype, out, stop = app.handle(method, self.path, dict(self.headers.items()),
                                                self.rfile.read(min(length, 1024 * 1024)) if length else b"")
            self.send_response(code)
            for key, value in (("Content-Type", ctype), ("Content-Length", str(len(out))),
                               ("Cache-Control", "no-store"), ("X-Frame-Options", "DENY")):
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(out)
            if stop:
                threading.Thread(target=self.server.shutdown, daemon=True).start()

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    app.port = server.server_port
    url = f"http://127.0.0.1:{app.port}/?token={app.token}"
    print(f"查库与造数确认页已启动（仅限本机访问）：{url}", file=sys.stderr, flush=True)
    if open_browser and (sys.platform in ("darwin", "win32") or os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        webbrowser.open(url)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    finished = app.done.wait(timeout=timeout)
    if not finished:
        server.shutdown()
    thread.join(timeout=2)
    server.server_close()
    receipt = app.receipt or {"schemaVersion": 1, "status": "TIMEOUT"}
    return (0 if receipt["status"] == "SAVED" else 1), receipt


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--timeout", type=int, default=1800, help="等待人员保存的秒数")
    parser.add_argument("--no-open", action="store_true", help="只打印地址，不自动打开浏览器")
    args = parser.parse_args(argv)
    run = args.run.resolve()
    try:
        cases = approved_cases(run, read_json(run / "manifest.json") or {})
        gaps = db_check_gaps(cases, load_db_checks(run))
    except (ValueError, KeyError, TypeError, OSError) as exc:
        cases, gaps = [], ["用例未批准，不能确认查库与造数清单：" + str(exc)]
    if gaps:
        print(json.dumps({"schemaVersion": 1, "status": "BLOCKED", "gaps": gaps}, ensure_ascii=False, indent=2))
        return 2
    code, receipt = serve(run, cases, args.port, args.timeout, not args.no_open)
    print(json.dumps(receipt, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())
