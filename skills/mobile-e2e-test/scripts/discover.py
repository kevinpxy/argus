#!/usr/bin/env python3
"""Collect the harness tests with the real pytest runner and write <runDir>/cases/discovered.txt.

Usage: python3 discover.py <runDir> [--python <harness interpreter>]
Exit codes: 0 = written, 2 = BLOCKED (missing/duplicate case markers or collection error).
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile


def discover(run_dir, python):
    harness = run_dir / "harness"
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "discovered.json"
        result = subprocess.run([python, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider",
                                 "--collect-only", "--discover-out", str(out)],
                                cwd=harness, capture_output=True, text=True)
        if not out.is_file():
            return None, ["pytest collection failed: " + (result.stdout + result.stderr).strip()[-800:]]
        collected = json.loads(out.read_text())
    problems = list(collected["problems"])
    seen = set()
    for row in collected["tests"]:
        if row["caseId"] in seen:
            problems.append("duplicate caseId " + row["caseId"])
        seen.add(row["caseId"])
    if not collected["tests"]:
        problems.append("no tests collected")
    return collected["tests"], problems


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--python", default=sys.executable)
    args = parser.parse_args()
    run_dir = args.run_dir.resolve()
    rows, problems = discover(run_dir, args.python)
    if problems:
        print(json.dumps({"status": "BLOCKED", "problems": problems}, ensure_ascii=False))
        return 2
    target = run_dir / "cases/discovered.txt"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"status": "WRITTEN", "path": str(target), "count": len(rows)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
