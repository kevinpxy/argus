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
        found.update(x.strip() for x in item.get(key, []) if isinstance(x, str) and x.strip())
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
        if not sid or sid in seen: gaps.append(f"evidence-scope 场景 ID 缺失或重复：{sid}")
        seen.add(sid)
        if not isinstance(required, list) or not required or not set(required) <= TYPES:
            gaps.append(f"场景 {sid} requiredEvidence 必须为 frontend/backend/path 的非空数组")
        if not isinstance(exemptions, list): gaps.append(f"场景 {sid} notApplicable 必须是数组"); exemptions = []
        exempt = set()
        for entry in exemptions:
            if not isinstance(entry, dict) or entry.get("type") not in TYPES or not str(entry.get("reason") or "").strip():
                gaps.append(f"场景 {sid} 的 notApplicable 必须包含 type 和 reason")
            else: exempt.add(entry["type"])
        if set(required or []) & exempt: gaps.append(f"场景 {sid} 同时要求且豁免：{sorted(set(required or []) & exempt)}")
        if TYPES - set(required or []) - exempt: gaps.append(f"场景 {sid} 未声明证据面处置：{sorted(TYPES - set(required or []) - exempt)}")
    return data, gaps


def case_evidence(item):
    value = item.get("evidenceRefs") or item.get("evidence") or []
    return {value} if isinstance(value, str) else set(value) if isinstance(value, list) else set()


def check(run, required=False):
    run = Path(run); cases = run / "cases"; result = {"status": "PASSED", "gaps": [], "artifacts": []}
    present = [name for name in ARTIFACTS if (cases / name).is_file()]; result["artifacts"] = present
    if not present:
        if required: result["gaps"].append("缺少证据产物和 evidence-scope.json")
        else: result["warnings"] = ["旧 Run 未提供证据产物"]
        result["status"] = "BLOCKED" if result["gaps"] else "PASSED"; return result
    sc, gaps = scope(cases)
    if gaps and required: result["gaps"].extend(gaps)
    elif gaps: result["warnings"] = gaps
    front = rows(cases / ARTIFACTS[0]) or []; back = rows(cases / ARTIFACTS[1]) or []; matrix = rows(cases / ARTIFACTS[2]) or []
    all_rows = [(ARTIFACTS[0], front), (ARTIFACTS[1], back), (ARTIFACTS[2], matrix)]
    required_types = set()
    if sc:
        for item in sc["scenarios"]: required_types.update(item.get("requiredEvidence", []))
    type_by_file = dict(zip(ARTIFACTS, TYPES))
    for name, data in all_rows:
        if not isinstance(data, list): result["gaps"].append(f"{name} 必须是数组或包含 items/paths/entries 数组"); continue
        if not data and type_by_file[name] in required_types: result["gaps"].append(f"{name} 不能为空：有场景要求该证据面")
        for index, item in enumerate(data):
            if not isinstance(item, dict): result["gaps"].append(f"{name}[{index}] 必须是对象"); continue
            status = item.get("status")
            if status not in STATUSES: result["gaps"].append(f"{name}[{index}] status 非法：{status}")
            if status == "not_applicable":
                if not str(item.get("reason") or "").strip(): result["gaps"].append(f"{name}[{index}] not_applicable 缺少 reason")
                continue
            if not refs(item): result["gaps"].append(f"{name}[{index}] 缺少证据引用")
            needed = {ARTIFACTS[0]: ("businessObject","action","pageRef","handlerRef","apiRef","observableRef"), ARTIFACTS[1]: ("api","controllerRef","requestType","serviceRef","stateChange","observableRef"), ARTIFACTS[2]: ("capability","variant","frontendRefs","backendRefs")}[name]
            for key in needed:
                value = item.get(key)
                if key.endswith("Refs"):
                    if not isinstance(value, list) or (not value and status not in {"partial","unknown","needs_confirmation","frontend_only","backend_only"}): result["gaps"].append(f"{name}[{index}] 缺少 {key}")
                elif not isinstance(value, str) or not value.strip(): result["gaps"].append(f"{name}[{index}] 缺少 {key}")
    front_refs = set().union(*(refs(x) for x in front if isinstance(x, dict))); back_refs = set().union(*(refs(x) for x in back if isinstance(x, dict)))
    path_refs = set().union(*(({*x.get("frontendRefs", []), *x.get("backendRefs", [])} for x in matrix if isinstance(x, dict)))) if matrix else set()
    path_refs |= set().union(*(set(x.get("ruleRefs") or []) for x in matrix if isinstance(x, dict))) if matrix else set()
    for index, item in enumerate(matrix):
        if not isinstance(item, dict): continue
        for key, known in (("frontendRefs", front_refs), ("backendRefs", back_refs)):
            for ref in item.get(key, []):
                if ref not in known: result["gaps"].append(f"path-matrix.json[{index}] {key} 未关联证据：{ref}")
    case_file = cases / "cases.json"
    if case_file.is_file():
        data = read_json(case_file); case_list = data.get("cases") if isinstance(data, dict) else data
        if not isinstance(case_list, list): result["gaps"].append("cases.json 必须是数组或包含 cases 数组")
        elif sc:
            by_sid = {x.get("scenarioId"): x for x in sc["scenarios"]}
            for case in case_list:
                if not isinstance(case, dict): continue
                evidence = set().union(*(case_evidence(x) for x in (case.get("steps", []) + case.get("assertions", [])) if isinstance(x, dict)))
                if not evidence: result["gaps"].append(f"{case.get('caseId','<unknown>')} 缺少步骤/断言证据")
                for sid in case.get("scenarioIds", []):
                    item = by_sid.get(sid)
                    if not item: result["gaps"].append(f"场景 {sid} 未在 evidence-scope 声明"); continue
                    for typ, known in (("frontend", front_refs), ("backend", back_refs), ("path", path_refs)):
                        if typ in item.get("requiredEvidence", []) and not evidence & known: result["gaps"].append(f"场景 {sid} 缺少 {typ} 证据绑定")
                    for ref in evidence:
                        if ref not in front_refs | back_refs | path_refs: result["gaps"].append(f"cases.json 证据未声明：{ref}")
    pending = cases / "pending-evidence.json"
    if pending.is_file() and not isinstance(read_json(pending), list): result["gaps"].append("pending-evidence.json 必须是数组")
    result["status"] = "BLOCKED" if result["gaps"] else "PASSED"
    return result


def main():
    import argparse
    p = argparse.ArgumentParser(); p.add_argument("run", type=Path); p.add_argument("--required", action="store_true"); a = p.parse_args()
    result = check(a.run, a.required); print(json.dumps(result, ensure_ascii=False, indent=2)); return 0 if result["status"] == "PASSED" else 2

if __name__ == "__main__": raise SystemExit(main())
