#!/usr/bin/env python3
"""Pure-stdlib Argus local configurator: one-shot localhost Web Form (default) with CLI Wizard fallback."""
import argparse
import fcntl
import getpass
import hmac
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import webbrowser
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_schema import ConfigError
from ensure_run import STAGES, build_config_ui, private_files
from workspace import HOSTS, configure, workspace_paths

PAGE_FILE = Path(__file__).resolve().with_name("config_ui_page.html")


def is_url(value):
    if not isinstance(value, str):
        return False
    try:
        parsed = urlsplit(value)
        return parsed.scheme in {"https", "http"} and bool(parsed.hostname) and not parsed.username and not parsed.password
    except ValueError:
        return False


def _write_private_atomic(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with path.with_suffix(".lock").open("a") as lock:
        os.chmod(lock.name, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)
        fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        tmp_path = Path(tmp)
        try:
            os.chmod(tmp_path, 0o600)
            with os.fdopen(fd, "w") as stream:
                stream.write(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            tmp_path.replace(path)
            os.chmod(path, 0o600)
        finally:
            tmp_path.unlink(missing_ok=True)


def _read_private_raw(path: Path) -> tuple[bool, dict]:
    if not path.is_file():
        return False, {}
    try:
        data = json.loads(path.read_text())
        return True, data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return True, {}


def _account_rows(data: dict) -> list[tuple[str, str, list, dict]]:
    """私有文件里的账号逐个展开：(role, tenant, ref, entry)；ref 是账号在文件里的位置，保存时据此找回原密码。"""
    rows = []
    accounts = data.get("accounts") if isinstance(data.get("accounts"), dict) else {}
    for role, entry in accounts.items():
        if isinstance(entry, dict):
            rows.append((str(role), str(entry.get("tenant") or ""), ["accounts", role], entry))
    pools = data.get("accountPools") if isinstance(data.get("accountPools"), dict) else {}
    for role, tenants in pools.items():
        for tenant, entries in (tenants.items() if isinstance(tenants, dict) else ()):
            for index, entry in enumerate(entries if isinstance(entries, list) else ()):
                if isinstance(entry, dict):
                    rows.append((str(role), str(tenant), ["accountPools", role, tenant, index], entry))
    return rows


def _sanitize_accounts(data: dict) -> list[dict]:
    return [{"role": role, "tenant": tenant, "username": str(entry.get("username") or ""),
             "hasPassword": bool(entry.get("password")), "ref": ref}
            for role, tenant, ref, entry in _account_rows(data)]


def _merge_accounts(submitted: list, existing: dict) -> tuple[dict, dict]:
    """按行写回：角色只有一行进 accounts，同角色多行进 accountPools；已有行凭 ref 保留原密码与其他字段。"""
    known = {json.dumps(ref): entry for _, _, ref, entry in _account_rows(existing)}
    rows = []
    for item in submitted if isinstance(submitted, list) else ():
        role = str(item.get("role") or "").strip() if isinstance(item, dict) else ""
        if not role:
            continue
        prev = known.get(json.dumps(item.get("ref")), {})
        pw = str(item.get("password") or "")
        if not pw and item.get("keepExistingPassword") and prev.get("password"):
            pw = str(prev["password"])
        entry = {k: v for k, v in prev.items() if k not in {"username", "password", "tenant"}}
        entry["username"] = str(item.get("username") or "").strip()
        entry["password"] = pw
        rows.append((role, str(item.get("tenant") or "").strip(), entry))
    counts = Counter(role for role, _, _ in rows)
    accounts, pools = {}, {}
    for role, tenant, entry in rows:
        if counts[role] == 1:
            accounts[role] = {**entry, **({"tenant": tenant} if tenant else {})}
        else:
            pools.setdefault(role, {}).setdefault(tenant, []).append(entry)
    return accounts, pools


def _put_accounts(merged: dict, submitted: list, existing: dict) -> None:
    merged["accounts"], pools = _merge_accounts(submitted, existing)
    if pools:
        merged["accountPools"] = pools
    else:
        merged.pop("accountPools", None)


DEFAULT_REF = ["accounts", "default"]


def _default_row(rows: list[dict]) -> dict:
    return next((r for r in rows if r["ref"] == DEFAULT_REF), {})


def _with_default(rows: list[dict], default: dict | None) -> list[dict]:
    """终端向导只改默认账号，其他角色行原样带回。"""
    others = [{**r, "password": "", "keepExistingPassword": True} for r in rows if r["ref"] != DEFAULT_REF]
    if default is None:
        return others
    return [{"role": "default", "tenant": _default_row(rows).get("tenant", ""), "ref": DEFAULT_REF, **default}, *others]


def sections_for(stage: str, platform: str | None) -> dict[str, bool]:
    return {
        "web": platform in {"web", "both"},
        "mobile": platform in {"mobile", "both"},
        "mysql": stage == "execute",
    }


def load_form_state(project: Path, host: str, stage: str, platform: str | None,
                    runtime_dir: Path | None = None, state_dir: Path | None = None,
                    project_id: str | None = None) -> dict:
    paths = workspace_paths(project, host, runtime_dir, state_dir, project_id, allocate=True)
    if paths["configPath"] is None:
        raise ConfigError("select a runtime before initializing")
    pid = paths["projectId"]
    config = configure(project, host, runtime_dir, state_dir=state_dir, project_id=pid)[0]
    secs = sections_for(stage, platform)
    pdir = paths["projectDir"]

    priv: dict = {}
    if secs["web"]:
        exists, raw = _read_private_raw(pdir / "web-private.json")
        priv["web"] = {
            "_exists": exists,
            "baseUrl": str(raw.get("baseUrl") or ""),
            "allowedHosts": list(raw.get("allowedHosts") or []),
            "accounts": _sanitize_accounts(raw),
        }
    if secs["mobile"]:
        exists, raw = _read_private_raw(pdir / "mobile-private.json")
        priv["mobile"] = {
            "_exists": exists,
            "appium": {"serverUrl": str((raw.get("appium") or {}).get("serverUrl") or "http://127.0.0.1:4723")},
            "service": {"baseUrl": str((raw.get("service") or {}).get("baseUrl") or "")},
            "targets": list(raw.get("targets") or []),
            "accounts": _sanitize_accounts(raw),
        }
    if secs["mysql"]:
        exists, raw = _read_private_raw(pdir / "mysql-private.json")
        priv["mysql"] = {
            "_exists": exists,
            "host": str(raw.get("host") or ""),
            "port": int(raw.get("port") or 3306),
            "database": str(raw.get("database") or ""),
            "username": str(raw.get("username") or ""),
            "hasPassword": bool(raw.get("password")),
            "tls": raw.get("tls") if isinstance(raw.get("tls"), dict) else {"enabled": True, "caFile": ""},
        }
    return {
        "schemaVersion": 1,
        "host": host,
        "stage": stage,
        "platform": platform,
        "projectId": pid,
        "projectDir": str(pdir),
        "sections": secs,
        "defaults": {
            "caseFormat": config["caseFormat"],
            "requireHumanCaseReview": config["execution"].get("requireHumanCaseReview", True),
        },
        "privateData": priv,
    }


def apply_submission(project: Path, host: str, stage: str, platform: str | None, payload: dict,
                     runtime_dir: Path | None = None, state_dir: Path | None = None,
                     project_id: str | None = None) -> dict:
    """Validate and atomically save private test-target files; returns sanitized receipt."""
    if not isinstance(payload, dict):
        raise ConfigError("invalid submission payload")
    paths = workspace_paths(project, host, runtime_dir, state_dir, project_id, allocate=True)
    if paths["configPath"] is None:
        raise ConfigError("select a runtime before initializing")
    pid = paths["projectId"]
    pdir = paths["projectDir"]
    updated_private: list[str] = []
    removed_private: list[str] = []

    priv = payload.get("privateData") or {}
    if isinstance(priv, dict):
        if "web" in priv and isinstance(priv["web"], dict):
            w = priv["web"]
            base_url = str(w.get("baseUrl") or "").strip()
            if base_url and not is_url(base_url):
                raise ConfigError("Web baseUrl 无效或包含凭据，请填合法 http(s) 地址")
            _, existing = _read_private_raw(pdir / "web-private.json")
            merged = {k: v for k, v in existing.items() if k not in {"baseUrl", "accounts", "accountPools", "allowedHosts"}}
            merged["baseUrl"] = base_url
            hosts = [str(h).strip() for h in (w.get("allowedHosts") or []) if str(h).strip()]
            if hosts:
                merged["allowedHosts"] = hosts
            _put_accounts(merged, w.get("accounts"), existing)
            _write_private_atomic(pdir / "web-private.json", merged)
            updated_private.append("web-private.json")

        if "mobile" in priv and isinstance(priv["mobile"], dict):
            m = priv["mobile"]
            s_url = str((m.get("service") or {}).get("baseUrl") or "").strip()
            if s_url and not is_url(s_url):
                raise ConfigError("移动端 service.baseUrl 无效或包含凭据")
            a_url = str((m.get("appium") or {}).get("serverUrl") or "http://127.0.0.1:4723").strip()
            if not is_url(a_url):
                raise ConfigError("Appium serverUrl 无效")
            _, existing = _read_private_raw(pdir / "mobile-private.json")
            merged = dict(existing)
            merged["schemaVersion"] = 1
            merged["appium"] = {**(existing.get("appium") or {}), "serverUrl": a_url}
            merged["service"] = {**(existing.get("service") or {}), "baseUrl": s_url}
            prev_targets = existing.get("targets") if isinstance(existing.get("targets"), list) else []
            new_targets = []
            for idx, item in enumerate(m.get("targets") or []):
                if not isinstance(item, dict):
                    continue
                base_t = dict(prev_targets[idx]) if idx < len(prev_targets) and isinstance(prev_targets[idx], dict) else {}
                for k in ("platform", "deviceId", "appId"):
                    base_t[k] = str(item.get(k) or "").strip()
                if item.get("appPath"):
                    base_t["appPath"] = str(item["appPath"]).strip()
                else:
                    base_t.pop("appPath", None)
                new_targets.append(base_t)
            merged["targets"] = new_targets
            _put_accounts(merged, m.get("accounts"), existing)
            _write_private_atomic(pdir / "mobile-private.json", merged)
            updated_private.append("mobile-private.json")

        if isinstance(priv.get("mysql"), dict) and priv["mysql"].get("enabled") is False:
            for name in ("mysql-private.json", "mysql-verification.json"):
                if (pdir / name).is_file():
                    (pdir / name).unlink()
                    removed_private.append(name)
        elif "mysql" in priv and isinstance(priv["mysql"], dict):
            db = priv["mysql"]
            _, existing = _read_private_raw(pdir / "mysql-private.json")
            pw = str(db.get("password") or "")
            if not pw and db.get("keepExistingPassword") and existing.get("password"):
                pw = str(existing["password"])
            port = int(db.get("port") or 3306)
            if not (1 <= port <= 65535):
                raise ConfigError("MySQL 端口必须在 1-65535 之间")
            tls = db.get("tls") if isinstance(db.get("tls"), dict) else {}
            merged = {
                "host": str(db.get("host") or "").strip(),
                "port": port,
                "database": str(db.get("database") or "").strip(),
                "username": str(db.get("username") or "").strip(),
                "password": pw,
                "tls": {"enabled": bool(tls.get("enabled", True)), "caFile": str(tls.get("caFile") or "").strip()},
            }
            _write_private_atomic(pdir / "mysql-private.json", merged)
            updated_private.append("mysql-private.json")

    status_files = private_files(pdir, stage, platform, create_templates=False)
    return {
        "schemaVersion": 1,
        "status": "SAVED",
        "projectId": pid,
        "projectDir": str(pdir),
        "updatedPrivateFiles": updated_private,
        "removedPrivateFiles": removed_private,
        "privateFiles": status_files,
    }


def probe_url(url: str) -> dict:
    if not is_url(url):
        return {"ok": False, "error": "URL 无效或包含凭据"}
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "Argus-Setup-Probe/1"})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return {"ok": True, "status": resp.status}
    except urllib.error.HTTPError as exc:
        return {"ok": True, "status": exc.code}
    except Exception as exc:
        return {"ok": False, "error": type(exc).__name__}


def probe_mysql(db: dict, existing: dict) -> dict:
    """用本机 mysql 客户端执行 SELECT 1；密码经环境变量传入，不进命令行，不写验证记录。"""
    password = str(db.get("password") or "") or (str(existing.get("password") or "") if db.get("keepExistingPassword") else "")
    values = {k: str(db.get(k) or "").strip() for k in ("host", "database", "username")}
    missing = [k for k, v in {**values, "password": password}.items() if not v]
    if missing:
        return {"ok": False, "status": "NOT_CONFIGURED", "error": "缺少 " + "、".join(missing)}
    client = shutil.which("mysql")
    if not client:
        return {"ok": False, "status": "UNAVAILABLE", "error": "本机未安装 mysql 客户端，无法在此检测"}
    tls = db.get("tls") if isinstance(db.get("tls"), dict) else {}
    cmd = [client, "--host", values["host"], "--port", str(int(db.get("port") or 3306)), "--user", values["username"],
           "--database", values["database"], "--connect-timeout=5", "--batch", "--skip-column-names",
           "--execute", "SELECT 1"]
    if tls.get("enabled", True):
        cmd.append("--ssl-mode=VERIFY_IDENTITY")
        if str(tls.get("caFile") or "").strip():
            cmd.append("--ssl-ca=" + str(tls["caFile"]).strip())
    else:
        cmd.append("--ssl-mode=DISABLED")
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=15, env={**os.environ, "MYSQL_PWD": password})
    except subprocess.TimeoutExpired:
        return {"ok": False, "status": "ERROR", "error": "连接超时"}
    except OSError as exc:
        return {"ok": False, "status": "ERROR", "error": type(exc).__name__}
    if out.returncode == 0 and out.stdout.strip() == "1":
        return {"ok": True, "status": "READY"}
    errors = [line for line in out.stderr.splitlines() if line.strip() and not line.startswith("mysql: [Warning]")]
    return {"ok": False, "status": "ERROR", "error": (errors[0] if errors else f"退出码 {out.returncode}")[:200]}


def probe_devices() -> list[dict]:
    devices: list[dict] = []
    seen: set[tuple[str, str]] = set()

    def add(platform: str, device_id: str) -> None:
        device_id = device_id.strip()
        key = (platform, device_id)
        if device_id and key not in seen:
            seen.add(key)
            devices.append({"platform": platform, "deviceId": device_id})

    if shutil.which("adb"):
        try:
            out = subprocess.run(["adb", "devices", "-l"], capture_output=True, text=True, timeout=5)
            for line in out.stdout.splitlines()[1:]:
                parts = line.split()
                if len(parts) >= 2 and parts[1] == "device":
                    add("android", parts[0])
        except (OSError, subprocess.SubprocessError):
            pass
    if shutil.which("ios"):
        try:
            out = subprocess.run(["ios", "list", "--details"], capture_output=True, text=True, timeout=5)
            try:
                parsed = json.loads(out.stdout)
                for item in (parsed.get("deviceList") or []):
                    if isinstance(item, dict):
                        conn = str(item.get("ConnectionType") or "").strip().lower()
                        if conn and conn != "usb":
                            continue
                        udid = str(item.get("Udid") or item.get("udid") or "")
                        add("ios", udid)
                    elif isinstance(item, str):
                        add("ios", item)
            except ValueError:
                pass
        except (OSError, subprocess.SubprocessError):
            pass
    return devices


def pick_local_file(kind: str = "file") -> dict:
    """Open native OS file dialog locally and return exact absolute path (never relies on browser fakepath)."""
    prompts = {
        "app": ("选择本机安装包（.apk / .ipa）", [("安装包", "*.apk *.ipa"), ("所有文件", "*.*")]),
        "ca": ("选择 TLS CA 证书文件（.pem / .crt）", [("证书文件", "*.pem *.crt *.cer"), ("所有文件", "*.*")]),
    }
    title, filters = prompts.get(kind, ("选择本地文件", [("所有文件", "*.*")]))

    if sys.platform == "darwin" and shutil.which("osascript"):
        safe_title = title.replace('"', '\\"')
        script = (
            'try\n'
            f'  POSIX path of (choose file with prompt "{safe_title}")\n'
            'on error number -128\n'
            '  return "__ARGUS_CANCELLED__"\n'
            'end try'
        )
        try:
            proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=180)
            out = proc.stdout.strip()
            if proc.returncode == 0 and out == "__ARGUS_CANCELLED__":
                return {"ok": False, "cancelled": True}
            if proc.returncode == 0 and out:
                return {"ok": True, "path": out}
            return {"ok": False, "error": proc.stderr.strip() or "无法打开系统文件选择窗口"}
        except (OSError, subprocess.SubprocessError) as exc:
            return {"ok": False, "error": f"文件选择器调用失败：{type(exc).__name__}"}

    if sys.platform.startswith("linux"):
        if shutil.which("zenity"):
            cmd = ["zenity", "--file-selection", f"--title={title}"]
            if kind == "app":
                cmd.append("--file-filter=安装包 | *.apk *.ipa")
            elif kind == "ca":
                cmd.append("--file-filter=证书文件 | *.pem *.crt *.cer")
            cmd.append("--file-filter=所有文件 | *")
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
                if proc.returncode == 0 and proc.stdout.strip():
                    return {"ok": True, "path": proc.stdout.strip()}
                if proc.returncode == 1:
                    return {"ok": False, "cancelled": True}
            except (OSError, subprocess.SubprocessError):
                pass
        if shutil.which("kdialog"):
            pattern = "*.apk *.ipa|安装包" if kind == "app" else ("*.pem *.crt *.cer|证书文件" if kind == "ca" else "*")
            try:
                proc = subprocess.run(["kdialog", "--getopenfilename", str(Path.home()), pattern, "--title", title],
                                      capture_output=True, text=True, timeout=180)
                if proc.returncode == 0 and proc.stdout.strip():
                    return {"ok": True, "path": proc.stdout.strip()}
                if proc.returncode == 1:
                    return {"ok": False, "cancelled": True}
            except (OSError, subprocess.SubprocessError):
                pass

    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        try:
            root.attributes("-topmost", True)
        except Exception:
            pass
        picked = filedialog.askopenfilename(title=title, filetypes=filters)
        root.destroy()
        if picked:
            return {"ok": True, "path": picked}
        return {"ok": False, "cancelled": True}
    except Exception:
        return {"ok": False, "error": "当前环境不支持系统文件选择窗口，请直接粘贴本地绝对路径"}


class _SilentHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class WebFormApp:
    """Stateless-friendly HTTP router for the one-shot localhost config form (CSRF + Origin enforced)."""

    def __init__(self, project: Path, host: str, stage: str, platform: str | None,
                 runtime_dir: Path | None = None, state_dir: Path | None = None,
                 project_id: str | None = None, port: int = 0):
        self.project = project
        self.host = host
        self.stage = stage
        self.platform = platform
        self.runtime_dir = runtime_dir
        self.state_dir = state_dir
        self.project_id = project_id
        self.port = port
        self.token = secrets.token_urlsafe(32)
        self.html_bytes = PAGE_FILE.read_bytes()
        self.done = threading.Event()
        self.receipt: dict | None = None

    def _headers(self, content_type: str, length: int) -> dict[str, str]:
        return {
            "Content-Type": content_type,
            "Content-Length": str(length),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Content-Security-Policy": "default-src 'self' 'unsafe-inline'",
        }

    def _json_response(self, code: int, data: dict) -> tuple[int, dict[str, str], bytes]:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        return code, self._headers("application/json; charset=utf-8", len(body)), body

    def _authorized(self, path: str, headers: dict[str, str], check_origin: bool) -> bool:
        parsed = urlsplit(path)
        q_token = (parse_qs(parsed.query).get("token") or [""])[0]
        h_token = next((v for k, v in headers.items() if k.lower() == "x-argus-token"), "")
        candidate = h_token or q_token
        if not candidate or not hmac.compare_digest(candidate, self.token):
            return False
        if check_origin:
            origin = next((v for k, v in headers.items() if k.lower() == "origin"), "")
            expected = f"http://127.0.0.1:{self.port}"
            if origin and origin != expected:
                return False
        return True

    def handle(self, method: str, path: str, headers: dict[str, str], body_bytes: bytes = b"") -> tuple[int, dict[str, str], bytes, bool]:
        """Returns (status_code, headers, body_bytes, should_shutdown)."""
        parsed = urlsplit(path)
        if method == "GET":
            if not self._authorized(path, headers, check_origin=False):
                return (*self._json_response(403, {"error": "forbidden"}), False)
            if parsed.path in ("/", "/index.html"):
                return 200, self._headers("text/html; charset=utf-8", len(self.html_bytes)), self.html_bytes, False
            if parsed.path == "/api/state":
                try:
                    state = load_form_state(self.project, self.host, self.stage, self.platform,
                                            self.runtime_dir, self.state_dir, self.project_id)
                    return (*self._json_response(200, state), False)
                except ConfigError as exc:
                    return (*self._json_response(400, {"error": str(exc)}), False)
                except (ValueError, OSError):
                    return (*self._json_response(500, {"error": "读取配置失败，请检查本机配置目录"}), False)
            return (*self._json_response(404, {"error": "not found"}), False)
        if method == "POST":
            if not self._authorized(path, headers, check_origin=True):
                return (*self._json_response(403, {"error": "forbidden"}), False)
            if len(body_bytes) > 1024 * 1024:
                return (*self._json_response(413, {"error": "payload too large"}), False)
            try:
                body = json.loads(body_bytes.decode("utf-8") or "{}")
            except ValueError:
                return (*self._json_response(400, {"error": "invalid json"}), False)
            if parsed.path == "/api/probe":
                kind = body.get("kind")
                if kind == "url":
                    return (*self._json_response(200, probe_url(str(body.get("url") or ""))), False)
                if kind == "devices":
                    return (*self._json_response(200, {"devices": probe_devices()}), False)
                if kind == "mysql" and isinstance(body.get("mysql"), dict):
                    try:
                        pdir = workspace_paths(self.project, self.host, self.runtime_dir, self.state_dir,
                                               self.project_id, allocate=True)["projectDir"]
                        result = probe_mysql(body["mysql"], _read_private_raw(pdir / "mysql-private.json")[1])
                    except (ConfigError, ValueError):
                        result = {"ok": False, "status": "ERROR", "error": "端口或本机配置目录无效"}
                    return (*self._json_response(200, result), False)
                return (*self._json_response(400, {"error": "unknown probe kind"}), False)
            if parsed.path == "/api/pick-file":
                kind = str(body.get("kind") or "file")
                if kind not in {"app", "ca", "file"}:
                    return (*self._json_response(400, {"error": "unknown pick-file kind"}), False)
                return (*self._json_response(200, pick_local_file(kind)), False)
            if parsed.path == "/api/save":
                try:
                    receipt = apply_submission(self.project, self.host, self.stage, self.platform, body,
                                               self.runtime_dir, self.state_dir, self.project_id)
                    receipt["mode"] = "web-form"
                    self.receipt = receipt
                    self.done.set()
                    return (*self._json_response(200, receipt), True)
                except ConfigError as exc:
                    return (*self._json_response(400, {"error": str(exc)}), False)
                except (ValueError, OSError):
                    return (*self._json_response(500, {"error": "保存配置失败，请检查本机配置目录"}), False)
            if parsed.path == "/api/cancel":
                self.receipt = {"schemaVersion": 1, "status": "CANCELLED", "mode": "web-form"}
                self.done.set()
                return (*self._json_response(200, {"status": "CANCELLED"}), True)
            return (*self._json_response(404, {"error": "not found"}), False)
        return (*self._json_response(405, {"error": "method not allowed"}), False)


def create_web_server(project: Path, host: str, stage: str, platform: str | None,
                      runtime_dir: Path | None = None, state_dir: Path | None = None,
                      project_id: str | None = None, port: int = 0):
    """Create a one-shot loopback-only HTTP server with CSRF token. Caller starts serve_forever()."""
    app = WebFormApp(project, host, stage, platform, runtime_dir, state_dir, project_id)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _dispatch(self, method: str):
            length = int(self.headers.get("Content-Length") or "0") if method == "POST" else 0
            body_bytes = self.rfile.read(min(length, 1024 * 1024 + 1)) if length > 0 else b""
            code, hdrs, out, shutdown = app.handle(method, self.path, dict(self.headers.items()), body_bytes)
            self.send_response(code)
            for k, v in hdrs.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(out)
            if shutdown:
                threading.Thread(target=self.server.shutdown, daemon=True).start()

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

    server = _SilentHTTPServer(("127.0.0.1", port), Handler)
    app.port = server.server_port
    url = f"http://127.0.0.1:{server.server_port}/?token={app.token}"
    return server, app, url


def _can_open_browser() -> bool:
    if sys.platform == "darwin" or sys.platform.startswith("win"):
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def run_wizard(project: Path, host: str, stage: str, platform: str | None,
               runtime_dir: Path | None = None, state_dir: Path | None = None,
               project_id: str | None = None,
               input_fn=input, getpass_fn=getpass.getpass, out_stream=sys.stderr) -> dict:
    """Interactive terminal wizard using getpass for passwords; prints zero secrets to stdout."""
    state = load_form_state(project, host, stage, platform, runtime_dir, state_dir, project_id)
    secs = state["sections"]

    def ask(prompt: str, default: str = "") -> str:
        suffix = f" [{default}]" if default else ""
        print(f"{prompt}{suffix}: ", end="", file=out_stream, flush=True)
        ans = input_fn().strip()
        return ans if ans else default

    def ask_bool(prompt: str, default: bool) -> bool:
        hint = "Y/n" if default else "y/N"
        ans = ask(f"{prompt} ({hint})", "").lower()
        if not ans:
            return default
        return ans in {"y", "yes", "1", "true", "是"}

    def ask_pw(prompt: str, has_existing: bool) -> tuple[str, bool]:
        note = "（已保存，直接回车保留）" if has_existing else ""
        val = getpass_fn(f"{prompt}{note}: ")
        if not val and has_existing:
            return "", True
        return val, False

    print(f"\n=== Argus 终端配置向导（项目：{state['projectId']}，阶段：{stage}）===", file=out_stream)
    priv_payload: dict = {}
    if secs["web"]:
        w = state["privateData"].get("web") or {}
        print("\n--- Web 私有配置 (web-private.json) ---", file=out_stream)
        base_url = ask("测试站点地址 baseUrl (https://...)", w.get("baseUrl") or "")
        public_only = ask_bool("是否为无需登录的公开页面", False)
        accounts = []
        if not public_only:
            cur_def = _default_row(w.get("accounts") or [])
            user = ask("默认测试账号 username", cur_def.get("username") or "")
            pw, keep = ask_pw("默认测试账号 password", bool(cur_def.get("hasPassword")))
            accounts = _with_default(w.get("accounts") or [], {"username": user, "password": pw, "keepExistingPassword": keep})
        priv_payload["web"] = {"baseUrl": base_url, "allowedHosts": w.get("allowedHosts") or [], "accounts": accounts}

    if secs["mobile"]:
        m = state["privateData"].get("mobile") or {}
        print("\n--- 移动端私有配置 (mobile-private.json) ---", file=out_stream)
        first = (m.get("targets") or [{}])[0]
        m_plat = ask("移动平台 (android/ios)", first.get("platform") or "android")
        dev_id = ask("设备 ID / UDID", first.get("deviceId") or "")
        app_id = ask("应用包名 / Bundle ID", first.get("appId") or "")
        svc_url = ask("业务服务地址 service.baseUrl", (m.get("service") or {}).get("baseUrl") or "")
        cur_def = _default_row(m.get("accounts") or [])
        user = ask("移动端默认账号 username（无需登录可留空）", cur_def.get("username") or "")
        default = None
        if user:
            pw, keep = ask_pw("移动端默认账号 password", bool(cur_def.get("hasPassword")))
            default = {"username": user, "password": pw, "keepExistingPassword": keep}
        accounts = _with_default(m.get("accounts") or [], default)
        priv_payload["mobile"] = {
            "appium": {"serverUrl": (m.get("appium") or {}).get("serverUrl") or "http://127.0.0.1:4723"},
            "service": {"baseUrl": svc_url},
            "targets": [{"platform": m_plat, "deviceId": dev_id, "appId": app_id}],
            "accounts": accounts,
        }

    if secs["mysql"] and ask_bool("\n是否配置 MySQL 只读核验 (mysql-private.json)", bool((state["privateData"].get("mysql") or {}).get("_exists"))):
        db = state["privateData"].get("mysql") or {}
        host_val = ask("MySQL host", db.get("host") or "")
        while not ((raw := ask("MySQL port", str(db.get("port") or 3306))).isdigit() and 1 <= int(raw) <= 65535):
            print("端口需为 1-65535 的整数", file=out_stream)
        port_val = int(raw)
        db_name = ask("MySQL database", db.get("database") or "")
        db_user = ask("MySQL 只读 username", db.get("username") or "")
        db_pw, keep = ask_pw("MySQL password", bool(db.get("hasPassword")))
        priv_payload["mysql"] = {
            "host": host_val, "port": port_val, "database": db_name,
            "username": db_user, "password": db_pw, "keepExistingPassword": keep,
            "tls": db.get("tls") or {"enabled": True, "caFile": ""},
        }

    receipt = apply_submission(project, host, stage, platform, {"privateData": priv_payload},
                               runtime_dir, state_dir, project_id)
    receipt["mode"] = "wizard"
    return receipt


def run_web_form(project: Path, host: str, stage: str, platform: str | None,
                 runtime_dir: Path | None = None, state_dir: Path | None = None,
                 project_id: str | None = None,
                 port: int = 0, timeout: int = 600, open_browser: bool = True,
                 allow_fallback: bool = True) -> tuple[int, dict]:
    load_form_state(project, host, stage, platform, runtime_dir, state_dir, project_id)
    if open_browser and not _can_open_browser():
        reason = "headless-environment-no-display"
        if allow_fallback and sys.stdin.isatty():
            return 0, run_wizard(project, host, stage, platform, runtime_dir, state_dir, project_id)
        paths = workspace_paths(project, host, runtime_dir, state_dir, project_id, allocate=True)
        ui = build_config_ui(project, host, stage, platform, paths["projectId"], runtime_dir, state_dir, [reason])
        return 3, {"schemaVersion": 1, "status": "FALLBACK_REQUIRED", "reason": reason,
                   "projectId": paths["projectId"], "configUi": ui,
                   "privateFiles": private_files(paths["projectDir"], stage, platform, create_templates=False)}
    try:
        server, app, url = create_web_server(
            project, host, stage, platform, runtime_dir, state_dir, project_id, port=port)
    except OSError as exc:
        reason = f"localhost-bind-failed:{type(exc).__name__}"
        if allow_fallback and sys.stdin.isatty():
            return 0, run_wizard(project, host, stage, platform, runtime_dir, state_dir, project_id)
        paths = workspace_paths(project, host, runtime_dir, state_dir, project_id, allocate=True)
        ui = build_config_ui(project, host, stage, platform, paths["projectId"], runtime_dir, state_dir, [reason])
        return 3, {"schemaVersion": 1, "status": "FALLBACK_REQUIRED", "reason": reason,
                   "projectId": paths["projectId"], "configUi": ui,
                   "privateFiles": private_files(paths["projectDir"], stage, platform, create_templates=False)}

    print(f"Argus 本地配置页已启动（仅限本机访问）：{url}", file=sys.stderr, flush=True)
    if open_browser:
        webbrowser.open(url)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    finished = app.done.wait(timeout=timeout)
    if not finished:
        server.shutdown()
    thread.join(timeout=2)
    server.server_close()
    if not finished or app.receipt is None:
        return 1, {"schemaVersion": 1, "status": "TIMEOUT", "mode": "web-form"}
    receipt = app.receipt
    return (0 if receipt.get("status") == "SAVED" else 1), receipt


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=["web-form", "wizard", "auto"], default="web-form", nargs="?")
    p.add_argument("--host", choices=[*HOSTS, "unknown"], default="unknown")
    p.add_argument("--project", type=Path, default=Path.cwd())
    p.add_argument("--stage", choices=STAGES, default="execute")
    p.add_argument("--platform", choices=["web", "mobile", "api", "both"])
    p.add_argument("--project-id")
    p.add_argument("--runtime-dir", type=Path)
    p.add_argument("--state-dir", type=Path)
    p.add_argument("--port", type=int, default=0)
    p.add_argument("--timeout", type=int, default=600)
    p.add_argument("--no-browser", action="store_true")
    args = p.parse_args(argv)
    try:
        if args.mode == "wizard":
            if not sys.stdin.isatty():
                paths = workspace_paths(args.project, args.host, args.runtime_dir, args.state_dir, args.project_id, allocate=True)
                ui = build_config_ui(args.project, args.host, args.stage, args.platform, paths["projectId"],
                                     args.runtime_dir, args.state_dir, ["non-interactive-shell"])
                print(json.dumps({"schemaVersion": 1, "status": "FALLBACK_REQUIRED",
                                  "reason": "wizard-requires-tty", "projectId": paths["projectId"],
                                  "configUi": ui}, ensure_ascii=False, indent=2))
                return 3
            receipt = run_wizard(args.project, args.host, args.stage, args.platform,
                                 args.runtime_dir, args.state_dir, args.project_id)
            print(json.dumps(receipt, ensure_ascii=False, indent=2))
            return 0
        code, receipt = run_web_form(
            args.project, args.host, args.stage, args.platform,
            args.runtime_dir, args.state_dir, args.project_id,
            port=args.port, timeout=args.timeout, open_browser=not args.no_browser,
            allow_fallback=True,
        )
        print(json.dumps(receipt, ensure_ascii=False, indent=2))
        return code
    except (ConfigError, ValueError, OSError) as exc:
        reason = str(exc) if isinstance(exc, ConfigError) else "config ui failed"
        print(json.dumps({"schemaVersion": 1, "status": "BLOCKED", "reason": reason}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
