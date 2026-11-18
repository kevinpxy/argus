#!/usr/bin/env python3
"""Stamp wall-clock start and end on manifest.timing.

  timing.py <runDir> stamp --stage exploration --event start
  timing.py <runDir> stamp --stage exploration --event end
  timing.py <runDir> run --stage presentation --exec <命令及参数>
  timing.py <runDir> show
  timing.py <runDir> summary [--json]

Stage names are the report gate's stages, plus presentation for the design
delivery. The first start is kept. End requires a start and records the latest
end. The command does not invent durations for stages that have not run.

Every slot written here carries a provenance block with a monotonic-clock
duration; a slot without it was not measured by this command, and the report
gate rejects it. Stage boundaries owned by the scheduler keep a queue reference
so the crossing can be checked against real claims.
"""
import argparse
import fcntl
import json
import sys
import subprocess
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from phase_gate import STAGES  # noqa: E402

ALLOWED = STAGES + ("dedup", "evidence", "presentation")
SOURCE = "timing.py"


def now():
    return datetime.now().astimezone().isoformat(timespec="microseconds")


def update(path, mutate):
    with path.open("r+", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        manifest = json.loads(handle.read() or "{}")
        if not isinstance(manifest, dict):
            raise ValueError("manifest.json 必须是对象")
        timing = manifest.setdefault("timing", {})
        if not isinstance(timing, dict):
            raise ValueError("manifest.timing 必须是对象")
        slot = mutate(timing)
        handle.seek(0)
        handle.write(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
        handle.truncate()
        return slot


def slot_of(timing, stage):
    slot = timing.setdefault(stage, {})
    if not isinstance(slot, dict):
        raise ValueError(f"manifest.timing.{stage} 必须是对象")
    return slot


def stamp(path, stage, event):
    if stage not in ALLOWED:
        raise ValueError("未知阶段：" + stage)
    started = time.monotonic()

    def mutate(timing):
        slot = slot_of(timing, stage)
        if event == "start":
            if "startedAt" not in slot:
                slot["startedAt"] = now()
                slot["source"] = SOURCE
                slot["startMono"] = started
            return slot
        if not slot.get("startedAt"):
            raise ValueError(f"{stage} 还没有开始时间")
        slot["endedAt"] = now()
        slot["source"] = SOURCE
        slot["endMono"] = started
        if "startMono" in slot:
            slot["wallMs"] = round((started - slot["startMono"]) * 1000, 1)
        return slot

    return update(path, mutate)


def queue_boundary(path, stage, moment, task, attempt, worker):
    """Open or cross a stage whose start or end is owned by a queue claim."""
    from metrics import record

    def mutate(timing):
        slot = slot_of(timing, stage)
        origin = {"task": task, "attempt": attempt, "worker": worker}
        if moment == "claim" and "startedAt" not in slot:
            slot["startedAt"] = now()
            slot["source"] = SOURCE
            slot["boundary"] = "claimed"
            slot["claim"] = origin
        elif moment == "finish" and slot.get("startedAt") and "endedAt" not in slot:
            slot["endedAt"] = now()
            slot["source"] = SOURCE
            slot["boundary"] = "reclaimed"
            slot["reclaim"] = origin
            started = datetime.fromisoformat(slot["startedAt"])
            slot["wallMs"] = round((datetime.fromisoformat(slot["endedAt"]) - started).total_seconds() * 1000, 1)
            record(path.parent / "timing.metrics.jsonl", stage, None, "PASSED",
                   slotMs=slot["wallMs"], task=task, source=SOURCE)
        return slot

    return update(path, mutate)


def gaps(run, manifest):
    """Blocks that must stop the report: unmeasured stages and backfilled ones."""
    found, completed = [], []
    timing = manifest.get("timing") or {}
    for stage in ALLOWED:
        slot = timing.get(stage)
        if not isinstance(slot, dict):
            continue
        if slot.get("status") == "unknown":
            found.append(f"{stage} 记为 unknown：{slot.get('reason') or '无观测值'}")
        elif slot.get("source") != SOURCE or "startedAt" not in slot or "endedAt" not in slot:
            found.append(f"{stage} 无计时探针记录（source={slot.get('source') or '缺失'}）："
                         "手写时间戳不计入耗时报告")
        else:
            completed.append(stage)
    return found, completed


def summary(run, manifest):
    from metrics import summarize

    log = run / "timing.metrics.jsonl"
    events = summarize(log)["stages"]
    records = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    rows = []
    for stage in ALLOWED:
        slot = (manifest.get("timing") or {}).get(stage) or {}
        measured = slot.get("wallMs")
        observed = (events.get(stage) or {}).get("durationMs")
        observed = observed if isinstance(observed, (int, float)) else None
        tasks = [row for row in records if row.get('stage') == stage and row.get('task')]
        if tasks:
            observed = round(sum(row['durationMs'] for row in tasks if type(row.get('durationMs')) in (int, float)), 3)
        rows.append({"stage": stage,
                     "status": "measured" if slot.get("source") == SOURCE and slot.get("endedAt") else "unknown",
                     "wallMs": measured if isinstance(measured, (int, float)) else "unknown",
                     "observedMs": observed if observed is not None else "unknown",
                     "tasks": len({row['task'] for row in tasks}) if tasks else (events.get(stage) or {}).get("count", "unknown"),
                     "attempts": len(tasks) if tasks else (events.get(stage) or {}).get("count", "unknown"),
                     "retries": sum(row.get('attempt', 1) > 1 for row in tasks) if tasks else "unknown",
                     "failures": sum(row.get('status') != 'PASSED' for row in tasks) if tasks else "unknown"})
    measured_rows = [row for row in rows if row["status"] == "measured" and isinstance(row["wallMs"], (int, float))]
    slowest = max(measured_rows, key=lambda row: row["wallMs"], default=None)
    return {"stages": rows,
            "slowest": ({"stage": slowest["stage"], "wallMs": slowest["wallMs"]} if slowest else "unknown"),
            "note": "墙钟为调度区间；observedMs 为各阶段任务的实测累计，二者不等说明存在排队或空闲"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("command", choices=("stamp", "show", "run", "summary"))
    parser.add_argument("--stage")
    parser.add_argument("--event", choices=("start", "end"))
    parser.add_argument("--json", action="store_true", help="summary 输出机器可读 JSON")
    parser.add_argument("--exec", dest="argv", nargs=argparse.REMAINDER,
                        help="run 模式执行的实际命令；记录真实起止及退出状态")
    args = parser.parse_args()
    path = args.run.resolve() / "manifest.json"
    if not path.is_file():
        print(json.dumps({"status": "BLOCKED", "reason": "缺少 manifest.json"}, ensure_ascii=False))
        return 2
    try:
        if args.command == "run":
            if not args.stage or not args.argv:
                parser.error("run requires --stage and --exec COMMAND")
            command = args.argv[1:] if args.argv[:1] == ["--"] else args.argv
            stamp(path, args.stage, "start")
            started = time.monotonic()
            status = "ERROR"
            try:
                result = subprocess.run(command, check=False)
                status = "PASSED" if result.returncode == 0 else "FAILED"
                return result.returncode
            finally:
                slot = stamp(path, args.stage, "end")
                from metrics import record
                record(args.run / "timing.metrics.jsonl", args.stage, started, status,
                       slotMs=slot.get("wallMs"), source=SOURCE)
        if args.command == "show":
            manifest = json.loads(path.read_text(encoding="utf-8"))
            print(json.dumps(manifest.get("timing") or {}, ensure_ascii=False, indent=2))
            return 0
        if args.command == "summary":
            manifest = json.loads(path.read_text(encoding="utf-8"))
            report = summary(args.run.resolve(), manifest)
            if args.json:
                print(json.dumps(report, ensure_ascii=False, indent=2))
            else:
                print(f"{'阶段':<14}{'状态':<10}{'墙钟':>10}{'实测累计':>12}{'任务数':>8}")
                for row in report["stages"]:
                    wall = f"{row['wallMs'] / 1000:.1f}s" if isinstance(row["wallMs"], (int, float)) else "unknown"
                    seen = f"{row['observedMs'] / 1000:.1f}s" if isinstance(row["observedMs"], (int, float)) else "unknown"
                    print(f"{row['stage']:<14}{row['status']:<10}{wall:>10}{seen:>12}{str(row['tasks']):>8}")
                print("\n最慢阶段：" + (f"{report['slowest']['stage']} ({report['slowest']['wallMs'] / 1000:.1f}s)"
                                   if report["slowest"] != "unknown" else "unknown"))
            return 0
        if not args.stage or not args.event:
            parser.error("stamp 需要 --stage 和 --event")
        slot = stamp(path, args.stage, args.event)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({"status": "BLOCKED", "reason": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps({"status": "PASSED", "stage": args.stage, **slot}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
