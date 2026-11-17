#!/usr/bin/env python3
"""Plan parallel semantic review and apply audited, lossless case merges."""
from __future__ import annotations
import argparse
import copy
import hashlib
import math
import sys
import json
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "argus/scripts"))
from case_contract import validate_steps


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def cases_of(payload):
    cases = payload.get("cases") if isinstance(payload, dict) else payload
    if not isinstance(cases, list):
        raise ValueError("cases.json 必须包含用例数组")
    ids = []
    for case in cases:
        if not isinstance(case, dict) or not isinstance(case.get("caseId"), str) or not case["caseId"]:
            raise ValueError("用例 ID 缺失")
        validate_steps(case.get("steps"), case.get("assertions"))
        ids.append(case["caseId"])
    if len(set(ids)) != len(ids):
        raise ValueError("用例 ID 重复")
    return cases


def plan_run(run, batch_size=40):
    if batch_size < 1:
        raise ValueError("batch-size 必须大于零")
    source = cases_of(read(run / "cases/cases.json"))
    path = run / "cases/dedup/plan.json"
    if path.exists():
        plan = read(path)
        if plan.get("sourceHash") == digest(source):
            return plan
        report = read(run / "cases/dedup-report.json") if (run / "cases/dedup-report.json").exists() else {}
        if report.get("finalHash") == digest(source) and report.get("sourceHash") == plan.get("sourceHash"):
            return plan
        raise ValueError("用例已变化；请归档 cases/dedup 和 dedup-report.json 后重新计划")
    config = read(Path(__file__).resolve().parents[2] / "decision-router/references/questions.json")
    pairs = [[a["caseId"], b["caseId"]] for i, a in enumerate(source) for b in source[i + 1:]]
    tasks = [{"taskId": f"dedup-{i // batch_size + 1:04d}", "casePairs": pairs[i:i + batch_size],
              "output": f"results/dedup-{i // batch_size + 1:04d}.json", "taskType": "case-dedup"}
             for i in range(0, len(pairs), batch_size)]
    plan = {"schemaVersion": 3, "sourceHash": digest(source), "sourceCases": source,
            "question": config["questions"]["case_equivalence"],
            "thresholds": config["dedupThresholds"], "tasks": tasks}
    write(path, plan)
    return plan


def classify(row, thresholds):
    if not str(row.get("reason", "")).strip():
        raise ValueError("判断缺少理由")
    probabilities = row.get("probabilities")
    if probabilities is None and str(row.get("error", "")).strip():
        return "uncertain"
    if not isinstance(probabilities, dict) or set(probabilities) != {"equivalent", "distinct", "uncertain"}:
        raise ValueError("判断概率选项不完整")
    values = list(probabilities.values())
    if any(isinstance(x, bool) or not isinstance(x, (float, int)) or not math.isfinite(x) or not 0 <= x <= 1 for x in values) or abs(sum(values) - 1) > 1e-6:
        raise ValueError("判断概率无效")
    if probabilities["equivalent"] >= thresholds["equivalent"]:
        return "merge"
    if probabilities["distinct"] >= thresholds["distinct"]:
        return "keep"
    return "uncertain"


def union(left, right):
    return left + [copy.deepcopy(item) for item in right if item not in left]


def merge_case(left, right):
    # Semantic equivalence alone cannot supply a safe step mapping for different structures.
    if len(left["steps"]) != len(right["steps"]):
        raise ValueError("步骤数量不同，需人工确认步骤映射")
    result = copy.deepcopy(left)
    flexible = {"caseId", "title", "steps", "assertions", "priority", "reviewStatus"}
    for key in set(left) | set(right):
        if key in flexible:
            continue
        a, b = left.get(key), right.get(key)
        if isinstance(a, list) and isinstance(b, list):
            result[key] = union(a, b)
        elif a != b:
            raise ValueError(f"字段 {key} 不同，保留独立用例")
    if left.get("reviewStatus", "draft") != "draft" or right.get("reviewStatus", "draft") != "draft":
        raise ValueError("已评审用例需要重新确认，保留原项")
    priorities = [item.get("priority") for item in (left, right) if item.get("priority")]
    if priorities:
        result["priority"] = min(priorities)
    mapping = {}
    for target, source in zip(result["steps"], right["steps"]):
        if target.get("kind", "action") != source.get("kind", "action"):
            raise ValueError("步骤类型不同")
        mapping[source["id"]] = target["id"]
        for key in set(target) | set(source):
            if key in {"id", "action"}:
                continue
            a, b = target.get(key), source.get(key)
            if isinstance(a, list) or isinstance(b, list):
                if a is not None and not isinstance(a, list) or b is not None and not isinstance(b, list):
                    raise ValueError("步骤字段类型冲突")
                target[key] = union(a or [], b or [])
            elif a != b:
                raise ValueError(f"步骤字段 {key} 冲突")
    for assertion in right["assertions"]:
        item = copy.deepcopy(assertion)
        item["stepId"] = mapping[item["stepId"]]
        existing = next((x for x in result["assertions"] if {k: v for k, v in x.items() if k != "evidenceRefs"} == {k: v for k, v in item.items() if k != "evidenceRefs"}), None)
        if existing is None:
            result["assertions"].append(item)
        elif item.get("evidenceRefs"):
            existing["evidenceRefs"] = union(existing.get("evidenceRefs", []), item["evidenceRefs"])
    validate_steps(result["steps"], result["assertions"])
    return result


def decisions_for(run, plan):
    source = cases_of(plan["sourceCases"])
    expected = {tuple((a["caseId"], b["caseId"])) for i, a in enumerate(source) for b in source[i + 1:]}
    tasks = plan["tasks"]
    pairs = [tuple(pair) for task in tasks for pair in task["casePairs"]]
    if (plan.get("schemaVersion") != 3 or digest(source) != plan.get("sourceHash")
            or len({task["taskId"] for task in tasks}) != len(tasks)
            or len(pairs) != len(expected) or set(pairs) != expected):
        raise ValueError("去重计划缺少或重复用例对/任务，或来源已变化")
    config = read(Path(__file__).resolve().parents[2] / "decision-router/references/questions.json")
    if plan.get("thresholds") != config["dedupThresholds"] or plan.get("question") != config["questions"]["case_equivalence"]:
        raise ValueError("去重题目或阈值已变化，需重新计划")
    decisions, raw_responses = [], {}
    for task in plan["tasks"]:
        receipt = read(run / f"cases/dedup/results/{task['taskId']}.json")
        if receipt.get("sourceHash") != plan["sourceHash"] or receipt.get("taskId") != task["taskId"]:
            raise ValueError("去重回执来源或任务不匹配")
        rows = receipt.get("decisions", [])
        if len(rows) != len(task["casePairs"]) or sorted(row.get("caseIds", []) for row in rows) != sorted(task["casePairs"]):
            raise ValueError("去重回执缺少或重复用例对")
        for row in rows:
            disposition = classify(row, plan["thresholds"])
            if row.get("probabilities") is not None:
                ref = Path(row.get("rawEvidenceRef", ""))
                if ref.is_absolute() or ".." in ref.parts or not ref.parts:
                    raise ValueError("原始判断引用必须在 run 内")
                if ref not in raw_responses:
                    raw_responses[ref] = read(run / ref)
                raw = raw_responses[ref]
                answer = raw.get("answers", {}).get(row.get("questionId"))
                if not raw.get("model") or not answer or answer.get("probabilities") != row["probabilities"]:
                    raise ValueError("判断概率与模型原始回执不一致")
            decisions.append({**row, "disposition": disposition})
    return decisions


def merged_cases(plan, decisions):
    source = plan["sourceCases"]
    by_pair = {frozenset(row["caseIds"]): row for row in decisions}
    groups, final, merged = [], [], {}
    for case in source:
        for index, group in enumerate(groups):
            comparisons = [by_pair[frozenset((member, case["caseId"]))] for member in group]
            if not all(row["disposition"] == "merge" for row in comparisons):
                continue
            try:
                combined = merge_case(final[index], case)
            except ValueError as exc:
                for row in comparisons:
                    row.update(disposition="uncertain", reason=row["reason"] + "；" + str(exc))
                continue
            final[index] = combined
            merged[case["caseId"]] = group[0]
            group.append(case["caseId"])
            break
        else:
            groups.append([case["caseId"]])
            final.append(copy.deepcopy(case))
    for row in decisions:
        a, b = row["caseIds"]
        if row["disposition"] == "merge" and merged.get(a, a) != merged.get(b, b):
            row.update(disposition="uncertain", reason=row["reason"] + "；组内存在未确认等价关系，保留独立项")
    return final, merged


def apply_run(run):
    path = run / "cases/cases.json"
    payload = read(path)
    current = cases_of(payload)
    plan = read(run / "cases/dedup/plan.json")
    if digest(plan["sourceCases"]) != plan["sourceHash"]:
        raise ValueError("去重计划来源哈希不一致")
    decisions = decisions_for(run, plan)
    final, merged = merged_cases(plan, decisions)
    if digest(current) not in {plan["sourceHash"], digest(final)}:
        raise ValueError("用例已变化，拒绝覆盖")
    report = {"schemaVersion": 3, "status": "APPLIED", "sourceCases": plan["sourceCases"],
              "sourceHash": plan["sourceHash"], "finalHash": digest(final),
              "mergedInto": merged, "decisions": decisions}
    write(run / "cases/dedup-report.json", report)
    if isinstance(payload, dict):
        payload["cases"] = final
    else:
        payload = final
    write(path, payload)
    return report


def check_run(run):
    try:
        plan = read(run / "cases/dedup/plan.json")
        report = read(run / "cases/dedup-report.json")
        source = cases_of(plan["sourceCases"])
        if plan.get("sourceHash") != digest(source):
            raise ValueError("去重计划来源哈希不一致")
        decisions = decisions_for(run, plan)
        final, merged = merged_cases(plan, decisions)
        if (report.get("schemaVersion") != 3 or report.get("status") != "APPLIED"
                or report.get("sourceCases") != source or report.get("sourceHash") != digest(source)
                or report.get("finalHash") != digest(final) or report.get("mergedInto") != merged
                or report.get("decisions") != decisions
                or digest(cases_of(read(run / "cases/cases.json"))) != digest(final)):
            raise ValueError("去重报告或最终用例已变化，需重新 apply")
        return [], merged
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        return [f"去重未完成：{exc}"], {}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("plan", "apply", "check"):
        child = sub.add_parser(command)
        child.add_argument("run", type=Path)
        if command == "plan":
            child.add_argument("--batch-size", type=int, default=40)
    args = parser.parse_args()
    try:
        if args.command == "plan":
            plan = plan_run(args.run, args.batch_size)
            result = {"status": "PLANNED", "tasks": len(plan["tasks"])}
        elif args.command == "apply":
            report = apply_run(args.run)
            result = {"status": report["status"], "merged": len(report["mergedInto"])}
        else:
            gaps, merged = check_run(args.run)
            result = {"status": "BLOCKED" if gaps else "PASSED", "gaps": gaps, "merged": merged}
        print(json.dumps(result, ensure_ascii=False))
        return 2 if result["status"] == "BLOCKED" else 0
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(json.dumps({"status": "BLOCKED", "reason": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
