#!/usr/bin/env python3
"""Argus 阶段门禁检查：核对过程证据是否存在且自洽。

用法：
    python3 phase_gate.py <runDir> --phase design|target|review|publish|scripts|cases|execution|delivery|report

退出码：0 = PASSED，2 = BLOCKED，1 = 参数或文件读取错误。
只读检查，不写任何文件；不改动 run 快照。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from zipfile import BadZipFile

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "setup-argus/scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "bug-reporter" / "scripts"))
from common import digest, file_hash, run_layout, safe_path
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mobile-e2e-test/scripts/harness"))
from mobile_kit import mobile_check_gaps
from case_contract import (DB_CHECKS, DB_REVIEW, case_format, load_cases,
                           norm_text, review_artifact_matches, review_artifacts, summary, verify_survey)
from publish_view import DISPLAY_REGRESSION_SKIP, publish
from case_reuse import evaluate_reuse, verify_import_unchanged_receipt, verify_reused_case_review_receipt

LOCAL_HOSTS = re.compile(r"https?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0)(?::\d+)?")
URL_HOST = re.compile(r"https?://([^/\s\"'`)]+)")
GIT_REVISION = re.compile(r"@([0-9a-fA-F]{7,40})$")
NO_SOURCE_SKIP = re.compile(r"无源码|没有源码|读不到源码|无法读取源码|缺少源码|未提供源码")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
STAGES = ("targetProbe", "exploration", "generation", "caseReview", "execution", "diagnosis", "publish")
FORMAL_ARTIFACTS = ("formal/results.json", "cases/formal/findings.json")
RAW_OUTPUTS = {"web": "playwrightResults", "mobile": "appiumResults"}  # 平台 → 路径表 key
PLATFORMS = set(RAW_OUTPUTS)
APPIUM_OUTCOMES = {"passed", "failed", "error", "skipped", "blocked"}


def appium_raw_gaps(raw) -> list[str]:
    """appium-results.json 结构：{schemaVersion:1, runs:[{startedAt, tests:[{caseId,nodeId,outcome}]}]}。"""
    if not isinstance(raw, dict) or raw.get("schemaVersion") != 1:
        return ["appium-results.json 需要 schemaVersion 1"]
    runs = raw.get("runs")
    if not isinstance(runs, list) or not runs:
        return ["appium-results.json 的 runs 为空（没有真实 runner 执行记录）"]
    gaps = []
    for i, run in enumerate(runs):
        tests = run.get("tests") if isinstance(run, dict) else None
        if not (isinstance(run, dict) and run.get("startedAt") and isinstance(tests, list) and tests):
            gaps.append(f"runs[{i}] 缺 startedAt 或 tests")
            continue
        for test in tests:
            case_id = test.get("caseId") if isinstance(test, dict) else None
            if not (case_id and test.get("nodeId") and test.get("outcome") in APPIUM_OUTCOMES):
                gaps.append(f"runs[{i}] 测试记录缺 caseId/nodeId 或 outcome 无效：{case_id or '<no-id>'}")
            elif test["outcome"] == "blocked" and not test.get("blockedReason"):
                gaps.append(f"{case_id}: blocked 缺 blockedReason")
            elif "uiDriverUsed" in test and type(test["uiDriverUsed"]) is not bool:
                gaps.append(f"{case_id}: uiDriverUsed 必须为 boolean")
            elif "requiredChecks" in test or "assertionChecks" in test:
                gaps.extend(f"{case_id}: {gap}" for gap in mobile_check_gaps(test))
    return gaps


def interaction_review_gaps(run_dir, raw, *, bug_fingerprints=None, report_text=None):
    """只核对宿主观察回执；UI 是否异常由观察者结合动作和画面判断。"""
    attempts = {digest(test): test for run in raw["runs"] for test in run["tests"]
                if test.get("uiDriverUsed") is True}
    expected = set(attempts)
    if not expected:
        return []
    ref = run_layout.rel(run_dir, "interactionReview")
    receipt = read_json(run_dir / ref)
    if not (isinstance(receipt, dict) and receipt.get("schemaVersion") == 1
            and isinstance(receipt.get("reviews"), list)):
        return [f"缺少有效 {ref}（新移动 UI attempt 需要宿主主动观察）"]
    gaps, covered = [], set()

    def text(value):
        return isinstance(value, str) and bool(value.strip())

    def texts(values, *, empty=False):
        return isinstance(values, list) and (empty or bool(values)) and all(text(v) for v in values)

    def evidence(values, *, empty=False):
        if not texts(values, empty=empty):
            return False
        try:
            return all(v != ref and safe_path(run_dir, v).is_file() for v in values)
        except ValueError:
            return False

    def visual_refs(values):
        return {v for v in values if safe_path(run_dir, v).suffix.lower()
                in {".png", ".jpg", ".jpeg", ".webp", ".mp4", ".mov", ".webm", ".mkv"}
                and safe_path(run_dir, v).stat().st_size > 0}

    def belongs_to_attempt(ref, attempt):
        media = attempt.get("evidence") or {}
        if not isinstance(media, dict):
            media = {}
        if ref in (media.get("video"), media.get("screenshot")):
            return True
        directory = attempt.get("evidenceDir")
        if directory:
            try:
                return safe_path(run_dir, ref).is_relative_to(safe_path(run_dir, directory))
            except ValueError:
                pass
        return False

    for i, review in enumerate(receipt["reviews"]):
        label = f"{ref} reviews[{i}]"
        if not isinstance(review, dict):
            gaps.append(f"{label}: 需要对象")
            continue
        hashes = review.get("attemptHashes")
        if not (texts(hashes) and all(HEX64.fullmatch(h) for h in hashes)):
            gaps.append(f"{label}: attemptHashes 需要 raw attempt digest")
        else:
            if len(set(hashes)) != len(hashes) or covered.intersection(hashes):
                gaps.append(f"{label}: attempt 重复观察")
            if set(hashes) - expected:
                gaps.append(f"{label}: attemptHashes 与本轮 UI 原始记录不符")
            covered.update(hashes)
        status = review.get("status")
        if status not in ("normal", "findings", "unreviewable"):
            gaps.append(f"{label}: status 必须为 normal/findings/unreviewable")
        if not all(text(review.get(key)) for key in ("reviewer", "scope")):
            gaps.append(f"{label}: 缺 reviewer 或同一路由/状态的 scope")
        if not all(texts(review.get(key)) for key in ("actions", "observations")):
            gaps.append(f"{label}: 缺具体 actions/observations")
        refs = review.get("evidenceRefs")
        visuals = set()
        if not evidence(refs, empty=status == "unreviewable"):
            gaps.append(f"{label}: evidenceRefs 缺少已有且安全的证据文件")
        else:
            visuals = visual_refs(refs)
            if status in ("normal", "findings") and texts(hashes):
                for attempt_hash in set(hashes).intersection(expected):
                    if not any(belongs_to_attempt(v, attempts[attempt_hash]) for v in visuals):
                        gaps.append(f"{label}: UI attempt 缺关联的非空画面证据：{attempt_hash}")
        limitations = review.get("limitations")
        if not texts(limitations, empty=status != "unreviewable"):
            gaps.append(f"{label}: limitations 无效，unreviewable 必须说明具体限制")
        elif report_text is not None:
            for limitation in limitations:
                if limitation not in report_text:
                    gaps.append(f"报告未披露观察限制：{limitation}")
        findings = review.get("findings")
        if not isinstance(findings, list) or (status == "findings") != bool(findings):
            gaps.append(f"{label}: findings 与观察状态不一致")
            continue
        for finding in findings:
            if not (isinstance(finding, dict) and finding.get("status") in ("confirmed", "pending")
                    and text(finding.get("observation")) and evidence(finding.get("evidenceRefs"))):
                gaps.append(f"{label}: finding 缺 status/observation/已有 evidenceRefs")
                continue
            if not visual_refs(finding["evidenceRefs"]).intersection(visuals):
                gaps.append(f"{label}: finding 缺本组观察的画面证据")
            if finding["status"] == "confirmed":
                fingerprint = finding.get("bugFingerprint")
                if not isinstance(fingerprint, str) or not HEX64.fullmatch(fingerprint):
                    gaps.append(f"{label}: confirmed finding 缺 bugFingerprint")
                elif bug_fingerprints is not None and fingerprint not in bug_fingerprints:
                    gaps.append(f"{label}: confirmed finding 未纳入本 run 缺陷交付：{fingerprint}")
            elif report_text is not None and finding["observation"] not in report_text:
                gaps.append(f"报告未披露待确认观察：{finding['observation']}")
    missing = expected - covered
    if missing:
        gaps.append(f"{ref}: 缺少 {len(missing)} 个 UI attempt 的宿主观察")
    return gaps


def final_status(tests):
    """先失败后通过：失败的脚本版本均未出现在最后通过的版本中，算脚本修复后通过（passed），否则 flaky。"""
    last = tests[-1]["outcome"]
    failed = [t.get("scriptHash") for t in tests if t["outcome"] in ("failed", "error")]
    if last == "passed" and failed:
        final = tests[-1].get("scriptHash")
        return "passed" if final and all(h and h != final for h in failed) else "flaky"
    return last


ATTRIBUTION_WORDS = ("产品缺陷", "环境问题", "数据问题", "待复现")


def failed_case_report_gaps(items, text) -> list[str]:
    """每条最终失败的用例在 report.md 中须有一行同时写出用例编号与归因，供人工复测。"""
    lines = text.splitlines()
    failed = [item.get("caseId") or "<no-id>" for item in items if item.get("status") == "failed"]
    missing = [cid for cid in failed
               if not any(cid in line and any(w in line for w in ATTRIBUTION_WORDS) for line in lines)]
    return ["report.md 未写明失败用例归因：" + "、".join(missing)] if missing else []


PRECONDITION_KINDS = {"data", "state"}
PRECONDITION_SOURCES = {"ui", "api", "fixture", "sql"}
PRECONDITION_PLATFORMS = {"web", "mobile"}
# state 只给会话/页面状态；明确依赖业务记录的前置必须标 data，不能用 stateReasons 绕过
DATA_PRECONDITION = re.compile(r"存在|命中|记录|负责|归属|审批|各有\s*\d+\s*条|库中|权限外")
STRONG_DATA_PRECONDITION = re.compile(r"负责|归属|各有\s*\d+\s*条|命中\s*\d+\s*条|存在.{0,12}\d+\s*条|库中|权限外")
STATE_PRECONDITION = re.compile(r"登录|打开|进入|页面|首次|尚未|未搜索|输入框|视口|网络|接口|慢响应|弱网|超时|异常|"
                                r"相似度为|阈值为|名称为|为空")
PRECONDITION_ANNOTATION = "argus-precondition"
ACTOR_ANNOTATION = "argus-actor"
MULTI_INSTANCE_SIGNAL = re.compile(
    r"会签|或签|加签|转签|多人节点|多人审批|多人协作|同角色多|多实例|"
    r"不同账号|不同用户|多个账号|多个用户|两个账号|两名|两位|"
    r"(?:另一|其他)(?:个|名|位)?(?:账号|用户|审批人|审核人|复核人|成员|管理员|处理人|操作员)|"
    r"他人|非本人|越权|跨账号|并发编辑|同时编辑|同时操作|同时审批|"
    r"[甲乙丙丁](?:、|和|与|及)[甲乙丙丁]|(?<![A-Za-z])[A-D](?:、|和|与|及)[A-D](?![A-Za-z])"
)
NUMBERED_ACTOR = re.compile(
    r"(审批人|审核人|复核人|申请人|发起人|用户|账号|成员|管理员|销售|客服|采购员|财务|店长|操作员)\s*([1-9一二三四AB甲乙丙丁])"
)
ROLE_GROUPS = (
    ("发起/申请方", re.compile(r"发起人|申请人|提交人|创建人|报销人|请假人|下单人|买家|普通用户")),
    ("审批/复核方", re.compile(r"审批人|审核人|复核人|签批人")),
    ("抄送/通知方", re.compile(r"抄送人|知会人|被通知人")),
    ("管理/配置方", re.compile(r"系统管理员|超级管理员|超管|管理员|流程配置人|运营人员")),
    ("处理/经办方", re.compile(r"处理人|经办人|被转交人|被指派人|受让人|财务|卖家|商家|供应商")),
)
SCRIPT_DEFECT_DIAGNOSIS = re.compile(
    r"脚本未滚完|未滚完列表|没有滚完|只看首屏|脚本只读取|只读取当前可见|未翻页|"
    r"定位器?过宽|定位器?(?:错误|失效|匹配多个)|等待(?:条件)?(?:提前|不足)|观察窗口短于|"
    r"(?:分类|归因)\s*[:：]\s*(?:测试脚本|脚本问题|脚本缺陷)"
)


def precondition_kind_gaps(cases, tasks) -> list[str]:
    """每条有前置的用例逐条标注 data（依赖特定业务记录）或 state（会话/页面状态）。"""
    fixtures = {case["caseId"]: case.get("fixtures") or [] for case in cases}
    gaps = []
    for task in tasks:
        kinds = task.get("preconditionKinds", {})
        if not isinstance(kinds, dict) or not set(kinds) <= set(task.get("caseIds") or []):
            gaps.append(f"{task.get('taskId')}: preconditionKinds 必须关联本任务用例")
            continue
        for cid in task.get("caseIds") or []:
            count = len(fixtures.get(cid, []))
            declared = kinds.get(cid, [])
            if not (isinstance(declared, list) and len(declared) == count
                    and all(kind in PRECONDITION_KINDS for kind in declared)):
                gaps.append(f"{cid}: preconditionKinds 须为 {count} 条前置逐条标注 data 或 state")
                continue
            reasons = (task.get("stateReasons") or {}).get(cid) or {}
            for index, (text, kind) in enumerate(zip(fixtures.get(cid, []), declared)):
                if kind != "state":
                    continue
                s = str(text)
                has_data = bool(DATA_PRECONDITION.search(s))
                has_state = bool(STATE_PRECONDITION.search(s))
                must_be_data = bool(STRONG_DATA_PRECONDITION.search(s)) or (has_data and not has_state)
                if must_be_data:
                    gaps.append(f"{cid}: 前置 {index}「{text}」依赖特定业务记录，须标 data（不能用 stateReasons 改标 state）；"
                                f"请造数或只读查库写该用例的前置记录，缺数据记 blocked")
                    continue
                reason = reasons.get(str(index)) if isinstance(reasons, dict) else None
                plain_state = has_state and not has_data
                if not plain_state and not (isinstance(reason, str) and reason.strip()):
                    gaps.append(f"{cid}: 前置 {index}「{text}」不像单纯的会话/页面状态，标 data；"
                                f"确属状态时在 stateReasons.{cid}.\"{index}\" 写明理由")
    return gaps


DB_LEVELS = {"required", "na"}


def load_db_checks(run_dir) -> dict:
    """cases/db-checks.json 的 checks 映射；文件缺失或格式错误返回空映射，由 scripts 门禁报缺口。"""
    data = read_json(safe_path(Path(run_dir), DB_CHECKS))
    checks = data.get("checks") if isinstance(data, dict) else None
    return checks if isinstance(checks, dict) else {}


DATA_VIA = {"ui", "api", "sql", "none"}


def case_text(case) -> str:
    """拼接用例标题、前置、步骤与预期文本，供角色识别与别名校验复用。"""
    parts = [str(case.get("title") or "")]
    parts.extend(str(x) for x in case.get("fixtures") or case.get("preconditions") or [])
    for step in case.get("steps") or []:
        parts.append(str(step.get("action", "")) if isinstance(step, dict) else str(step))
    for item in case.get("assertions") or case.get("expected") or []:
        parts.append(str(item.get("expected", "")) if isinstance(item, dict) else str(item))
    return "\n".join(parts)


def multi_actor_signal(case) -> str | None:
    """从前置、步骤、预期识别多角色或同角色多实例信号；命中时返回触发依据。"""
    text = case_text(case)
    hit = MULTI_INSTANCE_SIGNAL.search(text)
    if hit:
        return hit.group(0)
    by_role: dict[str, list[str]] = {}
    for role, suffix in NUMBERED_ACTOR.findall(text):
        seen = by_role.setdefault(role, [])
        if suffix not in seen:
            seen.append(suffix)
        if len(seen) >= 2:
            return f"{role}{seen[0]}、{role}{seen[1]}"
    groups = [name for name, pattern in ROLE_GROUPS if pattern.search(text)]
    if len(groups) >= 2:
        return "、".join(groups[:2])
    return None


def _normalize_actors(raw) -> list[dict]:
    if not isinstance(raw, list):
        return []
    result = []
    for item in raw:
        if (isinstance(item, dict) and set(item) <= {"alias", "role", "tenant"}
                and all(isinstance(item.get(k), str) and item[k].strip() for k in ("alias", "role"))
                and isinstance(item.get("tenant", ""), str)):
            result.append({"alias": item["alias"].strip(), "role": item["role"].strip(),
                           "tenant": item.get("tenant", "")})
    return result


def effective_actors(case, entry=None) -> list[dict]:
    """用例生效的角色实例清单：db-checks.json 可补写或映射 role/tenant，缺省沿用 cases.json。"""
    if isinstance(entry, dict) and "actors" in entry:
        return _normalize_actors(entry.get("actors"))
    return _normalize_actors(case.get("actors") if isinstance(case, dict) else None)


def _actor_list_gaps(raw, cid: str, text: str) -> list[str]:
    if not (isinstance(raw, list) and len(raw) >= 2):
        return [f"{cid}: actors 须为至少 2 个登录身份的数组（每项含 alias、role，可选 tenant）"]
    gaps, aliases = [], set()
    for i, item in enumerate(raw):
        alias = item.get("alias") if isinstance(item, dict) else None
        if not (isinstance(item, dict) and set(item) <= {"alias", "role", "tenant"}
                and all(isinstance(item.get(k), str) and item[k].strip() for k in ("alias", "role"))
                and isinstance(item.get("tenant", ""), str)):
            gaps.append(f"{cid}: actors[{i}] 须写非空 alias 与 role（可选 tenant）")
        elif alias in aliases:
            gaps.append(f"{cid}: actors 别名「{alias}」重复，同角色多实例用不同别名")
        elif text and alias not in text:
            gaps.append(f"{cid}: actors 别名「{alias}」未出现在用例前置、步骤或预期中")
        aliases.add(alias)
    return gaps


def actor_declaration_gaps(case, entry) -> list[str]:
    """多角色或同角色多实例用例须显式声明 actors；确只需单账号时写 singleActorReason 交人员核对。"""
    cid = case["caseId"]
    text = case_text(case)
    entry = entry if isinstance(entry, dict) else {}
    gaps = []
    if "actors" in entry:
        gaps.extend(_actor_list_gaps(entry.get("actors"), cid, text))
        base = {a["alias"] for a in _normalize_actors(case.get("actors"))}
        declared = {a["alias"] for a in _normalize_actors(entry.get("actors"))}
        dropped = sorted(base - declared)
        if dropped:
            gaps.append(f"{cid}: {DB_CHECKS} 的 actors 遗漏了用例已声明的角色实例：{'、'.join(dropped)}")
    elif case.get("actors") is not None:
        gaps.extend(_actor_list_gaps(case.get("actors"), cid, text))
    if gaps:
        return gaps

    actors = effective_actors(case, entry)
    reason = entry.get("singleActorReason")
    if actors and reason is not None:
        return [f"{cid}: 已声明 actors 时不要同时写 singleActorReason"]
    if reason is not None and not (isinstance(reason, str) and reason.strip()):
        return [f"{cid}: singleActorReason 须为非空说明"]
    if not actors:
        signal = multi_actor_signal(case)
        if signal and not reason:
            return [f"{cid}: 用例涉及多角色或同角色多实例（命中「{signal}」），须在 {DB_CHECKS}（或 cases.json）声明 actors；"
                    f"确只需单账号时写 singleActorReason 说明理由"]
    return []


def _data_item_ok(item, count: int, seen: set) -> bool:
    if not isinstance(item, dict):
        return False
    idx, via, platform, note = item.get("index"), item.get("via"), item.get("platform"), item.get("entry")
    role, tenant, actor = item.get("role"), item.get("tenant", ""), item.get("actor")
    real = via in ("ui", "api")
    actor_ok = (actor is None or isinstance(actor, str) and bool(actor.strip())) if real else "actor" not in item
    return (type(idx) is int and 0 <= idx < count and idx not in seen and via in DATA_VIA
            and (platform in PRECONDITION_PLATFORMS if real else platform is None)
            and (isinstance(role, str) and bool(role.strip()) and isinstance(tenant, str) if real
                 else "role" not in item and "tenant" not in item)
            and actor_ok
            and isinstance(note, str) and bool(note.strip()))


def data_plan_gaps(case, entry) -> list[str]:
    """造数计划逐条对应 data 前置：ui/api 写来源端，sql 只读复用已有记录，none 写明造不出的原因。"""
    cid, count = case["caseId"], len(case.get("fixtures") or [])
    plan = entry.get("data", []) if isinstance(entry, dict) else []
    if not isinstance(plan, list):
        return [f"{cid}: {DB_CHECKS} 的 data 须为数组"]
    actors = effective_actors(case, entry)
    by_alias = {a["alias"]: (a["role"], a["tenant"]) for a in actors}
    role_counts: dict[tuple[str, str], int] = {}
    for a in actors:
        key = (a["role"], a["tenant"])
        role_counts[key] = role_counts.get(key, 0) + 1
    seen = set()
    for item in plan:
        if not _data_item_ok(item, count, seen):
            return [f"{cid}: {DB_CHECKS} 的 data 项须写不重复的前置 index（0..{count - 1}）、via（ui/api/sql/none）与 entry，"
                    f"仅 ui/api 写 platform（web/mobile）与造数所用账号 role（可选 tenant、actor）"]
        if item["via"] in ("ui", "api"):
            key = (item["role"], item.get("tenant", ""))
            actor = item.get("actor")
            if actor is not None:
                if actor not in by_alias:
                    return [f"{cid}: 前置 {item['index']} 的造数 actor「{actor}」不在本用例 actors 中"]
                if by_alias[actor] != key:
                    return [f"{cid}: 前置 {item['index']} 的造数 role/tenant 与 actor「{actor}」声明不一致"]
            elif role_counts.get(key, 0) >= 2:
                return [f"{cid}: 前置 {item['index']} 使用同角色多实例（{key[0]}），须在 data 项写明造数 actor 别名"]
        seen.add(item["index"])
    return []


def db_check_gaps(cases, checks) -> list[str]:
    """每条已批准用例都要有查库结论与理由及合法的造数计划，且不含多余用例。"""
    gaps = []
    ids = [case["caseId"] for case in cases]
    extra = sorted(set(checks) - set(ids))
    if extra:
        gaps.append(f"{DB_CHECKS} 含不存在的用例：{', '.join(extra[:8])}")
    for case in cases:
        cid = case["caseId"]
        entry = checks.get(cid)
        level = entry.get("level") if isinstance(entry, dict) else None
        reason = entry.get("reason") if isinstance(entry, dict) else None
        if level not in DB_LEVELS or not (isinstance(reason, str) and reason.strip()):
            gaps.append(f"{cid}: {DB_CHECKS} 须写 level（required 或 na）与 reason")
        gaps.extend(actor_declaration_gaps(case, entry))
        gaps.extend(data_plan_gaps(case, entry))
    return gaps


def data_plan(run_dir) -> dict[str, dict[int, dict]]:
    """已写入清单的造数计划：caseId → 前置序号 → 计划项。"""
    return {cid: {item["index"]: item for item in entry.get("data") or [] if isinstance(item, dict)}
            for cid, entry in load_db_checks(run_dir).items() if isinstance(entry, dict)}


def data_plan_kind_gaps(run_dir, tasks) -> list[str]:
    """脚本计划标为 data 的前置须与核对过的造数计划一一对应。"""
    plan = {cid: set(items) for cid, items in data_plan(run_dir).items() if items}
    declared = {cid: {i for i, kind in enumerate(kinds) if kind == "data"}
                for task in tasks for cid, kinds in (task.get("preconditionKinds") or {}).items()
                if isinstance(kinds, list)}
    declared = {cid: idx for cid, idx in declared.items() if idx}
    return [f"{cid}: preconditionKinds 的 data 前置 {sorted(declared.get(cid, ()))} 与已核对造数计划 "
            f"{sorted(plan.get(cid, ()))} 不一致，改脚本计划或改 {DB_CHECKS} 后重新核对"
            for cid in sorted(set(plan) | set(declared)) if plan.get(cid) != declared.get(cid)]


def data_plan_receipt_gaps(run_dir, items, platforms) -> list[str]:
    """通过的用例里，计划由另一端造的数据须在回执中标该端且走真实流程，计划走流程的不能改用 sql 复用。"""
    plan = data_plan(run_dir)
    gaps = []
    for item in items:
        cid = item.get("caseId")
        if item.get("status") not in ("passed", "flaky") or not plan.get(cid):
            continue
        receipt = read_json(safe_path(Path(run_dir), run_layout.rel(run_dir, "precondition", case=cid)))
        entries = receipt.get("items") if isinstance(receipt, dict) and receipt.get("caseId") == cid else None
        by_index = {e.get("index"): e for e in entries or [] if isinstance(e, dict)}
        for idx, planned in sorted(plan[cid].items()):
            got = by_index.get(idx)
            if got is None or planned["via"] not in ("ui", "api"):
                continue
            if got.get("source") == "sql":
                gaps.append(f"{cid}: 前置 {idx} 计划走 {planned['platform']} 端真实流程造数，回执却用 sql 复用；"
                            f"造不出时改 {DB_CHECKS} 后重新核对")
            elif planned["platform"] not in platforms and got.get("platform") != planned["platform"]:
                gaps.append(f"{cid}: 前置 {idx} 计划由 {planned['platform']} 端造数，回执须标 platform={planned['platform']}")
            if planned.get("actor") and got.get("actor") != planned["actor"]:
                gaps.append(f"{cid}: 前置 {idx} 计划由角色实例「{planned['actor']}」造数，回执须标 actor={planned['actor']}")
    return gaps


def db_review_gaps(run_dir, cases) -> list[str]:
    """端测前查库清单须覆盖已批准用例并经 db_review.py 核对；例外须经人员处置，跨端造数须有项目级授权。"""
    from db_review import exceptions, unauthorized_platforms
    run_dir = Path(run_dir)
    checks = load_db_checks(run_dir)
    gaps = db_check_gaps(cases, checks)
    if gaps:
        return gaps
    review = read_json(safe_path(run_dir, DB_REVIEW))
    ex = exceptions(cases, checks)
    if not (isinstance(review, dict) and review.get("casesHash") == digest(cases)
            and review.get("checksHash") == file_hash(safe_path(run_dir, DB_CHECKS))
            and review.get("exceptionsHash") == digest(ex)
            and (review.get("confirmation") or not (ex["sensitive"] or ex["none"] or ex.get("singleActor")))):
        gaps.append("查库与造数清单未核对或核对后有变动：运行 db_review.py <runDir>，有例外时把它输出的 question 交人员回复")
    platforms = unauthorized_platforms(run_dir, checks)
    if platforms:
        gaps.append(f"跨端造数缺少项目级授权或目标地址已变：{'、'.join(platforms)}；询问人员后运行 db_review.py <runDir> confirm --authorize-cross")
    return gaps


def required_db_cases(run_dir) -> set[str]:
    return {cid for cid, entry in load_db_checks(run_dir).items()
            if isinstance(entry, dict) and entry.get("level") == "required"}


def db_assert_gaps(run_dir, items) -> list[str]:
    """查库清单须与核对回执一致；level=required 的用例判 passed/flaky 前，须有本用例独立 SQL agent 写下的 passed 回执。"""
    required = required_db_cases(run_dir)
    gaps = []
    checks = safe_path(Path(run_dir), DB_CHECKS)
    review = read_json(safe_path(Path(run_dir), DB_REVIEW))
    if checks.is_file() and not (isinstance(review, dict) and review.get("checksHash") == file_hash(checks)):
        gaps.append(f"{DB_CHECKS} 在核对后被改动：重新运行 db_review.py <runDir>")
    for item in items:
        cid = item.get("caseId") or "<no-id>"
        if cid not in required or item.get("status") not in ("passed", "flaky"):
            continue
        ref = run_layout.rel(run_dir, "dbAssert", case=cid)
        receipt = read_json(safe_path(Path(run_dir), ref))
        refs = receipt.get("evidenceRefs") if isinstance(receipt, dict) else None
        ok = (isinstance(receipt, dict) and receipt.get("caseId") == cid and receipt.get("status") == "passed"
              and str(receipt.get("agentId") or "").strip()
              and isinstance(receipt.get("assertions"), list) and receipt["assertions"]
              and isinstance(refs, list) and refs and all(_run_file(run_dir, r) for r in refs))
        if not ok:
            gaps.append(f"{cid}: 查库结论为 required，通过结论缺少 SQL 核验通过回执 {ref}；"
                        f"MySQL 未就绪记 blocked，核验不符记 failed")
    return gaps


def unrepaired_script_defect_gaps(run_dir: Path, manifest: dict | None, items: list[dict]) -> list[str]:
    """诊断明确指向脚本或观察不足且仍有修复预算时，须先修脚本、重新 publish 并定向重跑，不能直接标待复现结束。"""
    budget = ((manifest or {}).get("budgets") or {}).get("scriptRepairPerCase", 1)
    if not isinstance(budget, int) or budget <= 0:
        return []
    gaps = []
    for item in items:
        if item.get("status") != "failed":
            continue
        attempts = item.get("attempts") or []
        if len(attempts) >= 2:
            continue
        ref = item.get("diagnosisRef")
        if not isinstance(ref, str) or not ref.strip():
            continue
        try:
            path = safe_path(run_dir, ref)
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
        except (OSError, ValueError):
            continue
        if SCRIPT_DEFECT_DIAGNOSIS.search(text):
            cid = item.get("caseId") or "<no-id>"
            gaps.append(f"{cid}: 诊断指向脚本或观察不足但未修复重跑（当前仅 {len(attempts)} 次 attempt，"
                        f"scriptRepairPerCase={budget}）；retries=0 只禁 runner 自动重跑，请修正脚本、重新 publish 并定向重跑")
    return gaps


def _run_file(run_dir, ref) -> bool:
    try:
        return isinstance(ref, str) and safe_path(Path(run_dir), ref).is_file()
    except ValueError:
        return False


def precondition_evidence_gaps(run_dir, tasks, items) -> list[str]:
    """通过结论依赖的 data 前置必须有真实记录 ID 与证据文件，否则结论与数据无关。"""
    data = {cid: [i for i, kind in enumerate(kinds) if kind == "data"]
            for task in tasks for cid, kinds in (task.get("preconditionKinds") or {}).items()}
    gaps = []
    for item in items:
        cid = item.get("caseId") or "<no-id>"
        if item.get("status") not in ("passed", "flaky") or not data.get(cid):
            continue
        receipt = read_json(safe_path(Path(run_dir), run_layout.rel(run_dir, "precondition", case=cid)))
        entries = receipt.get("items") if isinstance(receipt, dict) and receipt.get("caseId") == cid else None
        proven, reasons = set(), {}
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, dict):
                continue
            idx = entry.get("index")
            source = entry.get("source")
            platform = entry.get("platform")
            refs = entry.get("evidenceRefs")
            ids = entry.get("ids")
            if not (source in PRECONDITION_SOURCES
                    and isinstance(ids, list) and ids and all(isinstance(v, str) and v.strip() for v in ids)
                    and isinstance(refs, list) and refs
                    and all(_run_file(run_dir, r) for r in refs)):
                continue
            if platform is not None and platform not in PRECONDITION_PLATFORMS:
                reasons[idx] = f"{cid}: 前置 {idx} 的 platform 须为 web 或 mobile"
                continue
            if source == "sql" and not (isinstance(entry.get("reason"), str) and entry["reason"].strip()):
                reasons[idx] = f"{cid}: 前置 {idx} 使用 sql 复用已有数据，须在 reason 写明无法通过真实业务流程造数的原因"
                continue
            proven.add(idx)
        missing = []
        for i in data[cid]:
            if i in proven:
                continue
            if i in reasons:
                gaps.append(reasons[i])
            else:
                missing.append(i)
        if missing:
            gaps.append(f"{cid}: 通过结论缺少前置数据证据（前置序号 {missing}），"
                        f"补 {run_layout.rel(run_dir, 'precondition', case=cid)} 或改判 blocked")
    return gaps


def consumed_preconditions(raw_outputs) -> dict[str, set[str]]:
    """从 runner 原始输出收集通过的执行读到的前置回执哈希：Appium 记录字段，Playwright 记 annotation。"""
    consumed: dict[str, set[str]] = {}
    mobile = raw_outputs.get("mobile")
    for run in mobile.get("runs") or [] if isinstance(mobile, dict) else []:
        for test in run.get("tests") or []:
            if test.get("outcome") == "passed" and test.get("preconditionHash"):
                consumed.setdefault(test.get("caseId"), set()).add(test["preconditionHash"])

    def walk(node):
        if isinstance(node, list):
            for child in node:
                walk(child)
        elif isinstance(node, dict):
            results = node.get("results")
            if isinstance(results, list) and any(isinstance(r, dict) and r.get("status") == "passed" for r in results):
                notes = list(node.get("annotations") or [])
                notes += [a for r in results if isinstance(r, dict) for a in r.get("annotations") or []]
                for note in notes:
                    if isinstance(note, dict) and note.get("type") == PRECONDITION_ANNOTATION:
                        cid, _, digest_ = str(note.get("description", "")).rpartition(":")
                        consumed.setdefault(cid, set()).add(digest_)
            for child in node.values():
                walk(child)

    walk(raw_outputs.get("web"))
    return consumed


def precondition_consumption_gaps(run_dir, tasks, items, consumed) -> list[str]:
    """通过的 data 用例必须读取过当前前置回执，否则断言与记录 ID 无关。"""
    data = {cid for task in tasks for cid, kinds in (task.get("preconditionKinds") or {}).items() if "data" in kinds}
    gaps = []
    for item in items:
        cid = item.get("caseId")
        receipt = run_layout.path(run_dir, "precondition", case=cid)
        if cid in data and item.get("status") in ("passed", "flaky") and receipt.is_file():
            if file_hash(receipt) not in consumed.get(cid, set()):
                gaps.append(f"{cid}: 通过的执行未读取当前前置记录 ID（脚本用 precondition_ids 取 ID 比对后重跑）")
    return gaps


def _valid_identities(raw) -> set[str]:
    if not isinstance(raw, list) or not raw:
        return set()
    out = set()
    for v in raw:
        if not isinstance(v, str):
            return set()
        parts = v.split(":", 2)
        if len(parts) != 3 or parts[0] != "account" or parts[1] not in ("user", "principal") or not HEX64.match(parts[2]):
            return set()
        out.add(v)
    return out


def executed_actors(raw_outputs) -> dict[str, list[list[dict]]]:
    """从 runner 原始输出收集每次通过执行中实际登录的脱敏角色记录：Appium 记 actors，Playwright 记 argus-actor。"""
    attempts: dict[str, list[list[dict]]] = {}
    mobile = raw_outputs.get("mobile")
    for run in mobile.get("runs") or [] if isinstance(mobile, dict) else []:
        for test in run.get("tests") or []:
            if test.get("outcome") == "passed" and test.get("caseId"):
                records = [r for r in test.get("actors") or [] if isinstance(r, dict)]
                attempts.setdefault(test["caseId"], []).append(records)

    def walk(node):
        if isinstance(node, list):
            for child in node:
                walk(child)
        elif isinstance(node, dict):
            results = node.get("results")
            if isinstance(results, list):
                base_notes = [a for a in node.get("annotations") or [] if isinstance(a, dict)]
                for result in results:
                    if not (isinstance(result, dict) and result.get("status") == "passed"):
                        continue
                    by_case: dict[str, list[dict]] = {}
                    for note in base_notes + [a for a in result.get("annotations") or [] if isinstance(a, dict)]:
                        if note.get("type") != ACTOR_ANNOTATION:
                            continue
                        try:
                            payload = json.loads(str(note.get("description", "")))
                        except ValueError:
                            continue
                        if isinstance(payload, dict) and isinstance(payload.get("caseId"), str) and payload["caseId"]:
                            by_case.setdefault(payload["caseId"], []).append(payload)
                    for cid, recs in by_case.items():
                        attempts.setdefault(cid, []).append(recs)
            for child in node.values():
                walk(child)

    walk(raw_outputs.get("web"))
    return attempts


def _precondition_actor_records(run_dir, cid: str, planned_data: dict[int, dict]) -> list[dict]:
    """从 precondition.json 收集带 actor 与脱敏 identities 的前置造数登录证据。"""
    receipt = read_json(safe_path(Path(run_dir), run_layout.rel(run_dir, "precondition", case=cid)))
    entries = receipt.get("items") if isinstance(receipt, dict) and receipt.get("caseId") == cid else None
    records = []
    for entry in entries or []:
        if not isinstance(entry, dict) or not entry.get("actor"):
            continue
        planned = planned_data.get(entry.get("index")) or {}
        role = entry.get("role") or planned.get("role")
        tenant = entry.get("tenant") if isinstance(entry.get("tenant"), str) else planned.get("tenant", "")
        if isinstance(role, str) and role:
            records.append({"alias": entry["actor"], "role": role, "tenant": tenant,
                            "identities": entry.get("identities")})
    return records


def _attempt_actor_gaps(cid: str, declared: list[dict], records: list[dict]) -> list[str]:
    """核对单次通过执行（含前置造数）是否用互异的真实账号覆盖全部声明角色实例。"""
    by_alias: dict[str, set[str]] = {}
    declared_map = {a["alias"]: (a["role"], a["tenant"]) for a in declared}
    for rec in records:
        alias = rec.get("alias")
        if alias not in declared_map:
            continue
        role, tenant = declared_map[alias]
        if rec.get("role") != role or rec.get("tenant", "") != tenant:
            continue
        ids = _valid_identities(rec.get("identities"))
        if not ids:
            continue
        if alias in by_alias and not (by_alias[alias] & ids):
            return [f"{cid}: 角色实例「{alias}」在前置与步骤间切换了不同账号，请保持同一实例身份一致"]
        by_alias.setdefault(alias, set()).update(ids)
    missing = [a["alias"] for a in declared if a["alias"] not in by_alias]
    if missing:
        return [f"{cid}: 声明的角色实例未全部实际登录执行（缺：{'、'.join(missing)}），"
                f"Web 用 recordActor、移动端用 login_as(..., actor=...) 记录后重跑"]
    seen_list = [(a["alias"], by_alias[a["alias"]]) for a in declared]
    for i, (a1, id1) in enumerate(seen_list):
        for a2, id2 in seen_list[i + 1:]:
            if id1 & id2:
                return [f"{cid}: 角色实例「{a1}」与「{a2}」共用了同一账号，多角色或同角色多实例须使用互异账号重跑"]
    return []


def actor_execution_gaps(run_dir, cases, items, executed: dict[str, list[list[dict]]]) -> list[str]:
    """多角色或同角色多实例用例判 passed/flaky 前，须证实全部角色实例以互异账号实际登录执行。"""
    checks = load_db_checks(run_dir)
    plans = data_plan(run_dir)
    case_map = {c.get("caseId"): c for c in cases if isinstance(c, dict) and c.get("caseId")}
    gaps = []
    for item in items:
        cid = item.get("caseId")
        if not cid or item.get("status") not in ("passed", "flaky"):
            continue
        declared = effective_actors(case_map.get(cid) or {}, checks.get(cid))
        if not declared:
            continue
        pre_records = _precondition_actor_records(run_dir, cid, plans.get(cid) or {})
        attempts = executed.get(cid) or [[]]
        best = None
        for attempt_records in attempts:
            err = _attempt_actor_gaps(cid, declared, pre_records + attempt_records)
            if not err:
                best = []
                break
            best = err
        if best:
            gaps.extend(best)
    return gaps


def web_failure_evidence_gaps(run_dir, items) -> list[str]:
    """新布局下 Web 未通过的用例要在 evidence/<caseId>/ 留截图或 trace，产物视图只从这里取失败证据。
    旧 run 的 Playwright 输出还在 harness/test-results，不回头追查。"""
    if run_layout.version(run_dir) < 2:
        return []
    gaps = []
    for item in items:
        if item.get("status") not in {"failed", "error"}:
            continue
        case_id = item.get("caseId") or "<no-id>"
        folder = run_layout.path(run_dir, "caseEvidence", case=case_id)
        own = {run_layout.path(run_dir, "precondition", case=case_id)}
        if folder.is_dir() and any(p.is_file() and p not in own and not p.name.startswith("diagnosis-")
                                   for p in folder.rglob("*")):
            continue
        diagnosis = run_dir / (item.get("diagnosisRef") or "")
        if diagnosis.is_file() and "evidence_missing" in diagnosis.read_text(encoding="utf-8", errors="replace"):
            continue
        gaps.append(f"{case_id}: {run_layout.rel(run_dir, 'caseEvidence', case=case_id)}/ 没有截图或 trace")
    if not gaps:
        return []
    return ["Web 失败证据缺口（用 argus-evidence reporter 归档，确实无法留存时在诊断中标 evidence_missing）："
            + "; ".join(gaps[:10])]


def appium_result_gaps(raw, items, required_checks=None) -> list[str]:
    """results.json 的每个 attempt 必须对应 appium-results.json 中同一 caseId 的一条记录（resultHash 一致）。"""
    gaps = appium_raw_gaps(raw)
    if gaps:
        return gaps
    attempts = {}
    for run in raw["runs"]:
        for test in run["tests"]:
            case_id = test["caseId"]
            if required_checks is not None and test.get("requiredChecks", []) != required_checks.get(case_id, []):
                gaps.append(f"{case_id}: 真机执行的断言与脚本计划不一致")
            attempts.setdefault(case_id, []).append(test)
    for case_id in required_checks or {}:
        if case_id not in attempts:
            gaps.append(f"{case_id}: 缺少计划断言的真机执行记录")
    for item in items:
        case_id = item.get("caseId") or "<no-id>"
        hashes = [a.get("resultHash") for a in item.get("attempts") or []]
        raw_tests = attempts.get(case_id, [])
        if hashes != [digest(test) for test in raw_tests]:
            gaps.append(f"{case_id}: attempts 与 appium-results.json 记录不一致")
        elif raw_tests and item.get("status") != final_status(raw_tests):
            gaps.append(f"{case_id}: 汇总状态与真机 attempt 结果不一致")
    missing = sorted(set(attempts) - {item.get("caseId") for item in items})
    if missing:
        gaps.append("results.json 缺少原始输出中的用例：" + ", ".join(missing[:8]))
    return gaps


def case_review_baseline_gaps(run_dir: Path, manifest: dict | None = None) -> tuple[dict | None, list[str]]:
    """核对 dispatch.py 派发 case_review 时锁存的评审前用例基线。"""
    baseline_ref = run_layout.rel(run_dir, "caseReviewBaseline")
    baseline_path = safe_path(run_dir, baseline_ref)
    if not baseline_path.is_file():
        return None, [
            f"缺少 {baseline_ref}（派发 case_review 前先运行 "
            f"dispatch.py <runDir>/{run_layout.rel(run_dir, 'config')} case_review 锁存评审前用例哈希）"
        ]
    try:
        baseline = read_json(baseline_path)
    except ValueError as exc:
        return None, [f"{baseline_ref} 格式无效：{exc}"]
    if not isinstance(baseline, dict):
        return None, [f"{baseline_ref} 必须是 JSON 对象"]
    gaps = []
    if baseline.get("schemaVersion") != 1:
        gaps.append(f"{baseline_ref}: schemaVersion 必须为 1")
    if baseline.get("role") != "case_review":
        gaps.append(f"{baseline_ref}: role 必须为 case_review")
    before = str(baseline.get("casesHashBeforeReview") or "")
    if not HEX64.fullmatch(before):
        gaps.append(f"{baseline_ref}: casesHashBeforeReview 须为评审前 cases.json 的 SHA-256")
    run_id = (manifest or {}).get("runId")
    if run_id and baseline.get("runId") and baseline.get("runId") != run_id:
        gaps.append(f"{baseline_ref}: runId 与 manifest 不一致")
    return (baseline if not gaps else None), gaps


def case_review_gaps(run_dir: Path, manifest: dict | None = None) -> list[str]:
    """核对设计阶段的独立用例评审基线、回执与评审意见文件（含已核验的复用回执）。"""
    baseline_ref = run_layout.rel(run_dir, "caseReviewBaseline")
    receipt_ref = run_layout.rel(run_dir, "caseReviewReceipt")
    receipt_path = safe_path(run_dir, receipt_ref)
    if receipt_path.is_file():
        try:
            existing_receipt = read_json(receipt_path)
        except ValueError as exc:
            return [f"{receipt_ref} 格式无效：{exc}"]
        if isinstance(existing_receipt, dict) and existing_receipt.get("mode") == "reused":
            return verify_reused_case_review_receipt(run_dir, manifest, existing_receipt)
        if isinstance(existing_receipt, dict) and existing_receipt.get("mode") == "import_unchanged":
            return verify_import_unchanged_receipt(run_dir, existing_receipt)

    baseline, gaps = case_review_baseline_gaps(run_dir, manifest)
    if not receipt_path.is_file():
        gaps.append(
            f"缺少 {receipt_ref}（修订后运行 lifecycle.py <runDir> case-review "
            "--agent-id <子代理ID> --evidence <评审意见路径> --dispositions <处置台账路径> 生成回执）"
        )
        return gaps
    try:
        receipt = read_json(receipt_path)
    except ValueError as exc:
        gaps.append(f"{receipt_ref} 格式无效：{exc}")
        return gaps
    if not isinstance(receipt, dict):
        gaps.append(f"{receipt_ref} 必须是 JSON 对象")
        return gaps
    if receipt.get("schemaVersion") != 1:
        gaps.append(f"{receipt_ref}: schemaVersion 必须为 1")
    if receipt.get("role") != "case_review":
        gaps.append(f"{receipt_ref}: role 必须为 case_review")
    if receipt.get("status") != "completed":
        gaps.append(f"{receipt_ref}: status 必须为 completed")
    agent_id = str(receipt.get("agentId") or "").strip()
    if not agent_id or agent_id.lower() in {"self", "main", "parent"}:
        gaps.append(f"{receipt_ref}: agentId 必须记录独立评审子代理标识")
    if receipt.get("isolated") is not True or receipt.get("forkTurns") not in (None, "none"):
        gaps.append(f"{receipt_ref}: 独立评审须以 isolated=true 且 forkTurns=none 启动")
    before = str(receipt.get("casesHashBeforeReview") or "")
    after = str(receipt.get("casesHashAfterReview") or "")
    if not HEX64.fullmatch(before):
        gaps.append(f"{receipt_ref}: casesHashBeforeReview 须为评审前 cases.json 的 SHA-256")
    elif baseline is not None and before != baseline["casesHashBeforeReview"]:
        gaps.append(
            f"{receipt_ref}: casesHashBeforeReview 与 {baseline_ref} 不一致"
            "（请用 lifecycle.py case-review 重新生成回执）"
        )
    cases_path = safe_path(run_dir, "cases/cases.json")
    if not HEX64.fullmatch(after):
        gaps.append(f"{receipt_ref}: casesHashAfterReview 须为修订后 cases.json 的 SHA-256")
    elif cases_path.is_file() and after != file_hash(cases_path):
        gaps.append(f"{receipt_ref}: casesHashAfterReview 与当前 cases/cases.json 不一致（修改用例后请同步评审回执）")
    ev_ref = receipt.get("evidenceRef")
    if not isinstance(ev_ref, str) or not ev_ref.strip():
        gaps.append(f"{receipt_ref}: 缺少 evidenceRef（独立评审意见文件路径）")
    else:
        try:
            ev_path = safe_path(run_dir, ev_ref)
        except ValueError as exc:
            gaps.append(f"{receipt_ref}: evidenceRef 非法（{exc}）")
        else:
            baseline_resolved = safe_path(run_dir, baseline_ref).resolve()
            if ev_path in {cases_path.resolve(), receipt_path.resolve(), baseline_resolved} or not ev_path.is_file():
                gaps.append(f"{receipt_ref}: 评审意见文件不存在或路径无效 {ev_ref}")
            elif not ev_path.read_text(encoding="utf-8", errors="ignore").strip():
                gaps.append(f"{receipt_ref}: 评审意见文件为空 {ev_ref}")
            elif receipt.get("evidenceHash") != file_hash(ev_path):
                gaps.append(f"{receipt_ref}: evidenceHash 与 {ev_ref} 当前内容不一致")
    disp = receipt.get("disposition")
    has_disp = (isinstance(disp, str) and bool(disp.strip())) or (isinstance(disp, (list, dict)) and bool(disp))
    if not has_disp:
        gaps.append(f"{receipt_ref}: disposition 不能为空（记录评审意见处置结论）")
    return gaps


def declared_reuse_lineage(run_dir: Path, manifest: dict) -> set[str]:
    """沿 manifest.source.reusedFrom 向上收集已声明且真实存在的历史基线，含父 run 自己声明的来源。"""
    exempt: set[str] = set()
    resolved_run = run_dir.resolve()
    runs_root = resolved_run.parent
    name = str(((manifest.get("source") or {}).get("reusedFrom")) or "").strip() if isinstance(manifest, dict) else ""
    while name and name not in exempt:
        if name in {".", ".."} or "/" in name or "\\" in name or "\x00" in name:
            break
        candidate = runs_root / name
        if candidate.is_symlink() or not candidate.is_dir():
            break
        resolved_candidate = candidate.resolve()
        if resolved_candidate.parent != runs_root or resolved_candidate == resolved_run:
            break
        exempt.add(name)
        parent_manifest = resolved_candidate / "manifest.json"
        if parent_manifest.is_symlink() or not parent_manifest.is_file():
            break
        try:
            parent = read_json(parent_manifest)
        except (OSError, ValueError):
            break
        if not isinstance(parent, dict):
            break
        name = str(((parent.get("source") or {}).get("reusedFrom")) or "").strip()
    return exempt


def sibling_copy_gaps(run_dir: Path, manifest: dict, doc: dict) -> list[str]:
    """拦截未声明复用的历史 run 用例拷贝，避免重新生成悄悄复用旧产物。"""
    exempt = declared_reuse_lineage(run_dir, manifest)
    cur_cases = doc.get("cases") or []
    if not cur_cases or not run_dir.parent.is_dir():
        return []

    def case_sig(item):
        return (
            norm_text(item.get("title", "")),
            tuple(norm_text(s) for s in (item.get("steps") or [])),
            tuple(norm_text(e) for e in (item.get("expected") or [])),
        )

    cur_rules = {norm_text(r.get("text", "")) for r in (doc.get("rules") or [])} - {""}
    cur_titles = {norm_text(c.get("title", "")) for c in cur_cases} - {""}
    cur_exact = {case_sig(c) for c in cur_cases}
    resolved_run = run_dir.resolve()

    for other in sorted(resolved_run.parent.iterdir()):
        if not other.is_dir() or other.is_symlink() or other.resolve() == resolved_run or other.name in exempt:
            continue
        if not (other / "manifest.json").is_file() or not (other / "cases/cases.json").is_file():
            continue
        try:
            other_manifest = read_json(other / "manifest.json")
        except (OSError, ValueError):
            other_manifest = None
        if isinstance(other_manifest, dict):
            other_lineage = declared_reuse_lineage(other, other_manifest)
            if resolved_run.name in other_lineage or (exempt and (exempt & other_lineage)):
                continue
        try:
            other_doc = read_json(other / "cases/cases.json")
        except (OSError, ValueError):
            continue
        if not isinstance(other_doc, dict):
            continue
        other_cases = other_doc.get("cases") or []
        if not other_cases:
            continue
        min_cases = min(len(cur_cases), len(other_cases))
        other_exact = {case_sig(c) for c in other_cases}
        exact_ratio = len(cur_exact & other_exact) / min_cases
        other_titles = {norm_text(c.get("title", "")) for c in other_cases} - {""}
        min_titles = min(len(cur_titles), len(other_titles))
        title_ratio = (len(cur_titles & other_titles) / min_titles) if min_titles else 0.0
        other_rules = {norm_text(r.get("text", "")) for r in (other_doc.get("rules") or [])} - {""}
        min_rules = min(len(cur_rules), len(other_rules))
        rule_ratio = (len(cur_rules & other_rules) / min_rules) if min_rules else 0.0
        copied = (
            (min_cases >= 3 and exact_ratio >= 0.5)
            or (min_cases >= 3 and min_rules >= 3 and rule_ratio >= 0.7 and title_ratio >= 0.6)
            or (min_cases >= 1 and min_rules >= 1 and exact_ratio == 1.0 and rule_ratio == 1.0)
        )
        if copied:
            return [
                f"cases.json 与历史 run {other.name} 高度雷同（规则重合 {int(rule_ratio * 100)}%、"
                f"标题重合 {int(title_ratio * 100)}%、原样用例 {int(exact_ratio * 100)}%）；"
                f"重新生成须基于当前 PRD 与源码独立编写，确需沿用历史基线请在 manifest.source.reusedFrom 注明 {other.name}"
            ]
    return []


def compute_design_proof(run_dir: Path, manifest: dict) -> tuple[dict[str, str], str]:
    baseline_ref = run_layout.rel(run_dir, "caseReviewBaseline")
    diff_ref = run_layout.rel(run_dir, "caseReviewDiff")
    receipt_ref = run_layout.rel(run_dir, "caseReviewReceipt")
    try:
        refs = review_artifacts(run_dir, load_cases(run_dir)) + list(FORMAL_ARTIFACTS)
    except (OSError, ValueError):
        refs = list(FORMAL_ARTIFACTS)
    refs.extend([baseline_ref, receipt_ref, diff_ref])
    try:
        receipt = read_json(safe_path(run_dir, receipt_ref))
        ev_ref = receipt.get("evidenceRef") if isinstance(receipt, dict) else None
        if isinstance(ev_ref, str) and ev_ref.strip():
            safe_path(run_dir, ev_ref.strip())
            refs.append(ev_ref.strip())
    except (OSError, ValueError):
        pass
    hashes = {}
    for ref in refs:
        path = safe_path(run_dir, ref)
        if path.is_file():
            hashes[ref] = file_hash(path)
    payload = {
        "schema": "argus-design-v1",
        "runId": manifest.get("runId"),
        "projectId": manifest.get("projectId"),
        "artifactHashes": hashes,
    }
    return hashes, digest(payload)


def verify_design_proof(run_dir: Path, manifest: dict | None) -> list[str]:
    if not isinstance(manifest, dict):
        return []
    design_gate = (manifest.get("gates") or {}).get("design") or {}
    if manifest.get("state") != "design_completed" and design_gate.get("status") != "PASSED":
        return []
    proof = design_gate.get("gateProof")
    receipt_ref = design_gate.get("receiptRef") or run_layout.rel(run_dir, "designReceipt")
    if not isinstance(proof, str) or not proof.strip():
        return ["design_completed 缺少有效的 phase_gate 签名（禁止手改 manifest.json 绕过门禁）"]
    receipt = read_json(safe_path(run_dir, receipt_ref))
    if not isinstance(receipt, dict) or receipt.get("status") != "PASSED":
        return [f"缺少有效的设计门禁回执 {receipt_ref}"]
    if receipt.get("gateProof") != proof:
        return ["设计门禁回执与 manifest.gates.design.gateProof 不一致"]
    _, expected_proof = compute_design_proof(run_dir, manifest)
    if proof != expected_proof:
        return ["设计产物已被修改或伪造，gateProof 校验失败（请重新运行 phase_gate.py --phase design --complete）"]
    return []


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path} JSON 解析失败：{exc}")


def skill_hashes() -> dict[str, str]:
    """记录生成本轮用例时 argus 与 prd-to-cases 的技能版本，便于跨 run 比对产出差异。"""
    skills = Path(__file__).resolve().parents[2]
    result = {}
    for name in ("argus", "prd-to-cases"):
        root = skills / name
        files = [root / "SKILL.md"] + sorted((root / "references").rglob("*.md")) + sorted((root / "scripts").glob("*.py"))
        h = hashlib.sha256()
        for path in files:
            if path.is_file():
                h.update(path.relative_to(root).as_posix().encode() + b"\0" + path.read_bytes())
        result[name] = h.hexdigest()
    return result


def automation_ref_matches(discovered_ref, bound_ref) -> bool:
    """Playwright uses specFile::caseTitle; pytest uses specFile::nodeid from @pytest.mark.case."""
    if not isinstance(discovered_ref, str) or not isinstance(bound_ref, str):
        return False
    if discovered_ref == bound_ref:
        return True
    d_file, d_sep, d_test = discovered_ref.partition("::")
    b_file, b_sep, _ = bound_ref.partition("::")
    return bool(d_sep and b_sep and d_file.endswith(".py") and d_file == b_file and d_test.strip())


def stringify(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


class Gate:
    def __init__(self, run_dir: Path):
        self.run_dir = run_dir
        self.gaps: list[str] = []
        self.manifest = read_json(run_dir / "manifest.json")

    def need(self, condition: bool, message: str) -> bool:
        if not condition:
            self.gaps.append(message)
        return condition

    def need_file(self, rel: str, why: str) -> bool:
        return self.need((self.run_dir / rel).is_file(), f"缺少 {rel}（{why}）")

    def platforms(self) -> set[str]:
        """manifest.platforms 取 web/mobile 子集；旧 run 未记录时按 web 处理。"""
        value = (self.manifest or {}).get("platforms", ["web"])
        if not (isinstance(value, list) and value and set(value) <= PLATFORMS):
            raise ValueError(f"manifest.platforms 必须是 {sorted(PLATFORMS)} 的非空子集，实际 {value!r}")
        return set(value)

    # --- 目标冻结 ---
    def target(self) -> None:
        if not self.need(self.manifest is not None, "缺少 manifest.json（阶段 1 未冻结运行身份）"):
            return
        target = self.manifest.get("target") or {}
        web = "web" in self.platforms()
        source = "web-private.json" if web else "mobile-private.json"
        self.need(target.get("source") == source, f"manifest.target.source 必须为 {source}，实际 {target.get('source')!r}")
        if web:
            self.need(bool(target.get("baseUrl")), "manifest.target.baseUrl 为空（目标未冻结）")
            self.need(bool(target.get("hostHash")), "manifest.target.hostHash 缺失（未记录目标主机指纹）")
        self.need(bool(target.get("probedAt")), "manifest.target.probedAt 缺失（未记录目标探测时间）")
        self.need(bool(target.get("probeEvidence")), "manifest.target.probeEvidence 缺失（无可核验的存活探测）")
        self.need(bool(self.manifest.get("budgets")), "manifest.budgets 缺失（探索/诊断/修复预算未记录）")
        if web:
            self._scan_local_targets()

    def _scan_local_targets(self) -> None:
        harness = self.run_dir / "harness"
        if not harness.is_dir():
            return
        offenders = []
        for path in sorted(harness.rglob("*")):
            if path.suffix not in {".js", ".mjs", ".cjs", ".ts", ".json"} or not path.is_file():
                continue
            if any(part in {"node_modules", "test-results", "playwright-report"} for part in path.parts):
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            hits = sorted(set(LOCAL_HOSTS.findall(text)))
            if hits:
                offenders.append(f"{path.relative_to(self.run_dir)} -> {', '.join(hits)}")
        if offenders:
            self.gaps.append("harness 指向本地自建环境（禁止，目标须来自 web-private.json）：" + "; ".join(offenders[:5]))

    def design(self) -> None:
        """设计完成看用例文档、源码基线、独立评审回执与评审表一致性。"""
        if not self.need(self.manifest is not None, "缺少 manifest.json"):
            return
        self.need(not (self.run_dir / "scripts/build_cases.py").is_file(),
                  "禁止在 runDir 自建 scripts/build_cases.py 绕过 prd-to-cases")
        try:
            doc = load_cases(self.run_dir)
        except FileNotFoundError:
            self.gaps.append("缺少 cases/cases.json（按 prd-to-cases 写用例文档）")
            return
        except ValueError as exc:
            self.gaps.append(str(exc))
            return
        reuse = evaluate_reuse(self.run_dir, self.manifest, doc)
        keep_survey_baseline = (
            reuse.get("status") in ("REUSABLE_EXACT", "REUSABLE_SCOPE_EXPANSION", "DELTA_REVIEW_REQUIRED")
            and not reuse["diff"]["codeSurveyChanged"]
        )
        self.gaps.extend(verify_survey(doc, check_remote_main=not keep_survey_baseline))
        revision = str(((self.manifest or {}).get("source") or {}).get("revision") or "")
        skipped = str((doc.get("codeSurvey") or {}).get("skipped") or "").strip()
        if DISPLAY_REGRESSION_SKIP not in skipped and GIT_REVISION.search(revision) and NO_SOURCE_SKIP.search(skipped):
            self.gaps.append(
                f"manifest.source.revision 已记录源码基线 {revision}，codeSurvey 不能以「{skipped}」跳过"
            )
        self.gaps.extend(sibling_copy_gaps(self.run_dir, self.manifest, doc))
        self.gaps.extend(case_review_gaps(self.run_dir, self.manifest))
        fmt = case_format(self.run_dir)
        review = review_artifacts(self.run_dir, doc)[1]
        if self.need_file(review, f"评审表未渲染：运行 cases_tool.py render --out <runDir>/cases --format {fmt}"):
            self.need(review_artifact_matches(self.run_dir, doc),
                      f"评审表与 cases.json 不一致：运行 cases_tool.py render --out <runDir>/cases --format {fmt}")
        self._formal_verification()

    # --- 页面地图与用例可执行性 ---
    def cases(self) -> None:
        cases = read_json(self.run_dir / "cases/execution-cases.json")
        if not self.need(isinstance(cases, list) and bool(cases),
                         "缺少 cases/execution-cases.json（先运行 lifecycle.py bind）"):
            return
        unbound = [item.get("caseId") or "<no-id>" for item in cases if not item.get("automationRef")]
        self.need(not unbound, "用例未绑定 automationRef：" + ", ".join(unbound[:10]))
        if any(item.get("suite") == "ui" for item in cases):
            self._full_map_check()
        self.need_file("cases/discovered.txt", "缺少 runner discovery 结果")

    def _full_map_check(self) -> None:
        """UI 执行前按全部批准用例重算 exploration check（scope=all），不信任单独保存的回执。"""
        from exploration import check_map
        from lifecycle import approved_cases
        plan = read_json(run_layout.path(self.run_dir, "explorationPlan"))
        page_map = read_json(run_layout.path(self.run_dir, "pageMap"))
        if not self.need(isinstance(plan, dict) and isinstance(page_map, dict),
                         f"UI 用例缺少 {run_layout.rel(self.run_dir, 'explorationPlan')} 或 {run_layout.rel(self.run_dir, 'pageMap')}"):
            return
        result = check_map(plan, approved_cases(self.run_dir, self.manifest), page_map)
        missing = [f"{m['taskId']}:{m['element']}" for m in result["missing"]]
        self.need(result["status"] == "PASSED",
                  "全量地图 check 未通过：" + (", ".join(missing[:8]) or f"计划状态 {plan.get('status')}"))

    def _formal_verification(self) -> None:
        """按需形式化门禁：未启用直接放行；启用时必须有真实 TLC 运行记录且反例已落到用例。"""
        formal = (self.manifest or {}).get("gates", {}).get("formalVerification") or {}
        has_results = (self.run_dir / "formal/results.json").is_file()
        has_findings = (self.run_dir / "cases/formal/findings.json").is_file()
        if not formal and not has_results and not has_findings:
            return
        status = formal.get("status")
        refs = formal.get("evidenceRef") or []
        refs = [refs] if isinstance(refs, str) else list(refs)
        if status == "N/A" and not has_results and not has_findings:
            for ref in refs:
                self.need_file(ref, "形式化证据不存在")
            return
        self.need(status == "PASSED", "形式化验证未完成或未通过（若 TLC 未运行请保持 BLOCKED 并在待确认事项标明「未验证」）")
        for ref in refs:
            self.need_file(ref, "形式化证据不存在")
        results = read_json(self.run_dir / "formal/results.json")
        if not self.need(isinstance(results, dict) and bool(results.get("checks")),
                         "缺少 formal/results.json 或 checks 为空（禁止无真实 TLC 运行的空壳 PASSED）"):
            return
        for chk in results["checks"]:
            cid = chk.get("checkId") or "<unknown>"
            if chk.get("status") in ("UNVERIFIED", "ERROR"):
                self.gaps.append(f"形式化检查 {cid} 处于 {chk.get('status')}（未验证），不能标为 PASSED")
            self.need(isinstance(chk.get("tlcExitCode"), int) and bool(chk.get("specHash")),
                      f"形式化检查 {cid} 缺少真实 TLC 退出码或 specHash")
            self.need(isinstance(chk.get("statesDistinct"), int) and chk["statesDistinct"] >= 1,
                      f"形式化检查 {cid} 缺少有效去重状态数")
        findings_doc = read_json(self.run_dir / "cases/formal/findings.json") or {}
        findings = findings_doc.get("findings") or []
        if findings:
            try:
                known_case_ids = {case["id"] for case in load_cases(self.run_dir)["cases"]}
            except (OSError, ValueError):
                known_case_ids = set()
            for item in findings:
                if item.get("status") != "COUNTEREXAMPLE":
                    continue
                fid = item.get("findingId") or "<unknown>"
                disp = item.get("disposition")
                covered = item.get("coveredByCaseIds") or []
                self.need(disp in ("new_case_added", "reused_existing") and bool(covered),
                          f"TLC 反例 {fid} 尚未合入测试用例或标记复用（请运行 tlc_runner.py sync-cases）")
                missing = [cid for cid in covered if cid not in known_case_ids]
                self.need(not missing, f"TLC 反例 {fid} 关联的用例不存在于 cases.json：{missing}")

    def publish(self, task_id=None) -> None:
        """Validate immutable approval, ownership and bytes before any publication."""
        from lifecycle import publication_inputs
        try:
            plan = read_json(safe_path(self.run_dir, "cases/scripts/plan.json"))
            tasks = [task_id] if task_id else [t["taskId"] for t in plan["tasks"]]
            self.need(bool(tasks), "脚本计划为空")
            for tid in tasks:
                self.publication = publication_inputs(self.run_dir, tid)
        except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
            self.need(False, "发布契约错误：" + str(exc))

    def review(self) -> None:
        from lifecycle import approved_cases
        for gap in verify_design_proof(self.run_dir, self.manifest):
            self.gaps.append(gap)
        try:
            approved_cases(self.run_dir, self.manifest)
        except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
            self.need(False, "审批契约错误：" + str(exc))

    def scripts(self) -> None:
        """脚本必须晚于人工评审批准，且只对着批准后的用例写。"""
        if not self.need(self.manifest is not None, "缺少 manifest.json"):
            return
        for gap in verify_design_proof(self.run_dir, self.manifest):
            self.gaps.append(gap)
        self.publish()
        try:
            from lifecycle import execution_cases
            expected = execution_cases(self.run_dir)
            self.need(read_json(self.run_dir / "cases/execution-cases.json") == expected,
                      "执行用例未绑定已发布脚本，请运行 lifecycle.py bind")
        except (ValueError, KeyError, TypeError, OSError) as exc:
            self.need(False, "已发布脚本校验失败：" + str(exc))
        from lifecycle import approved_cases
        try:
            cases = approved_cases(self.run_dir, self.manifest)
        except (ValueError, KeyError, TypeError, OSError) as exc:
            self.need(False, "用例未批准不得生成脚本：" + str(exc))
            return
        self.gaps.extend(db_review_gaps(self.run_dir, cases))
        plan_path = (self.manifest.get("scripts") or {}).get("planRef") or "cases/scripts/plan.json"
        plan = read_json(safe_path(self.run_dir, plan_path))
        if not self.need(isinstance(plan, dict) and plan.get("tasks"), f"缺少脚本计划 {plan_path}"):
            return
        self.need(
            plan.get("approvedCasesHash") == digest(cases),
            "脚本计划的 approvedCasesHash 与当前用例不一致（用例已被修改，需重出计划）",
        )
        missing = [t.get("taskId") for t in plan["tasks"] if not (self.run_dir / "cases/scripts" / str(t.get("taskId")) / "result.json").is_file()]
        self.need(not missing, "脚本任务缺少 result.json 回执：" + ", ".join(map(str, missing[:8])))
        approved_at = (self.manifest.get("timing", {}).get("review") or {}).get("approvedAt")
        generated_after = (self.manifest.get("scripts") or {}).get("generatedAfter")
        self.need(bool(approved_at) and bool(generated_after), "缺少评审批准时间或脚本生成时间")
        if approved_at and generated_after:
            self.need(str(generated_after) >= str(approved_at), "脚本生成时间早于人工批准时间")
        discovered = read_json(self.run_dir / "cases/discovered.txt") or []
        bound = read_json(self.run_dir / "cases/execution-cases.json") or []
        refs = {c["caseId"]: c["automationRef"] for c in bound}
        self.need(all(automation_ref_matches(item.get("automationRef"), refs.get(item.get("caseId")))
                      for item in discovered if isinstance(item, dict)), "runner 入口与发布脚本不一致")
        declared = {r["caseId"]: r.get("requiredChecks", []) for r in discovered if isinstance(r, dict) and "caseId" in r}
        counts = {c["caseId"]: len(c["assertions"]) for c in cases}
        for task in plan["tasks"]:
            checks = task.get("mobileChecks", {})
            if not self.need(isinstance(checks, dict) and set(checks) <= set(task["caseIds"]),
                             f"{task.get('taskId')}: mobileChecks 必须关联本任务用例"):
                continue
            for cid in task["caseIds"]:
                required = checks.get(cid, [])
                self.need(isinstance(required, list) and all(isinstance(r, dict) and type(r.get("index")) is int
                          and 0 <= r["index"] < counts.get(cid, 0) for r in required), f"{cid}: 无效断言索引")
                self.need(required == declared.get(cid, []), f"{cid}: 采集到的移动端断言与脚本计划不一致")
        self.gaps.extend(precondition_kind_gaps(cases, plan["tasks"]))
        self.gaps.extend(data_plan_kind_gaps(self.run_dir, plan["tasks"]))
        covered = {item.get("caseId") for item in discovered if isinstance(item, dict)}
        uncovered = [item.get("caseId") for item in cases if item.get("caseId") not in covered]
        extra = sorted(covered - {item.get("caseId") for item in cases})
        self.need(not uncovered, "runner 未发现已批准用例的入口：" + ", ".join(map(str, uncovered[:8])))
        self.need(not extra, "runner 发现多余用例：" + ", ".join(map(str, extra[:8])))

    # --- 执行与重试纪律 ---
    def execution(self) -> None:
        if not self.need(self.manifest is not None, "缺少 manifest.json"):
            return
        execution = self.manifest.get("execution") or {}
        self.need(
            execution.get("retries") == 0,
            f"manifest.execution.retries 必须为 0，实际 {execution.get('retries')!r}",
        )
        platforms = self.platforms()
        results = read_json(self.run_dir / "results.json")
        if not self.need(results is not None, "缺少 results.json（执行事实未落盘）"):
            return
        items = results if isinstance(results, list) else results.get("results") or []
        missing = []
        for item in items:
            status = item.get("status")
            case_id = item.get("caseId") or "<no-id>"
            if status in {"failed", "error", "flaky"} or any(
                    a.get("status") in {"failed", "error"} for a in item.get("attempts") or []):
                ref = item.get("diagnosisRef")
                if not ref:
                    missing.append(f"{case_id}: 无 diagnosisRef")
                elif not (self.run_dir / ref).is_file():
                    missing.append(f"{case_id}: diagnosisRef 文件不存在 {ref}")
            for attempt in item.get("attempts") or []:
                if not attempt.get("resultHash"):
                    missing.append(f"{case_id}: attempt 缺 resultHash")
        self.need(not missing, "执行事实缺口：" + "; ".join(missing[:10]))
        self.gaps.extend(unrepaired_script_defect_gaps(self.run_dir, self.manifest, items))
        plan_path = (self.manifest.get("scripts") or {}).get("planRef") or "cases/scripts/plan.json"
        plan = {}
        try:
            plan = read_json(safe_path(self.run_dir, plan_path)) or {}
            self.gaps.extend(precondition_evidence_gaps(self.run_dir, plan.get("tasks") or [], items))
            self.gaps.extend(db_assert_gaps(self.run_dir, items))
            self.gaps.extend(data_plan_receipt_gaps(self.run_dir, items, platforms))
        except ValueError as exc:
            self.need(False, "前置数据证据校验失败：" + str(exc))
        self._unpublished_scripts()
        raw_outputs = {}
        for platform in sorted(platforms):
            raw_ref = run_layout.rel(self.run_dir, RAW_OUTPUTS[platform])
            if self.need_file(raw_ref, f"缺少 {platform} runner 原始输出"):
                raw_outputs[platform] = read_json(self.run_dir / raw_ref)
            if platform == "web":
                self.gaps.extend(web_failure_evidence_gaps(self.run_dir, items))
            if platform == "mobile" and platform in raw_outputs:
                from lifecycle import validate_published_scripts
                try:
                    plan = validate_published_scripts(self.run_dir)
                except (ValueError, OSError, KeyError, TypeError) as exc:
                    self.need(False, "移动端执行脚本与发布版本不一致：" + str(exc))
                    continue
                checks = {cid: required for task in plan.get("tasks", [])
                          for cid, required in task.get("mobileChecks", {}).items()}
                raw = raw_outputs[platform]
                gaps = appium_result_gaps(raw, items, checks)
                self.gaps.extend(gaps or interaction_review_gaps(self.run_dir, raw))
        if raw_outputs:
            self.gaps.extend(precondition_consumption_gaps(
                self.run_dir, plan.get("tasks") or [], items, consumed_preconditions(raw_outputs)))
            bound_cases = read_json(self.run_dir / "cases/execution-cases.json") or []
            self.gaps.extend(actor_execution_gaps(
                self.run_dir, bound_cases, items, executed_actors(raw_outputs)))

    # --- 本地交付与读回 ---
    def delivery(self) -> None:
        self._interaction_review()
        if any(run_layout.path(self.run_dir, key).is_file() for key in RAW_OUTPUTS.values()):
            self.need_file("results.json", "存在执行原始输出但缺少执行汇总，请先生成 results.json 并通过 execution 门禁")
        try:
            snapshot = read_json(run_layout.path(self.run_dir, "config"))
            if snapshot["runId"] != (self.manifest or {}).get("runId"):
                raise ValueError("交付快照与 manifest.runId 不符")
            receipt = read_json(run_layout.path(self.run_dir, "localReceipt"))
            if not isinstance(receipt, dict):
                raise ValueError("缺少本地交付回执 local-publish.json")
            from local_table import validate_receipt
            validate_receipt(receipt, run_layout.path(self.run_dir, "config"))
            self._delivery_bug_count(receipt["deliveryBugRows"])
            self._interaction_review(bug_fingerprints=set(receipt.get("bugFingerprints", [])))
        except (ValueError, KeyError, TypeError, AttributeError, OSError, ImportError, BadZipFile) as exc:
            self.need(False, "交付未完成：" + str(exc))

    def _interaction_review(self, *, bug_fingerprints=None, report_text=None) -> None:
        raw = read_json(run_layout.path(self.run_dir, RAW_OUTPUTS["mobile"]))
        if raw is None and not run_layout.path(self.run_dir, "interactionReview").exists():
            return
        self.gaps.extend(appium_raw_gaps(raw) or interaction_review_gaps(
            self.run_dir, raw, bug_fingerprints=bug_fingerprints, report_text=report_text))

    def _delivery_bug_count(self, count) -> None:
        results = read_json(self.run_dir / "results.json")
        bugs = (self.manifest or {}).get("bugs")
        if bugs is None and isinstance(results, dict):
            bugs = results.get("bugs")
        if isinstance(bugs, list):
            fingerprints = {bug["fingerprint"] for bug in bugs}
            if count != len(fingerprints):
                raise ValueError("交付缺陷数与本 run 确认缺陷指纹数不一致")

    # --- 报告 ---
    def report(self) -> None:
        if not self.need(self.manifest is not None, "缺少 manifest.json"):
            return
        self.delivery()
        report = run_layout.path(self.run_dir, "report")
        if self.need(report.is_file(), "缺少 report.md"):
            text = report.read_text(encoding="utf-8", errors="ignore")
            self._interaction_review(report_text=text)
            for token in ("计划", "执行", "通过", "门禁", "耗时"):
                self.need(token in text, f"report.md 缺少「{token}」信息")
            results = read_json(self.run_dir / "results.json")
            items = results if isinstance(results, list) else (results or {}).get("results") or []
            self.gaps.extend(failed_case_report_gaps(items, text))
            if required_db_cases(self.run_dir):
                self.need("数据库" in text, "report.md 缺少「数据库」核验摘要（cases/db-checks.json 含 required 用例）")
        self._unpublished_scripts()
        self._runtime_cleanup()

    def _runtime_cleanup(self) -> None:
        leftovers = []
        appium, network = run_layout.rel(self.run_dir, "appium"), run_layout.rel(self.run_dir, "network")
        for rel, label in (
            (f"{appium}/server.json", "Appium Server 未停止"),
            (f"{network}/proxy.json", "网络代理 mitmdump 未停止"),
            (f"{network}/device-proxy.json", "设备网络代理未恢复"),
            (f"{network}/current-case", "运行临时标记未清理"),
        ):
            if (self.run_dir / rel).exists():
                leftovers.append(f"{label}（{rel}）")
        wda_dir = run_layout.path(self.run_dir, "wda")
        if wda_dir.is_dir():
            for path in sorted(wda_dir.glob("*.json")):
                leftovers.append(f"iOS WDA 未停止（{path.relative_to(self.run_dir).as_posix()}）")
        self.need(
            not leftovers,
            "移动端运行服务或临时文件尚未释放：" + "；".join(leftovers)
            + "；请先运行 mobile-e2e-test/scripts/cleanup.py 停止服务并清理临时文件",
        )

    def _unpublished_scripts(self) -> None:
        from lifecycle import unpublished_specs
        plan_path = ((self.manifest or {}).get("scripts") or {}).get("planRef") or "cases/scripts/plan.json"
        try:
            plan = read_json(safe_path(self.run_dir, plan_path))
            stale = unpublished_specs(self.run_dir, plan) if isinstance(plan, dict) else []
        except (ValueError, OSError, KeyError, TypeError) as exc:
            stale = [f"<无法核对：{exc}>"]
        self.need(not stale, "脚本源在发布后被修改，本轮结果未包含这些修改：" + ", ".join(stale)
                  + "；发布并重跑后才能报告为已修正")


PHASES = {
    "design": "design",
    "target": "target",
    "cases": "cases",
    "scripts": "scripts",
    "publish": "publish",
    "review": "review",
    "execution": "execution",
    "delivery": "delivery",
    "report": "report",
}



def close_design_total(run_dir):
    """Best effort: the delivery wall clock ends when the design gate passes; timing never fails the gate."""
    try:
        from timing import stamp
        stamp(run_dir / "manifest.json", "designTotal", "end")
    except (OSError, ValueError, json.JSONDecodeError, ImportError):
        pass


def complete_design(run_dir):
    from datetime import datetime, timezone
    from scheduler import locked, save

    with locked(run_dir / ".design.lock"):
        gate = Gate(run_dir)
        gate.design()
        if not gate.gaps:
            current = read_json(run_dir / "manifest.json")
            if current != gate.manifest:
                gate.gaps.append("manifest changed during design verification")
            else:
                hashes, proof = compute_design_proof(run_dir, current)
                completed_at = datetime.now(timezone.utc).isoformat()
                receipt_rel = run_layout.rel(run_dir, "designReceipt")
                skills = skill_hashes()
                (run_dir / receipt_rel).parent.mkdir(parents=True, exist_ok=True)
                save(run_dir / receipt_rel, {
                    "schemaVersion": 1,
                    "phase": "design",
                    "status": "PASSED",
                    "runId": current.get("runId"),
                    "completedAt": completed_at,
                    "artifactHashes": hashes,
                    "gateProof": proof,
                    "skillHashes": skills,
                })
                current["state"] = "design_completed"
                current.setdefault("gates", {})["design"] = {
                    "status": "PASSED",
                    "receiptRef": receipt_rel,
                    "gateProof": proof,
                    "completedAt": completed_at,
                    "skillHashes": skills,
                }
                save(run_dir / "manifest.json", current)
                close_design_total(run_dir)
        return gate


# 这些门禁通过后，用例表、报告或失败证据有更新，同步到产物视图。
VIEW_PHASES = {"design", "review", "execution", "delivery", "report"}


def post_pass_next_step(phase: str, run_dir: Path) -> str | None:
    if phase == "execution":
        return (
            f"下一步（尚未完成交付）：按 bug-reporter 写入并读回 Bug 列表与测试汇总表，"
            f"运行 phase_gate.py {run_dir} --phase delivery；随后更新执行结果表、写 report.md 并运行 --phase report"
        )
    if phase == "delivery":
        return f"下一步（尚未完成报告）：更新执行结果表并写 report.md，然后运行 phase_gate.py {run_dir} --phase report"
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Argus 阶段门禁检查")
    parser.add_argument("run_dir", nargs="?", type=Path, help="run 目录")
    parser.add_argument("--phase", required=True, choices=sorted(PHASES), help="要检查的阶段门禁")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出")
    parser.add_argument("--complete", action="store_true", help="design 通过后保存完成状态")
    args = parser.parse_args()
    if args.complete and args.phase != "design":
        parser.error("--complete requires --phase design")
    if args.run_dir is None:
        parser.error("run_dir is required")

    run_dir = args.run_dir.expanduser().resolve()
    if not run_dir.is_dir():
        print(f"run 目录不存在：{run_dir}", file=sys.stderr)
        return 1

    try:
        if args.complete:
            gate = complete_design(run_dir)
        else:
            gate = Gate(run_dir)
            getattr(gate, PHASES[args.phase])()
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
        print(json.dumps({"phase": args.phase, "status": "BLOCKED", "gaps": [str(exc)]}, ensure_ascii=False))
        return 2

    status = "PASSED" if not gate.gaps else "BLOCKED"
    next_step = post_pass_next_step(args.phase, run_dir) if status == "PASSED" else None
    view = None
    if status == "PASSED" and args.phase in VIEW_PHASES:
        try:
            view = publish(run_dir)
        except OSError as exc:
            print(f"产物视图未更新：{exc}", file=sys.stderr)
    if args.json:
        payload = {"phase": args.phase, "status": status, "gaps": gate.gaps}
        if next_step:
            payload["nextStep"] = next_step
        if view:
            payload["view"] = str(view)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"[{args.phase}] {status}")
        for gap in gate.gaps:
            print(f"  - {gap}")
        if args.phase == "design" and status == "PASSED":
            doc = load_cases(run_dir)
            print(summary(doc, [run_dir / ref for ref in reversed(review_artifacts(run_dir, doc))]))
        elif next_step:
            print(next_step)
        if view:
            print(f"产物视图：{view}")
    return 0 if status == "PASSED" else 2


if __name__ == "__main__":
    sys.exit(main())
