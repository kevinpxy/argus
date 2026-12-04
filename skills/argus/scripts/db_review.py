"""端测前核对查库与造数清单：按规则放行，只把例外交人员处置。

例外有：金额或权限类用例的查库判定、造不出的前置（via=none）、跨端造数的配合端配置缺项与项目级授权、
有查库用例但 MySQL 配置缺项。无例外时直接写回执；有例外时输出待问人员的事项，人员回复后用 confirm 记录。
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
from ensure_run import mobile_fields, mysql_fields, web_fields

AUTHORIZATION = "data-authorization.json"
SENSITIVE = re.compile(r"金额|价格|单价|费用|余额|退款|支付|结算|扣款|计费|权限|越权|无权")
PLATFORM_NAMES = {"web": "Web 端", "mobile": "App 端"}
PARTNER_CONFIG = {"web": ("web-private.json", web_fields), "mobile": ("mobile-private.json", mobile_fields)}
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


def tested_platforms(run: Path) -> set[str]:
    return set((read_json(run / "manifest.json") or {}).get("platforms") or ["web"])


def cross_items(run: Path, checks: dict) -> list[dict]:
    """由被测端以外的一端走真实流程造的数据。"""
    tested = tested_platforms(run)
    return [{"caseId": cid, "index": item["index"], "platform": item["platform"],
             "role": item["role"], "tenant": item.get("tenant", "")}
            for cid, entry in checks.items() for item in entry.get("data") or []
            if item.get("via") in ("ui", "api") and item.get("platform") not in tested]


def unauthorized_platforms(run: Path, checks: dict) -> list[str]:
    """跨端造数涉及、但项目级授权未覆盖当前目标的配合端。"""
    project = project_dir(run)
    auth = read_json(project / AUTHORIZATION) if project else None
    granted = (auth.get("targets") or {}) if isinstance(auth, dict) else {}
    needed = sorted({item["platform"] for item in cross_items(run, checks)})
    return [p for p in needed if not (target_hash(project, p) and granted.get(p) == target_hash(project, p))]


def config_gaps(project: Path | None, name: str, fields) -> list[str]:
    """私有文件的缺失字段名；文件不存在时返回文件名。"""
    data = read_json(project / name) if project else None
    return fields(data) if isinstance(data, dict) else [name]


def account_keys(data: dict) -> set[tuple[str, str]]:
    """私有文件里有账号的 (role, tenant)；同组账号池优先于 accounts，与执行规划取账号的规则一致。"""
    pools = {(role, tenant): entries for role, tenants in (data.get("accountPools") or {}).items()
             if isinstance(tenants, dict) for tenant, entries in tenants.items()}
    legacy = {(role, (entry.get("tenant") or "") if isinstance(entry, dict) else "")
              for role, entry in (data.get("accounts") or {}).items()}
    return {key for key, entries in pools.items() if entries} | (legacy - set(pools))


def role_gaps(project: Path | None, platform: str, roles: set[tuple[str, str]]) -> list[str]:
    """造数所用角色在配合端没有账号时，按配置位置列出。"""
    data = read_json(project / PARTNER_CONFIG[platform][0]) if project else None
    if not isinstance(data, dict):
        return []
    return [f"accountPools.{role}.{tenant}" if tenant else f"accounts.{role}"
            for role, tenant in sorted(roles - account_keys(data))]


def partner_gaps(run: Path, checks: dict) -> dict:
    """跨端造数的配合端配置缺项，按端列出：私有文件字段缺项，以及造数所用角色没有账号。"""
    project = project_dir(run)
    roles: dict[str, set] = {}
    for item in cross_items(run, checks):
        roles.setdefault(item["platform"], set()).add((item["role"], item["tenant"]))
    return {p: gaps for p in sorted(roles)
            if (gaps := config_gaps(project, *PARTNER_CONFIG[p]) + role_gaps(project, p, roles[p]))}


def mysql_gaps(run: Path, checks: dict) -> dict:
    """有查库用例而 MySQL 配置不全时，列出缺项与受影响用例。"""
    required = sorted(cid for cid, e in checks.items() if e["level"] == "required")
    missing = config_gaps(project_dir(run), "mysql-private.json", mysql_fields) if required else []
    return {"missing": missing, "cases": required} if missing else {}


def config_platform(run: Path, checks: dict) -> str:
    """补配置时配置页的 --platform：覆盖被测端与配合端。"""
    involved = tested_platforms(run) | {i["platform"] for i in cross_items(run, checks)}
    return "both" if {"web", "mobile"} <= involved else next(iter(involved))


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


def question(pending: dict, platforms: list[str]) -> str:
    """交给人员的一段话：只列例外，每项说明要人做什么。配合端配置未填完时先请补配置，不先征求授权。"""
    lines = []
    if pending["sensitive"]:
        lines.append("以下金额或权限类用例的查库判定请过目，有误直接指出：")
        lines += [f"- {s['caseId']} {s['title']}：{'查库' if s['level'] == 'required' else '不查库'}（{s['reason']}）"
                  for s in pending["sensitive"]]
    if pending["none"]:
        lines.append("以下前置造不出，请提供一条已有记录的 ID，或回复跳过（该用例记 blocked）：")
        lines += [f"- {n['caseId']} 前置 {n['index'] + 1}「{n['precondition']}」：{n['reason']}" for n in pending["none"]]
    for p, fields in pending["config"].items():
        lines.append(f"{PLATFORM_NAMES[p]}跨端造数需要的配置未填完（缺 {'、'.join(fields)}）：请在本机配置页补齐后回复继续；"
                     f"不需要该端造数时回复跳过，相关前置改为其他来源或记 blocked。")
    if pending["mysql"]:
        db = pending["mysql"]
        lines.append(f"以下 {len(db['cases'])} 条用例需要查库，但 MySQL 配置未填完（缺 {'、'.join(db['missing'])}）："
                     f"请在本机配置页补齐后回复继续，或回复跳过（这些用例记 blocked）：{'、'.join(db['cases'])}")
    if platforms := [p for p in platforms if p not in pending["config"]]:
        names = "、".join(PLATFORM_NAMES[p] for p in platforms)
        lines.append(f"是否允许本项目在 {names}测试环境跨端造数（数据带运行前缀）？允许后本项目后续 run 不再询问，目标地址变化时重新询问。")
    return "\n".join(lines)


def pending_items(run: Path, checks: dict, ex: dict) -> dict:
    return {**ex, "config": partner_gaps(run, checks), "mysql": mysql_gaps(run, checks)}


def receipt_for(run: Path, cases: list[dict], checks: dict, ex: dict) -> dict:
    return {"schemaVersion": 2, "casesHash": digest(cases), "checksHash": file_hash(safe_path(run, DB_CHECKS)),
            "exceptionsHash": digest(ex), "exceptions": ex, "dataAuthorized": cross_items(run, checks)}


def check(run: Path, cases: list[dict]) -> tuple[int, dict]:
    """无待处置例外时写回执；人员已确认过同一组例外时沿用其确认。"""
    checks = load_db_checks(run)
    ex = exceptions(cases, checks)
    platforms = unauthorized_platforms(run, checks)
    pending = pending_items(run, checks, ex)
    prior = read_json(safe_path(run, DB_REVIEW)) or {}
    confirmation = prior.get("confirmation") if prior.get("pendingHash") == digest(pending) else None
    if platforms or any(pending.values()) and not confirmation:
        return 3, {"schemaVersion": 1, "status": "NEEDS_CONFIRMATION", "exceptions": ex,
                   "unauthorizedPlatforms": platforms, "missingConfig": pending["config"], "mysql": pending["mysql"],
                   "configPlatform": config_platform(run, checks), "question": question(pending, platforms)}
    receipt = {**receipt_for(run, cases, checks, ex), "pendingHash": digest(pending), "confirmation": confirmation}
    write_json_atomic(safe_path(run, DB_REVIEW), receipt)
    return 0, {"schemaVersion": 1, "status": "READY",
               "required": sorted(cid for cid, e in checks.items() if e["level"] == "required"),
               "dataAuthorized": receipt["dataAuthorized"], "mysql": pending["mysql"]}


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
                      {**receipt_for(run, cases, checks, ex), "pendingHash": digest(pending_items(run, checks, ex)),
                       "confirmation": {"actorType": "human", **record}})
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
