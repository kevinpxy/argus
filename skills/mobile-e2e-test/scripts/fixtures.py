#!/usr/bin/env python3
"""Test data for a run: declared in <runDir>/fixtures.json, created under a run prefix, registered, rolled back.

Usage:
  python3 fixtures.py check <runDir>                 validate fixtures.json
  python3 fixtures.py locks --case <id>... <runDir>  business:<domain>:<scope> resources for those cases
  python3 fixtures.py report <runDir>                registry status: pending / deleted / failed / isolated
Harness code imports Registry, make_prefix, calibrate and wait_visible; the business-specific create/delete/read-back calls
stay in the run's harness.
"""
import argparse
import json
from pathlib import Path
import secrets
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "argus/scripts"))
from common import write_json_atomic  # noqa: E402

VIA = ("ui", "api")
PLATFORMS = ("web", "mobile")


def spec_problems(spec):
    problems, seen = [], set()
    if spec.get("schemaVersion") != 1:
        problems.append("schemaVersion: must be 1")
    for i, item in enumerate(spec.get("fixtures", [])):
        where = f"fixtures[{i}]"
        if item.get("id") in seen:
            problems.append(f"{where}.id: duplicate")
        seen.add(item.get("id"))
        if not item.get("cases"):
            problems.append(f"{where}.cases: list the caseIds that use this data")
        if not item.get("data"):
            problems.append(f"{where}.data: describe what data is prepared")
        create = item.get("create") or {}
        if not isinstance(create, dict) or create.get("via") not in VIA or not create.get("ref"):
            problems.append(f"{where}.create.via: ui or api")
        elif create.get("platform") is not None and create.get("platform") not in PLATFORMS:
            problems.append(f"{where}.create.platform: web or mobile")
        cleanup = item.get("cleanup") or {}
        if not isinstance(cleanup, dict):
            problems.append(f"{where}.cleanup: via ui or api with ref, or undeletable with reason")
        elif cleanup.get("undeletable"):
            if not cleanup.get("reason"):
                problems.append(f"{where}.cleanup: undeletable data needs a reason")
        elif cleanup.get("via") not in VIA or not cleanup.get("ref"):
            problems.append(f"{where}.cleanup: via ui or api with ref, or undeletable with reason")
        elif cleanup.get("platform") is not None and cleanup.get("platform") not in PLATFORMS:
            problems.append(f"{where}.cleanup.platform: web or mobile")
        for j, lock in enumerate(item.get("locks", [])):
            if not (lock.get("domain") and lock.get("scope")):
                problems.append(f"{where}.locks[{j}]: domain and scope required")
    return problems


def business_locks(spec, case_ids):
    return sorted({f"business:{lock['domain']}:{lock['scope']}" for item in spec["fixtures"]
                   if set(item["cases"]) & set(case_ids) for lock in item.get("locks", [])})


def make_prefix(exists, attempts=5):
    """Run-level prefix ag-MMDD-xxxx; exists(prefix) asks the target system whether data already uses it."""
    for _ in range(attempts):
        prefix = f"ag-{time.strftime('%m%d')}-{secrets.token_hex(2)}"
        if not exists(prefix):
            return prefix
    raise ValueError(f"every generated prefix collided with existing data after {attempts} attempts")


def calibrate(candidates, evaluate, accept, algorithm_version, prefix):
    """Trial each candidate through the real computation; freeze the first whose observed value is accepted.

    Candidates are the exact values that will be written, run prefix included, so the prefix is part of what is scored.
    """
    missing = [c for c in candidates if prefix not in str(c)]
    if missing:
        raise ValueError(f"candidates must carry the run prefix {prefix}: {missing}")
    for tried, candidate in enumerate(candidates, 1):
        observed = evaluate(candidate)
        if accept(observed):
            return {"input": candidate, "observed": observed, "algorithmVersion": algorithm_version,
                    "prefix": prefix, "tried": tried}
    raise ValueError("no candidate reached the target value; widen the candidates or check the algorithm")


def freeze_calibration(run_dir, name, result):
    path = Path(run_dir) / "fixtures/calibration.json"
    frozen = json.loads(path.read_text()) if path.is_file() else {}
    frozen[name] = result
    write_json_atomic(path, frozen)


def frozen_calibration(run_dir, name, algorithm_version, prefix):
    """The frozen result, or None when absent or the algorithm version or run prefix changed (recalibrate)."""
    path = Path(run_dir) / "fixtures/calibration.json"
    result = json.loads(path.read_text()).get(name) if path.is_file() else None
    if result and result["algorithmVersion"] == algorithm_version and result.get("prefix") == prefix:
        return result
    return None


def wait_visible(find, timeout, interval, clock=time.monotonic, sleep=time.sleep):
    """Poll find() through the entry the case reads from until it returns the created data, or raise TimeoutError."""
    start, attempts = clock(), 0
    while True:
        attempts += 1
        found = find()
        if found:
            return {"found": found, "attempts": attempts, "waitedSeconds": clock() - start}
        if clock() - start + interval > timeout:
            raise TimeoutError(f"created data not visible after {attempts} attempts in {timeout}s")
        sleep(interval)


class Registry:
    """Append-only ID registry (fixtures/registry.jsonl) plus rollback outcomes (fixtures/rollback.jsonl)."""

    def __init__(self, run_dir):
        self.dir = Path(run_dir) / "fixtures"
        self.dir.mkdir(parents=True, exist_ok=True)

    def lines(self, name):
        path = self.dir / name
        return [json.loads(line) for line in path.read_text().splitlines()] if path.is_file() else []

    def append(self, name, row):
        with (self.dir / name).open("a", encoding="utf-8") as output:
            output.write(json.dumps(row, ensure_ascii=False) + "\n")

    def register(self, fixture_id, kind, business_id, undeletable=None):
        row = {"seq": len(self.lines("registry.jsonl")) + 1, "fixtureId": fixture_id, "kind": kind,
               "businessId": business_id}
        if undeletable:
            row["undeletable"] = undeletable
        self.append("registry.jsonl", row)

    def register_batch(self, fixture_id, kind, business_ids):
        for business_id in business_ids:
            self.register(fixture_id, kind, business_id)

    def statuses(self):
        latest = {row["seq"]: row["status"] for row in self.lines("rollback.jsonl")}
        return [(entry, latest.get(entry["seq"], "pending")) for entry in self.lines("registry.jsonl")]

    def rollback(self, delete, read_back):
        """Reverse creation order; an entry counts as deleted only when read_back(entry) no longer finds it."""
        for entry, status in reversed(self.statuses()):
            if status in ("deleted", "isolated"):
                continue
            if entry.get("undeletable"):
                outcome = "isolated"
            else:
                try:
                    delete(entry)
                except Exception:  # read-back below decides; the failure stays in the report
                    pass
                outcome = "failed" if read_back(entry) else "deleted"
            self.append("rollback.jsonl", {"seq": entry["seq"], "status": outcome})
        return self.report()

    def report(self):
        result = {"pending": [], "deleted": [], "failed": [], "isolated": []}
        rows = self.statuses()
        order = {"deleted": reversed(rows), "failed": reversed(rows)}
        for name in result:
            for entry, status in order.get(name, rows):
                if status == name:
                    result[name].append({"businessId": entry["businessId"], "reason": entry["undeletable"]}
                                        if name == "isolated" else entry["businessId"])
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("check", "locks", "report"))
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("run_dir", type=Path)
    args = parser.parse_args()
    if args.command == "report":
        print(json.dumps(Registry(args.run_dir).report(), ensure_ascii=False))
        return 0
    spec = json.loads((args.run_dir / "fixtures.json").read_text())
    problems = spec_problems(spec)
    if problems:
        print(json.dumps({"status": "BLOCKED", "problems": problems}, ensure_ascii=False))
        return 2
    if args.command == "check":
        print(json.dumps({"status": "VALID", "fixtures": len(spec["fixtures"])}))
    else:
        print(json.dumps({"resources": business_locks(spec, args.case)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
