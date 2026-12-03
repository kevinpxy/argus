#!/usr/bin/env python3
"""Convert the run's raw appium-results.json into the Argus results.json contract.

Usage: python3 results.py <runDir>
Each raw test record becomes one attempt whose resultHash is the digest of that record, so the
execution gate can recompute it. Failed/error attempts point to the case's diagnosis note (run_layout key diagnosis),
which the coordinator writes before the gate runs.
"""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "argus/scripts"))
from common import digest, run_layout, write_json_atomic
from phase_gate import appium_raw_gaps, final_status


def convert(raw, run_dir):
    gaps = appium_raw_gaps(raw)
    if gaps:
        raise ValueError("; ".join(gaps))
    grouped = {}
    for run in raw["runs"]:
        for test in run["tests"]:
            grouped.setdefault(test["caseId"], []).append(test)
    items = []
    for case_id, tests in grouped.items():
        attempts = [{"attempt": n, "status": t["outcome"], "resultHash": digest(t),
                     "startedAt": t.get("startedAt"), "durationMs": t.get("durationMs")}
                    for n, t in enumerate(tests, 1)]
        item = {"caseId": case_id, "status": final_status(tests), "attempts": attempts}
        failed = next((a["attempt"] for a in attempts if a["status"] in ("failed", "error")), None)
        if failed:
            item["diagnosisRef"] = run_layout.rel(run_dir, "diagnosis", case=case_id, n=failed)
        if tests[-1]["outcome"] == "blocked":
            item["blockedReason"] = tests[-1]["blockedReason"]
        items.append(item)
    return items


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: results.py <runDir>", file=sys.stderr)
        raise SystemExit(1)
    run_dir = Path(sys.argv[1]).resolve()
    try:
        items = convert(json.loads(run_layout.path(run_dir, "appiumResults").read_text()), run_dir)
    except (OSError, ValueError) as error:
        print(json.dumps({"status": "BLOCKED", "reason": str(error)}, ensure_ascii=False))
        raise SystemExit(2)
    write_json_atomic(run_dir / "results.json", {"schemaVersion": 1, "results": items})
    statuses = {}
    for item in items:
        statuses[item["status"]] = statuses.get(item["status"], 0) + 1
    argus_gate = Path(__file__).resolve().parents[2] / "argus/scripts/phase_gate.py"
    cleanup_script = Path(__file__).resolve().parent / "cleanup.py"
    print(json.dumps({
        "status": "WRITTEN",
        "counts": statuses,
        "nextSteps": [
            f"python3 {argus_gate} {run_dir} --phase execution",
            f"按 bug-reporter 交付并读回 Bug 列表与测试汇总表，再运行 python3 {argus_gate} {run_dir} --phase delivery",
            f"python3 {cleanup_script} {run_dir}（停止 Appium/WDA/代理并释放运行临时文件）",
            f"更新执行结果表并写 report.md，再运行 python3 {argus_gate} {run_dir} --phase report",
        ],
    }, ensure_ascii=False))
