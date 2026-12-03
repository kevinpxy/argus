#!/usr/bin/env python3
"""Per-case network observation, fault injection and mitmdump lifecycle, driven by <runDir>/network-rules.json.

As mitmproxy addon:  mitmdump -s netproxy.py --listen-port <proxy.port> --set argus_run=<runDir>
Lifecycle:           python3 netproxy.py start <mobile-private.json> <runDir> [--mitmdump <bin>] [--timeout <s>]
                     python3 netproxy.py stop  <runDir>
Summary:             python3 netproxy.py summary <runDir> <caseId>
Records go to <network dir>/<caseId>.jsonl (run_layout key network), redacted before writing. The current case is the
caseId the harness writes to <network dir>/current-case; traffic outside a case goes to _unassigned.jsonl.
Timing: startedAt = proxy received the full request, endedAt = proxy received the full response.
"""
import argparse
import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "argus/scripts"))
from common import run_layout, write_json_atomic  # noqa: E402

EFFECTS = ("delayMs", "status", "timeoutMs", "disconnect")
DEFAULT_KEYS = ("token", "authorization", "cookie", "password", "secret", "account", "username", "phone", "mobile")
DEFAULT_PATTERNS = (r"(?<!\d)1\d{10}(?!\d)", r"[\w.+-]+@[\w-]+\.[\w.]+")
MASK = "[REDACTED]"

PROBE_HOST = "argus-probe.test"
CA_PATH = "/mitmproxy-ca-cert.pem"


def state_ref(run_dir):
    return f"{run_layout.rel(run_dir, 'network')}/proxy.json"


def log_ref(run_dir):
    return f"{run_layout.rel(run_dir, 'network')}/proxy.log"


def probes_ref(run_dir):
    return f"{run_layout.rel(run_dir, 'network')}/probes.jsonl"


def load_rules(path):
    rules = json.loads(Path(path).read_text())
    problems = []
    if rules.get("schemaVersion") != 1:
        problems.append("schemaVersion: must be 1")
    for kind in ("observe", "faults"):
        for i, rule in enumerate(rules.get(kind, [])):
            where = rule if kind == "observe" else rule.get("match", {})
            if not (where.get("host") and where.get("path")):
                problems.append(f"{kind}[{i}]: host and path required")
            if kind == "observe" and not rule.get("name"):
                problems.append(f"observe[{i}].name: required")
            if kind == "faults":
                if not (isinstance(rule.get("cases"), list) and rule["cases"]):
                    problems.append(f"faults[{i}].cases: list the caseIds this fault applies to")
                if sum(k in rule for k in EFFECTS) != 1:
                    problems.append(f"faults[{i}]: exactly one of {', '.join(EFFECTS)}")
                if "onRequests" in rule:
                    reqs = rule["onRequests"]
                    if not (isinstance(reqs, list) and reqs and all(type(n) is int and n >= 1 for n in reqs)):
                        problems.append(f"faults[{i}].onRequests: non-empty list of 1-based integers")
    if problems:
        raise ValueError("; ".join(problems))
    rules.setdefault("observe", [])
    rules.setdefault("faults", [])
    rules.setdefault("redact", {})
    return rules


def matches(where, method, host, path):
    return (where["host"] == host and re.fullmatch(where["path"], path) is not None
            and where.get("method", method).upper() == method.upper())


def _match_key(where):
    return (where["host"], where["path"], where.get("method", "").upper())


def fault_for(rules, case, method, host, path, counts=None):
    matched = [f for f in rules["faults"] if case in f["cases"] and matches(f["match"], method, host, path)]
    if not matched:
        return None
    if counts is None:
        counts = {}
    for key in {_match_key(f["match"]) for f in matched}:
        counts[key] = counts.get(key, 0) + 1
    for fault in matched:
        if "onRequests" not in fault or counts[_match_key(fault["match"])] in fault["onRequests"]:
            return fault
    return None


def redact(value, settings, key=""):
    keys = tuple(k.lower() for k in (*DEFAULT_KEYS, *settings.get("keys", [])))
    if any(k in key.lower() for k in keys):
        return MASK
    if isinstance(value, dict):
        return {k: redact(v, settings, k) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v, settings, key) for v in value]
    if isinstance(value, str):
        for pattern in (*DEFAULT_PATTERNS, *settings.get("patterns", [])):
            value = re.sub(pattern, MASK, value)
    return value


def record(run_dir, rules, case, exchange):
    """exchange: method, host, path, query, requestHeaders, requestBody, status, startedAt, endedAt[, fault, error]."""
    entry = redact(exchange, rules["redact"])
    entry["name"] = next((o["name"] for o in rules["observe"]
                          if matches(o, exchange["method"], exchange["host"], exchange["path"])), None)
    entry["durationMs"] = round((exchange["endedAt"] - exchange["startedAt"]) * 1000)
    target = run_layout.path(run_dir, "network") / f"{case or '_unassigned'}.jsonl"
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as output:
        output.write(json.dumps(entry, ensure_ascii=False) + "\n")


def record_tls_error(run_dir, case, host, error):
    entry = {"event": "tlsError", "host": host, "error": str(error)[:500],
             "recordedAt": datetime.now(timezone.utc).isoformat()}
    target = run_layout.path(run_dir, "network") / f"{case or '_unassigned'}.jsonl"
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as output:
        output.write(json.dumps(entry, ensure_ascii=False) + "\n")


def summary(run_dir, case):
    path = run_layout.path(run_dir, "network") / f"{case}.jsonl"
    result = {}
    tls_errors = []
    for line in path.read_text().splitlines() if path.is_file() else []:
        entry = json.loads(line)
        if entry.get("event") == "tlsError":
            tls_errors.append({"host": entry.get("host"), "error": entry.get("error")})
            continue
        if entry.get("name"):
            item = result.setdefault(entry["name"], {"count": 0, "durationsMs": [], "queries": [], "bodies": [],
                                                     "statuses": []})
            item["count"] += 1
            item["durationsMs"].append(entry["durationMs"])
            item["queries"].append(entry.get("query"))
            item["bodies"].append(entry.get("requestBody"))
            item["statuses"].append(entry.get("status"))
    if tls_errors:
        result["_tlsErrors"] = tls_errors
    return result


def current_case(run_dir):
    marker = run_layout.path(run_dir, "network") / "current-case"
    return marker.read_text().strip() if marker.is_file() else ""


def _case_marker(run_dir):
    marker = run_layout.path(run_dir, "network") / "current-case"
    if not marker.is_file():
        return "", None
    stat = marker.stat()
    return marker.read_text().strip(), stat.st_mtime_ns


def parse_body(content):
    try:
        return json.loads(content) if content else None
    except (ValueError, UnicodeDecodeError):
        return {"bytes": len(content)}


def tcp_reachable(host, port, timeout=1.0):
    target_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    try:
        with socket.create_connection((target_host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _reap(pid):
    try:
        waited, _ = os.waitpid(pid, os.WNOHANG)
        return waited == pid
    except ChildProcessError:
        return False


def _pid_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    if _reap(pid):
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _signal_group(pid, sig):
    for fn in (os.killpg, os.kill):
        try:
            fn(pid, sig)
            return
        except ProcessLookupError:
            return
        except PermissionError:
            continue


def rule_hosts(rules):
    hosts = {item["host"] for item in rules.get("observe", []) if item.get("host")}
    hosts.update(item["match"]["host"] for item in rules.get("faults", []) if item.get("match", {}).get("host"))
    return sorted(hosts)


def allow_host_patterns(rules):
    return [rf"(?i)^{re.escape(host)}(:\d+)?$" for host in [*rule_hosts(rules), PROBE_HOST]]


def probe_seen(run_dir, token):
    path = Path(run_dir) / probes_ref(run_dir)
    return path.is_file() and any(json.loads(line).get("token") == token for line in path.read_text().splitlines())


def start(config_path, run_dir, binary="mitmdump", timeout=30.0, check_tcp=tcp_reachable):
    run_dir = Path(run_dir).resolve()
    rules_path = run_dir / "network-rules.json"
    if not rules_path.is_file():
        return 2, {"status": "BLOCKED", "reason": "missing network-rules.json; generate rules before starting proxy"}
    try:
        rules = load_rules(rules_path)
    except (OSError, ValueError) as exc:
        return 2, {"status": "BLOCKED", "reason": f"invalid network-rules.json: {exc}"}
    private = json.loads(Path(config_path).read_text())
    proxy = private.get("proxy")
    if not isinstance(proxy, dict) or not proxy.get("host") or not proxy.get("port"):
        return 2, {"status": "BLOCKED", "reason": "proxy not configured in mobile-private.json"}
    host, port = proxy["host"], int(proxy["port"])
    allow_hosts = rule_hosts(rules)
    state_path = run_dir / state_ref(run_dir)
    if state_path.is_file():
        state = json.loads(state_path.read_text())
        if (_pid_alive(state.get("pid", -1)) and state.get("host") == host and state.get("port") == port
                and check_tcp(host, port)):
            if state.get("allowHosts") == allow_hosts:
                return 0, {"status": "REUSED", "host": host, "port": port, "allowHosts": allow_hosts,
                           "logRef": state.get("logRef", log_ref(run_dir))}
            stop(run_dir, check_tcp=check_tcp)
        else:
            state_path.unlink(missing_ok=True)
    if check_tcp(host, port):
        return 2, {"status": "BLOCKED", "reason": f"proxy port {host}:{port} already in use by another process"}
    resolved = shutil.which(binary) or (binary if Path(binary).is_file() else None)
    if not resolved:
        return 2, {"status": "BLOCKED", "reason": "mitmdump not found; install mitmproxy with user consent (references/appium.md)"}
    log = run_dir / log_ref(run_dir)
    log.parent.mkdir(parents=True, exist_ok=True)
    cmd = [resolved, "-s", str(Path(__file__).resolve()), "--listen-host", host, "--listen-port", str(port),
           "--set", f"argus_run={run_dir}"]
    for pattern in allow_host_patterns(rules):
        cmd.extend(["--allow-hosts", pattern])
    with log.open("ab") as output:
        process = subprocess.Popen(cmd, stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and process.poll() is None and not check_tcp(host, port):
        time.sleep(0.2)
    if process.poll() is not None or not check_tcp(host, port):
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(5)
        return 2, {"status": "BLOCKED", "reason": "mitmdump did not become ready", "logRef": log_ref(run_dir)}
    write_json_atomic(state_path, {
        "pid": process.pid, "host": host, "port": port, "runDir": str(run_dir),
        "allowHosts": allow_hosts, "logRef": log_ref(run_dir), "startedAt": datetime.now(timezone.utc).isoformat(),
    })
    return 0, {"status": "STARTED", "host": host, "port": port, "allowHosts": allow_hosts, "logRef": log_ref(run_dir)}


def stop(run_dir, check_tcp=tcp_reachable):
    run_dir = Path(run_dir).resolve()
    state_path = run_dir / state_ref(run_dir)
    if not state_path.is_file():
        return 0, {"status": "NOT_RUNNING"}
    state = json.loads(state_path.read_text())
    pid = state["pid"]
    _signal_group(pid, signal.SIGTERM)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and (_pid_alive(pid) or check_tcp(state["host"], state["port"])):
        time.sleep(0.2)
    if _pid_alive(pid):
        _signal_group(pid, signal.SIGKILL)
        _reap(pid)
    state_path.unlink(missing_ok=True)
    return 0, {"status": "STOPPED", "logRef": state.get("logRef", log_ref(run_dir))}


class ArgusNetwork:
    """mitmproxy addon; imported only inside mitmdump."""

    def load(self, loader):
        loader.add_option("argus_run", str, "", "Argus run directory")

    def running(self):
        from mitmproxy import ctx
        self.run_dir = Path(ctx.options.argus_run)
        self.rules = load_rules(self.run_dir / "network-rules.json")
        self.ca_cert = Path(ctx.options.confdir).expanduser() / "mitmproxy-ca-cert.pem"
        self._last_marker = ("", None)
        self._case_counts = {}

    def _active_case(self):
        marker = _case_marker(self.run_dir)
        if marker != self._last_marker:
            self._last_marker = marker
            self._case_counts = {}
        return marker[0]

    def http_connect(self, flow):
        # The probe host does not resolve; answer CONNECT locally so the TLS probe reaches the client handshake.
        if flow.request.pretty_host == PROBE_HOST:
            from mitmproxy import http
            flow.response = http.Response.make(200)

    async def request(self, flow):
        from mitmproxy import http
        if flow.request.pretty_host == PROBE_HOST:
            flow.metadata["argus_probe"] = True
            if flow.request.path == CA_PATH:
                # iOS Safari upgrades http://mitm.it to HTTPS, which leaves the proxy; the probe host stays plain HTTP.
                flow.response = http.Response.make(200, self.ca_cert.read_bytes(),
                                                   {"Content-Type": "application/x-x509-ca-cert"})
                return
            with (self.run_dir / probes_ref(self.run_dir)).open("a") as out:
                out.write(json.dumps({"token": flow.request.path.strip("/"), "at": time.time()}) + "\n")
            flow.response = http.Response.make(200, "argus proxy probe ok")
            return
        case = self._active_case()
        flow.metadata["argus_case"] = case
        fault = fault_for(self.rules, case, flow.request.method, flow.request.pretty_host,
                          flow.request.path.split("?")[0], self._case_counts)
        if not fault:
            return
        flow.metadata["argus_fault"] = {k: fault[k] for k in EFFECTS if k in fault}
        if "delayMs" in fault:
            await asyncio.sleep(fault["delayMs"] / 1000)
        elif "status" in fault:
            flow.response = http.Response.make(fault["status"], fault.get("body", ""))
        elif "timeoutMs" in fault:
            await asyncio.sleep(fault["timeoutMs"] / 1000)
            flow.kill()
        else:
            flow.kill()

    def response(self, flow):
        self.save(flow, None)

    def error(self, flow):
        self.save(flow, str(flow.error))

    def tls_failed_client(self, data):
        case = self._active_case()
        conn = getattr(data, "conn", None)
        host = getattr(conn, "sni", None) or getattr(getattr(data, "context", None), "server", None)
        host_name = host if isinstance(host, str) else getattr(host, "sni", None) or str(getattr(host, "address", ""))
        error = getattr(conn, "error", None) or "client TLS handshake failed"
        record_tls_error(self.run_dir, case, host_name, error)

    def save(self, flow, error):
        if flow.metadata.get("argus_probe"):
            return
        request, response = flow.request, flow.response
        exchange = {"method": request.method, "host": request.pretty_host, "path": request.path.split("?")[0],
                    "query": dict(request.query), "requestHeaders": dict(request.headers),
                    "requestBody": parse_body(request.content), "status": response.status_code if response else None,
                    "startedAt": request.timestamp_end or request.timestamp_start,
                    "endedAt": (response.timestamp_end if response and response.timestamp_end else
                                request.timestamp_end or request.timestamp_start)}
        if "argus_fault" in flow.metadata:
            exchange["fault"] = flow.metadata["argus_fault"]
        if error:
            exchange["error"] = error
        record(self.run_dir, self.rules, flow.metadata.get("argus_case", ""), exchange)


addons = [ArgusNetwork()]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    begin = sub.add_parser("start")
    begin.add_argument("config", type=Path)
    begin.add_argument("run_dir", type=Path)
    begin.add_argument("--mitmdump", default="mitmdump")
    begin.add_argument("--timeout", type=float, default=30.0)
    end = sub.add_parser("stop")
    end.add_argument("run_dir", type=Path)
    summ = sub.add_parser("summary")
    summ.add_argument("run_dir", type=Path)
    summ.add_argument("case_id")
    args = parser.parse_args(argv)
    if args.command == "summary":
        print(json.dumps(summary(args.run_dir, args.case_id), ensure_ascii=False, indent=2))
        return 0
    code, report = (start(args.config, args.run_dir, args.mitmdump, args.timeout)
                    if args.command == "start" else stop(args.run_dir))
    print(json.dumps(report, ensure_ascii=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
