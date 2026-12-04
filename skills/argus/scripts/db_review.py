"""端测前核对查库与造数清单：按规则放行，只把例外交人员处置。

例外有三类：金额或权限类用例的查库判定、造不出的前置（via=none）、尚未获项目级授权的跨端造数。
无例外时直接写回执；有例外时输出待问人员的事项，人员回复后用 confirm 记录。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

from common import digest, file_hash, run_layout, safe_path, write_json_atomic
from case_contract import DB_CHECKS, DB_REVIEW
from lifecycle import approved_cases
from phase_gate import db_check_gaps, load_db_checks, read_json

AUTHORIZATION = "data-authorization.json"
SENSITIVE = re.compile(r"金额|价格|单价|费用|余额|退款|支付|结算|扣款|计费|权限|越权|无权")
TARGET_URL = {"web": ("web-private.json", lambda d: d.get("baseUrl")),
              "mobile": ("mobile-private.json", lambda d: (d.get("service") or {}).get("baseUrl"))}


def project_dir(run: Path) -> Path | None:
    value = ((read_json(run_layout.path(run, "config")) or {}).get("sources") or {}).get("projectDir")
    return Path(value) if value else None


def target_hash(project: Path | None, platform: str) -> str | None:
    """配合端目标地址的指纹；地址未填时为 None，授权随之不成立。"""
    name, url = TARGET_URL[platform]
    data = read_json(project / name) if project else None
    value = url(data) if isinstance(data, dict) else None
    return hashlib.sha256(value.encode()).hexdigest() if isinstance(value, str) and value.strip() else None


def cross_items(run: Path, checks: dict) -> list[dict]:
    """由被测端以外的一端走真实流程造的数据。"""
    tested = set((read_json(run / "manifest.json") or {}).get("platforms") or ["web"])
    return [{"caseId": cid, "index": item["index"], "platform": item["platform"]}
            for cid, entry in checks.items() for item in entry.get("data") or []
            if item.get("via") in ("ui", "api") and item.get("platform") not in tested]


def unauthorized_platforms(run: Path, checks: dict) -> list[str]:
    """跨端造数涉及、但项目级授权未覆盖当前目标的配合端。"""
    project = project_dir(run)
    auth = read_json(project / AUTHORIZATION) if project else None
    granted = (auth.get("targets") or {}) if isinstance(auth, dict) else {}
    needed = sorted({item["platform"] for item in cross_items(run, checks)})
    return [p for p in needed if not (target_hash(project, p) and granted.get(p) == target_hash(project, p))]


def exceptions(cases: list[dict], checks: dict) -> dict:
    """须经人员表态的例外：金额/权限类用例的查库判定，以及造不出的前置。"""
    sensitive = [{"caseId": c["caseId"], "title": c["title"], "level": checks[c["caseId"]]["level"],
                  "reason": checks[c["caseId"]]["reason"]}
                 for c in cases
                 if SENSITIVE.search(" ".join([c["title"], *(a["expected"] for a in c["assertions"])]))]
    missing = [{"caseId": c["caseId"], "index": item["index"],
                "precondition": c["fixtures"][item["index"]],
                "reason": item["entry"]}
               for c in cases for item in checks[c["caseId"]].get("data") or [] if item.get("via") == "none"]
    return {"sensitive": sensitive, "none": missing}


def question(ex: dict, platforms: list[str]) -> str:
    """交给人员的一段话：只列例外，每项说明要人做什么。"""
    lines = []
    if ex["sensitive"]:
        lines.append("以下金额或权限类用例的查库判定请过目，有误直接指出：")
        lines += [f"- {s['caseId']} {s['title']}：{'查库' if s['level'] == 'required' else '不查库'}（{s['reason']}）"
                  for s in ex["sensitive"]]
    if ex["none"]:
        lines.append("以下前置造不出，请提供一条已有记录的 ID，或回复跳过（该用例记 blocked）：")
        lines += [f"- {n['caseId']} 前置 {n['index'] + 1}「{n['precondition']}」：{n['reason']}" for n in ex["none"]]
    if platforms:
        names = "、".join({"web": "Web 端", "mobile": "App 端"}[p] for p in platforms)
        lines.append(f"是否允许本项目在 {names}测试环境跨端造数（数据带运行前缀）？允许后本项目后续 run 不再询问，目标地址变化时重新询问。")
    return "\n".join(lines)


def receipt_for(run: Path, cases: list[dict], checks: dict, ex: dict) -> dict:
    return {"schemaVersion": 2, "casesHash": digest(cases), "checksHash": file_hash(safe_path(run, DB_CHECKS)),
            "exceptionsHash": digest(ex), "exceptions": ex, "dataAuthorized": cross_items(run, checks)}


def check(run: Path, cases: list[dict]) -> tuple[int, dict]:
    """无待处置例外时写回执；人员已确认过同一组例外时沿用其确认。"""
    checks = load_db_checks(run)
    ex = exceptions(cases, checks)
    platforms = unauthorized_platforms(run, checks)
    prior = read_json(safe_path(run, DB_REVIEW)) or {}
    confirmation = prior.get("confirmation") if prior.get("exceptionsHash") == digest(ex) else None
    if platforms or (ex["sensitive"] or ex["none"]) and not confirmation:
        return 3, {"schemaVersion": 1, "status": "NEEDS_CONFIRMATION", "exceptions": ex,
                   "unauthorizedPlatforms": platforms, "question": question(ex, platforms)}
    receipt = {**receipt_for(run, cases, checks, ex), "confirmation": confirmation}
    write_json_atomic(safe_path(run, DB_REVIEW), receipt)
    return 0, {"schemaVersion": 1, "status": "READY",
               "required": sorted(cid for cid, e in checks.items() if e["level"] == "required"),
               "dataAuthorized": receipt["dataAuthorized"]}


def confirm(run: Path, cases: list[dict], args) -> tuple[int, dict]:
    """记录人员对当前例外的表态；--authorize-cross 同时写入项目级跨端造数授权。"""
    raw = safe_path(run, args.raw)
    if not raw.is_file():
        raise ValueError(f"人员原始回复须先保存在 run 内：{args.raw}")
    record = {"actor": args.actor, "recordedAt": args.recorded_at, "sourceRef": args.source_ref,
              "rawRef": args.raw, "rawHash": file_hash(raw)}
    checks = load_db_checks(run)
    if args.authorize_cross:
        project = project_dir(run)
        platforms = sorted({i["platform"] for i in cross_items(run, checks)})
        targets = {p: target_hash(project, p) for p in platforms}
        if not project or not all(targets.values()):
            raise ValueError("配合端目标地址未填写，无法授权跨端造数：" + "、".join(p for p, h in targets.items() if not h))
        auth = read_json(project / AUTHORIZATION) or {}
        write_json_atomic(project / AUTHORIZATION, {
            "schemaVersion": 1, "decision": "allow-cross-platform-data",
            "targets": {**(auth.get("targets") or {}), **targets}, **record})
    ex = exceptions(cases, checks)
    write_json_atomic(safe_path(run, DB_REVIEW),
                      {**receipt_for(run, cases, checks, ex), "confirmation": {"actorType": "human", **record}})
    return check(run, cases)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    sub = parser.add_subparsers(dest="command")
    done = sub.add_parser("confirm", help="记录人员对例外的回复")
    done.add_argument("--raw", required=True, help="run 内保存的人员原始回复")
    done.add_argument("--actor", required=True)
    done.add_argument("--recorded-at", required=True, help="带时区时间")
    done.add_argument("--source-ref", required=True, help="消息或审批记录引用")
    done.add_argument("--authorize-cross", action="store_true", help="人员同意本项目跨端造数")
    args = parser.parse_args(argv)
    run = args.run.resolve()
    try:
        cases = approved_cases(run, read_json(run / "manifest.json") or {})
        gaps = db_check_gaps(cases, load_db_checks(run))
    except (ValueError, KeyError, TypeError, OSError) as exc:
        cases, gaps = [], ["用例未批准，不能核对查库与造数清单：" + str(exc)]
    if gaps:
        print(json.dumps({"schemaVersion": 1, "status": "BLOCKED", "gaps": gaps}, ensure_ascii=False, indent=2))
        return 2
    try:
        code, out = confirm(run, cases, args) if args.command == "confirm" else check(run, cases)
    except ValueError as exc:
        code, out = 2, {"schemaVersion": 1, "status": "BLOCKED", "gaps": [str(exc)]}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())
