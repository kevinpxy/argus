#!/usr/bin/env python3
"""Validate scenario-scoped frontend/backend evidence and case bindings."""
from __future__ import annotations
import json
from pathlib import Path

ARTIFACTS = ("frontend-evidence.json", "backend-evidence.json", "path-matrix.json")
TYPES = {"frontend", "backend", "path"}
STATUSES = {"confirmed", "partial", "unknown", "frontend_only", "backend_only", "mismatch", "needs_confirmation", "not_applicable"}


def read_json(path):
    if not path.is_file(): return None
    return json.loads(path.read_text(encoding="utf-8"))


def rows(path, keys=("items", "paths", "entries")):
    value = read_json(path)
    if isinstance(value, dict):
        for key in keys:
            if isinstance(value.get(key), list): return value[key]
    return value if isinstance(value, list) else None


def refs(item):
    found = set()
    for key in ("pageRef", "handlerRef", "apiRef", "controllerRef", "serviceRef", "observableRef"):
        if isinstance(item.get(key), str) and item[key].strip(): found.add(item[key].strip())
    for key in ("frontendRefs", "backendRefs", "ruleRefs"):
        values = item.get(key, [])
        if isinstance(values, list): found.update(x.strip() for x in values if isinstance(x, str) and x.strip())
    return found


def scope(cases):
    path = cases / "evidence-scope.json"
    data = read_json(path)
    if not isinstance(data, dict) or not isinstance(data.get("scenarios"), list) or not data["scenarios"]:
        return None, ["缺少有效 cases/evidence-scope.json：scenarios 必须是非空数组"]
    seen = set(); gaps = []
    for item in data["scenarios"]:
        sid = item.get("scenarioId") if isinstance(item, dict) else None
        required = item.get("requiredEvidence") if isinstance(item, dict) else None
        exemptions = item.get("notApplicable", []) if isinstance(item, dict) else None
        if not isinstance(sid, str) or not sid or sid in seen: gaps.append(f"evidence-scope 场景 ID 缺失或重复：{sid}")
        if isinstance(sid, str): seen.add(sid)
        if not isinstance(required, list) or not required or any(not isinstance(x, str) for x in required) or not set(required) <= TYPES:
            gaps.append(f"场景 {sid} requiredEvidence 必须为 frontend/backend/path 的非空数组"); required = []
        if not isinstance(exemptions, list): gaps.append(f"场景 {sid} notApplicable 必须是数组"); exemptions = []
        exempt = set()
        for entry in exemptions:
            if not isinstance(entry, dict) or not isinstance(entry.get("type"), str) or entry["type"] not in TYPES or not isinstance(entry.get("reason"), str) or not entry["reason"].strip():
                gaps.append(f"场景 {sid} 的 notApplicable 必须包含 type 和 reason")
            else: exempt.add(entry["type"])
        if set(required or []) & exempt: gaps.append(f"场景 {sid} 同时要求且豁免：{sorted(set(required or []) & exempt)}")
        if TYPES - set(required or []) - exempt: gaps.append(f"场景 {sid} 未声明证据面处置：{sorted(TYPES - set(required or []) - exempt)}")
    return data, gaps


def case_evidence(item):
    value = item.get("evidenceRefs", item.get("evidence", []))
    values = [value] if isinstance(value, str) else value
    if not isinstance(values, list) or any(not isinstance(x, str) or not x.strip() for x in values):
        raise ValueError("evidenceRefs 必须是非空字符串数组")
    return set(values)


def validate_cases(run, case_list):
    from merge_source_evidence import stable_id
    directory = Path(run) / "cases"
    sc, gaps = scope(directory)
    known = {}
    for typ, kind, name in zip(("frontend", "backend", "path"), ("frontend", "backend", "pathMatrix"), ARTIFACTS):
        known[typ] = set()
        for row in rows(directory / name) or []:
            if isinstance(row, dict) and row.get("status") != "not_applicable":
                known[typ].update(refs(row)); known[typ].add(stable_id(kind, row))
    declared = set().union(*known.values())
    if not isinstance(case_list, list): gaps.append("cases.json 必须是数组或包含 cases 数组")
    elif sc and not gaps:
        by_sid = {x["scenarioId"]: x for x in sc["scenarios"]}
        for case in case_list:
            if not isinstance(case, dict): gaps.append("cases.json 用例必须是对象"); continue
            label = case.get("caseId", "<unknown>"); evidence = set()
            for group in ("steps", "assertions"):
                items = case.get(group)
                if not isinstance(items, list) or not items: gaps.append(f"{label} {group} 必须是非空数组"); continue
                for index, item in enumerate(items):
                    location = f"{label} {group}[{index}]"
                    if not isinstance(item, dict): gaps.append(f"{location} 必须是对象"); continue
                    try: bound = case_evidence(item)
                    except ValueError as exc: gaps.append(f"{location} {exc}"); continue
                    if item.get("status") == "not_applicable":
                        if bound or not isinstance(item.get("reason"), str) or not item["reason"].strip(): gaps.append(f"{location} not_applicable 必须有 reason 且不能同时绑定证据")
                        continue
                    if not bound: gaps.append(f"{location} 缺少步骤/断言证据")
                    for ref in sorted(bound - declared): gaps.append(f"{location} 证据未声明：{ref}")
                    evidence.update(bound)
            ids = case.get("scenarioIds")
            if not isinstance(ids, list) or not ids or any(not isinstance(x, str) for x in ids): gaps.append(f"{label} 缺少有效 scenarioIds"); continue
            for sid in ids:
                item = by_sid.get(sid)
                if not item: gaps.append(f"场景 {sid} 未在 evidence-scope 声明"); continue
                for typ in item["requiredEvidence"]:
                    if not evidence & known[typ]: gaps.append(f"场景 {sid} 缺少 {typ} 证据绑定")
    return {"status": "BLOCKED" if gaps else "PASSED", "gaps": gaps}


def check(run, required=False, include_cases=True):
    run = Path(run); cases = run / "cases"; result = {"status": "PASSED", "gaps": [], "artifacts": []}
    present = [name for name in ARTIFACTS if (cases / name).is_file()]; result["artifacts"] = present
    if not present:
        if required: result["gaps"].append("缺少证据产物和 evidence-scope.json")
        else: result["warnings"] = ["旧 Run 未提供证据产物"]
        result["status"] = "BLOCKED" if result["gaps"] else "PASSED"; return result
    sc, gaps = scope(cases)
    if gaps and required: result["gaps"].extend(gaps)
    elif gaps: result["warnings"] = gaps
    loaded = [rows(cases / name) for name in ARTIFACTS]
    front, back, matrix = [value if isinstance(value, list) else [] for value in loaded]
    for name, value in zip(ARTIFACTS, loaded):
        if value is None: result["gaps"].append(f"{name} 必须是数组或包含 items/paths/entries 数组")
    all_rows = [(ARTIFACTS[0], front), (ARTIFACTS[1], back), (ARTIFACTS[2], matrix)]
    required_types = set()
    if sc and not gaps:
        for item in sc["scenarios"]: required_types.update(item["requiredEvidence"])
    type_by_file = dict(zip(ARTIFACTS, ("frontend", "backend", "path")))
    for name, data in all_rows:
        if not isinstance(data, list): result["gaps"].append(f"{name} 必须是数组或包含 items/paths/entries 数组"); continue
        if type_by_file[name] in required_types and not any(isinstance(item, dict) and item.get("status") != "not_applicable" for item in data): result["gaps"].append(f"{name} 不能为空：有场景要求该证据面")
        for index, item in enumerate(data):
            if not isinstance(item, dict): result["gaps"].append(f"{name}[{index}] 必须是对象"); continue
            status = item.get("status")
            if not isinstance(status, str) or status not in STATUSES: result["gaps"].append(f"{name}[{index}] status 非法：{status}")
            if status == "not_applicable":
                if not isinstance(item.get("reason"), str) or not item["reason"].strip(): result["gaps"].append(f"{name}[{index}] not_applicable 缺少 reason")
                continue
            if not refs(item): result["gaps"].append(f"{name}[{index}] 缺少证据引用")
            needed = {ARTIFACTS[0]: ("businessObject","action","pageRef","handlerRef","apiRef","observableRef"), ARTIFACTS[1]: ("api","controllerRef","requestType","serviceRef","stateChange","observableRef"), ARTIFACTS[2]: ("capability","variant","frontendRefs","backendRefs")}[name]
            for key in needed:
                value = item.get(key)
                if key.endswith("Refs"):
                    if not isinstance(value, list) or any(not isinstance(x, str) or not x.strip() for x in value) or (not value and status not in {"partial","unknown","needs_confirmation","frontend_only","backend_only"}): result["gaps"].append(f"{name}[{index}] 缺少 {key}")
                elif not isinstance(value, str) or not value.strip(): result["gaps"].append(f"{name}[{index}] 缺少 {key}")
    front_refs = set().union(*(refs(x) for x in front if isinstance(x, dict))); back_refs = set().union(*(refs(x) for x in back if isinstance(x, dict)))
    for index, item in enumerate(matrix):
        if not isinstance(item, dict): continue
        for key, known in (("frontendRefs", front_refs), ("backendRefs", back_refs)):
            for ref in item.get(key, []) if isinstance(item.get(key, []), list) else []:
                if not isinstance(ref, str) or ref not in known: result["gaps"].append(f"path-matrix.json[{index}] {key} 未关联证据：{ref}")
    case_file = cases / "cases.json"
    if include_cases and case_file.is_file():
        data = read_json(case_file); case_list = data.get("cases") if isinstance(data, dict) else data
        if not isinstance(case_list, list): result["gaps"].append("cases.json 必须是数组或包含 cases 数组")
        elif sc and not gaps: result["gaps"].extend(validate_cases(run, case_list)["gaps"])
    pending = cases / "pending-evidence.json"
    if pending.is_file() and not isinstance(read_json(pending), list): result["gaps"].append("pending-evidence.json 必须是数组")
    result["status"] = "BLOCKED" if result["gaps"] else "PASSED"
    return result


def main():
    import argparse
    p = argparse.ArgumentParser(); p.add_argument("run", type=Path); p.add_argument("--required", action="store_true"); a = p.parse_args()
    result = check(a.run, a.required); print(json.dumps(result, ensure_ascii=False, indent=2)); return 0 if result["status"] == "PASSED" else 2

if __name__ == "__main__": raise SystemExit(main())
