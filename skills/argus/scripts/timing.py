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
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from phase_gate import STAGES  # noqa: E402

ALLOWED = STAGES + ("evidence", "presentation", "cleanup", "designTotal")
SOURCE = "timing.py"


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _ts(value):
    return datetime.fromisoformat(value).timestamp()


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


def _union_ms(segments):
    spans = sorted((_ts(s["startedAt"]), _ts(s["endedAt"])) for s in segments)
    total, edge = 0.0, None
    for a, b in spans:
        a = a if edge is None else max(a, edge)
        if b > a:
            total += b - a
        edge = b if edge is None else max(edge, b)
    return round(total * 1000, 1)


def fold(slot):
    """Derive the stage-level view from its segments; segments are the record."""
    segments = slot.get("segments") or []
    for stale in ("startMono", "endMono"):
        slot.pop(stale, None)
    if not segments:
        return slot
    slot["startedAt"] = min((s["startedAt"] for s in segments), key=_ts)
    if all(s.get("endedAt") for s in segments):
        slot["endedAt"] = max((s["endedAt"] for s in segments), key=_ts)
        only = segments[0] if len(segments) == 1 else None
        slot["wallMs"] = only["wallMs"] if only and "wallMs" in only else _union_ms(segments)
    else:
        slot.pop("endedAt", None)
        slot.pop("wallMs", None)
    return slot


def merge_segment(timing, stage, key, segment, **fields):
    """Add or refresh one measured interval of a stage without erasing the others.

    Every writer (stamp, run, scheduler, generation, render) goes through here, so a
    later round or a different probe can never replace what was already measured.
    """
    slot = slot_of(timing, stage)
    segments = slot.setdefault("segments", [])
    if not segments and slot.get("source") == SOURCE and slot.get("startedAt"):
        segments.append({"key": "legacy", **{k: slot[k] for k in ("startedAt", "endedAt", "wallMs") if k in slot}})
    for index, existing in enumerate(segments):
        if existing.get("key") == key:
            segments[index] = {**existing, **segment, "key": key}
            break
    else:
        segments.append({"key": key, **segment})
    slot.update(source=SOURCE, **fields)
    return fold(slot)


def _open_stamp(slot):
    return next((s for s in reversed(slot.get("segments") or [])
                 if s["key"].split(":")[0] in ("stamp", "legacy") and not s.get("endedAt")), None)


def stamp(path, stage, event):
    if stage not in ALLOWED:
        raise ValueError("未知阶段：" + stage)
    mono = time.monotonic()

    def mutate(timing):
        slot = slot_of(timing, stage)
        if event == "start":
            if _open_stamp(slot) is None:
                count = sum(s["key"].startswith("stamp:") for s in slot.get("segments") or [])
                merge_segment(timing, stage, f"stamp:{count + 1}", {"startedAt": now(), "startMono": mono})
            return slot
        opened = _open_stamp(slot)
        if opened is None:
            raise ValueError(f"{stage} 还没有开始时间")
        closed = {"endedAt": now(), "endMono": mono}
        if "startMono" in opened:
            closed["wallMs"] = round((mono - opened["startMono"]) * 1000, 1)
        return merge_segment(timing, stage, opened["key"], closed)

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


def _usage_ms(rows, key):
    seen = [r["usage"][key] for r in rows
            if isinstance(r.get("usage"), dict) and isinstance(r["usage"].get(key), (int, float))]
    return round(sum(seen) * 1000, 3) if seen else "unknown"


def _intervals(slot):
    segments = slot.get("segments") or [slot]
    return [(_ts(seg["startedAt"]), _ts(seg["endedAt"])) for seg in segments
            if seg.get("startedAt") and seg.get("endedAt")]


def _covered_ms(spans, low, high):
    total, edge = 0.0, low
    for a, b in sorted((max(a, low), min(b, high)) for a, b in spans):
        if b > max(a, edge):
            total += b - max(a, edge)
        edge = max(edge, b)
    return round(total * 1000, 1)


def summary(run, manifest):
    from metrics import summarize

    log = run / "timing.metrics.jsonl"
    events = summarize(log)["stages"]
    records = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    timing = manifest.get("timing") or {}
    rows = []
    for stage in ALLOWED:
        slot = timing.get(stage) or {}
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
                     "workerMs": _usage_ms(tasks, "workerSeconds"),
                     "idleMs": _usage_ms(tasks, "agentIdleSeconds"),
                     "queueMs": _usage_ms(tasks, "queueSeconds"),
                     "segments": len(slot.get("segments") or []) or ("unknown" if not slot else 1),
                     "tasks": len({row['task'] for row in tasks}) if tasks else (events.get(stage) or {}).get("count", "unknown"),
                     "attempts": len(tasks) if tasks else (events.get(stage) or {}).get("count", "unknown"),
                     "retries": sum(row.get('attempt', 1) > 1 for row in tasks) if tasks else "unknown",
                     "failures": sum(row.get('status') != 'PASSED' for row in tasks) if tasks else "unknown"})
    envelope = next(row for row in rows if row["stage"] == "designTotal")
    total = envelope["wallMs"] if envelope["status"] == "measured" else "unknown"
    stages = [row for row in rows if row["stage"] != "designTotal" and row["status"] == "measured"
              and isinstance(row["wallMs"], (int, float))]
    ranking = [{"stage": row["stage"], "wallMs": row["wallMs"],
                "share": round(row["wallMs"] / total, 3) if isinstance(total, (int, float)) and total else "unknown"}
               for row in sorted(stages, key=lambda row: row["wallMs"], reverse=True)]
    uncovered = "unknown"
    if isinstance(total, (int, float)):
        outer = timing["designTotal"]
        spans = [span for row in stages for span in _intervals(timing[row["stage"]])]
        uncovered = round(total - _covered_ms(spans, _ts(outer["startedAt"]), _ts(outer["endedAt"])), 1)
    return {"stages": rows,
            "designTotalMs": total,
            "uncoveredMs": uncovered,
            "ranking": ranking,
            "slowest": ({"stage": ranking[0]["stage"], "wallMs": ranking[0]["wallMs"]} if ranking else "unknown"),
            "note": "墙钟为调度区间并集；observedMs 为各任务实测累计，worker/idle/queue 取调度 usage；"
                    "uncoveredMs = 设计总耗时 − 各阶段区间并集，即主 Agent 编排与人工等待；缺数据保持 unknown"}


def run_measured(path, run, stage, command):
    """Run the real command; timing is best effort and never changes what runs or its exit code."""
    def warn(exc):
        print(f"timing.py: 计时未记录（{stage}）：{exc}", file=sys.stderr)

    timed = False
    try:
        if not path.is_file():
            raise ValueError("缺少 manifest.json")
        stamp(path, stage, "start")
        timed = True
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        warn(exc)
    started = time.monotonic()
    status = "ERROR"
    try:
        result = subprocess.run(command, check=False)
        status = "PASSED" if result.returncode == 0 else "FAILED"
        return result.returncode
    finally:
        if timed:
            try:
                stamp(path, stage, "end")
                from metrics import record
                record(run / "timing.metrics.jsonl", stage, started, status,
                       slotMs=round((time.monotonic() - started) * 1000, 1), source=SOURCE)
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                warn(exc)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("command", choices=("stamp", "show", "run", "summary", "gaps"))
    parser.add_argument("--stage")
    parser.add_argument("--event", choices=("start", "end"))
    parser.add_argument("--json", action="store_true", help="summary 输出机器可读 JSON")
    parser.add_argument("--exec", dest="argv", nargs=argparse.REMAINDER,
                        help="run 模式执行的实际命令；记录真实起止及退出状态")
    args = parser.parse_args()
    path = args.run.resolve() / "manifest.json"
    if not path.is_file() and args.command != "run":
        print(json.dumps({"status": "BLOCKED", "reason": "缺少 manifest.json"}, ensure_ascii=False))
        return 2
    try:
        if args.command == "run":
            if not args.stage or not args.argv:
                parser.error("run requires --stage and --exec COMMAND")
            command = args.argv[1:] if args.argv[:1] == ["--"] else args.argv
            return run_measured(path, args.run, args.stage, command)
        if args.command == "show":
            manifest = json.loads(path.read_text(encoding="utf-8"))
            print(json.dumps(manifest.get("timing") or {}, ensure_ascii=False, indent=2))
            return 0
        if args.command == "gaps":
            manifest = json.loads(path.read_text(encoding="utf-8"))
            found, completed = gaps(args.run.resolve(), manifest)
            print(json.dumps({"status": "BLOCKED" if found else "PASSED", "gaps": found,
                              "measured": completed}, ensure_ascii=False))
            return 2 if found else 0
        if args.command == "summary":
            manifest = json.loads(path.read_text(encoding="utf-8"))
            report = summary(args.run.resolve(), manifest)
            if args.json:
                print(json.dumps(report, ensure_ascii=False, indent=2))
            else:
                def secs(value):
                    return f"{value / 1000:.1f}s" if isinstance(value, (int, float)) else "unknown"

                print(f"{'阶段':<14}{'状态':<10}{'墙钟':>10}{'实测累计':>10}{'worker':>10}{'空闲':>9}{'排队':>9}{'任务':>8}")
                for row in report["stages"]:
                    print(f"{row['stage']:<14}{row['status']:<10}{secs(row['wallMs']):>10}{secs(row['observedMs']):>10}"
                          f"{secs(row['workerMs']):>10}{secs(row['idleMs']):>9}{secs(row['queueMs']):>9}"
                          f"{str(row['tasks']):>8}")
                print(f"\n设计总耗时：{secs(report['designTotalMs'])}；"
                      f"未覆盖（主 Agent 编排/人工等待）：{secs(report['uncoveredMs'])}")
                for item in report["ranking"][:3]:
                    share = item["share"] if item["share"] == "unknown" else f"{item['share']:.0%}"
                    print(f"  最慢 {item['stage']}：{secs(item['wallMs'])}（占总耗时 {share}）")
                if not report["ranking"]:
                    print("最慢阶段：unknown")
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
