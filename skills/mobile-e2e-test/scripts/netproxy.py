#!/usr/bin/env python3
"""Per-case network observation and fault injection, driven by <runDir>/network-rules.json.

As mitmproxy addon:  mitmdump -s netproxy.py --listen-port <proxy.port> --set argus_run=<runDir>
Summary:             python3 netproxy.py summary <runDir> <caseId>
Records go to <runDir>/evidence/network/<caseId>.jsonl, redacted before writing. The current case is the
caseId the harness writes to evidence/network/current-case; traffic outside a case goes to _unassigned.jsonl.
Timing: startedAt = proxy received the full request, endedAt = proxy received the full response.
"""
import asyncio
import json
from pathlib import Path
import re
import sys

EFFECTS = ("delayMs", "status", "timeoutMs", "disconnect")
DEFAULT_KEYS = ("token", "authorization", "cookie", "password", "secret", "account", "username", "phone", "mobile")
DEFAULT_PATTERNS = (r"(?<!\d)1\d{10}(?!\d)", r"[\w.+-]+@[\w-]+\.[\w.]+")
MASK = "[REDACTED]"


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
    if problems:
        raise ValueError("; ".join(problems))
    rules.setdefault("observe", [])
    rules.setdefault("faults", [])
    rules.setdefault("redact", {})
    return rules


def matches(where, method, host, path):
    return (where["host"] == host and re.fullmatch(where["path"], path) is not None
            and where.get("method", method).upper() == method.upper())


def fault_for(rules, case, method, host, path):
    return next((f for f in rules["faults"] if case in f["cases"] and matches(f["match"], method, host, path)), None)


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
    target = Path(run_dir) / "evidence/network" / f"{case or '_unassigned'}.jsonl"
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as output:
        output.write(json.dumps(entry, ensure_ascii=False) + "\n")


def summary(run_dir, case):
    path = Path(run_dir) / "evidence/network" / f"{case}.jsonl"
    result = {}
    for line in path.read_text().splitlines() if path.is_file() else []:
        entry = json.loads(line)
        if entry["name"]:
            item = result.setdefault(entry["name"], {"count": 0, "durationsMs": [], "queries": [], "bodies": [],
                                                     "statuses": []})
            item["count"] += 1
            item["durationsMs"].append(entry["durationMs"])
            item["queries"].append(entry.get("query"))
            item["bodies"].append(entry.get("requestBody"))
            item["statuses"].append(entry.get("status"))
    return result


def current_case(run_dir):
    marker = Path(run_dir) / "evidence/network/current-case"
    return marker.read_text().strip() if marker.is_file() else ""


def parse_body(content):
    try:
        return json.loads(content) if content else None
    except (ValueError, UnicodeDecodeError):
        return {"bytes": len(content)}


class ArgusNetwork:
    """mitmproxy addon; imported only inside mitmdump."""

    def load(self, loader):
        loader.add_option("argus_run", str, "", "Argus run directory")

    def running(self):
        from mitmproxy import ctx
        self.run_dir = Path(ctx.options.argus_run)
        self.rules = load_rules(self.run_dir / "network-rules.json")

    async def request(self, flow):
        from mitmproxy import http
        case = current_case(self.run_dir)
        flow.metadata["argus_case"] = case
        fault = fault_for(self.rules, case, flow.request.method, flow.request.pretty_host, flow.request.path.split("?")[0])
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

    def save(self, flow, error):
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

if __name__ == "__main__":
    if len(sys.argv) != 4 or sys.argv[1] != "summary":
        print("usage: netproxy.py summary <runDir> <caseId>", file=sys.stderr)
        raise SystemExit(1)
    print(json.dumps(summary(sys.argv[2], sys.argv[3]), ensure_ascii=False, indent=2))
