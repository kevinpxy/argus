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

SCREENING_POLICY = {"version": 1, "rule": "lossless-merge-prerequisites-only"}
ORIGIN_FIELDS = ("planRef", "originHash", "taskId", "receiptHash", "rawHash")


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


def config_of():
    return read(Path(__file__).resolve().parents[2] / "decision-router/references/questions.json")


def screened_row(left, right):
    # Structural incompatibility proves only that this merger must retain both cases.
    try:
        merge_case({k: v for k, v in left.items() if k != "review"},
                   {k: v for k, v in right.items() if k != "review"})
    except ValueError as exc:
        return {"caseIds": [left["caseId"], right["caseId"]], "disposition": "uncertain",
                "reason": "确定性预筛保留，未判断语义等价：" + str(exc),
                "screeningRule": SCREENING_POLICY["rule"]}
    return None


def pair_key(plan, pair):
    by_id = {case["caseId"]: case for case in plan["sourceCases"]}
    return digest({"cases": sorted([by_id[cid] for cid in pair], key=lambda c: c["caseId"]),
                   "question": plan["question"], "thresholds": plan["thresholds"],
                   "screeningPolicy": plan.get("screeningPolicy")})


def plan_run(run, batch_size=40):
    if batch_size < 1:
        raise ValueError("batch-size 必须大于零")
    source = cases_of(read(run / "cases/cases.json"))
    path = run / "cases/dedup/plan.json"
    config, reusable = config_of(), {}
    if path.exists():
        previous = read(path)
        validate_plan(previous)
        same_policy = (previous.get("question") == config["questions"]["case_equivalence"]
                       and previous.get("thresholds") == config["dedupThresholds"]
                       and previous.get("screeningPolicy") == SCREENING_POLICY)
        report_path = run / "cases/dedup-report.json"
        report = read(report_path) if report_path.exists() else {}
        applied = (report.get("finalHash") == digest(source)
                   and report.get("sourceHash") == previous["sourceHash"])
        if same_policy and (previous["sourceHash"] == digest(source) or applied):
            available_origins(run, previous)
            if applied:
                gaps, _ = check_run(run)
                if gaps:
                    raise ValueError("；".join(gaps))
            return previous
        if applied and previous["sourceHash"] != digest(source):
            raise ValueError("题目或策略变化且当前为合并结果，请先恢复 sourceCases 后重新计划")
        snapshot_ref = f"cases/dedup/history/{digest(previous)}.json"
        # Preserve immutable originals; reused rows always point to the original task.
        write(run / snapshot_ref, previous)
        if report:
            write(run / f"cases/dedup/history/{digest(previous)}.report.json", report)
        reusable = available_origins(run, previous, snapshot_ref)
    plan = {"schemaVersion": 3, "sourceHash": digest(source), "sourceCases": source,
            "question": config["questions"]["case_equivalence"],
            "thresholds": config["dedupThresholds"], "screeningPolicy": SCREENING_POLICY,
            "screenedPairs": [], "reusedPairs": [], "tasks": []}
    pairs = []
    for i, left in enumerate(source):
        for right in source[i + 1:]:
            pair = [left["caseId"], right["caseId"]]
            screened, key = screened_row(left, right), pair_key(plan, pair)
            if screened:
                plan["screenedPairs"].append(screened)
            elif key in reusable:
                plan["reusedPairs"].append({"caseIds": pair, **reusable[key]})
            else:
                pairs.append(pair)
    revision = digest({"source": source, "question": plan["question"],
                       "thresholds": plan["thresholds"], "policy": SCREENING_POLICY,
                       "modelPairs": pairs, "batchSize": batch_size})[:16]
    plan["tasks"] = [{"taskId": f"dedup-{revision}-{i // batch_size + 1:04d}",
                      "casePairs": pairs[i:i + batch_size], "taskType": "case-dedup",
                      "output": f"results/dedup-{revision}-{i // batch_size + 1:04d}.json"}
                     for i in range(0, len(pairs), batch_size)]
    plan["counts"] = {"totalPairs": len(source) * (len(source) - 1) // 2,
                      "screenedPairs": len(plan["screenedPairs"]),
                      "reusedPairs": len(plan["reusedPairs"]), "modelPairs": len(pairs)}
    plan["planHash"] = digest(plan)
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
    if probabilities["distinct"] > thresholds["distinct"]:
        return "keep"
    return "uncertain"


def union(left, right):
    return left + [copy.deepcopy(item) for item in right if item not in left]


def merge_case(left, right):
    # Semantic equivalence alone cannot supply a safe step mapping for different structures.
    if len(left["steps"]) != len(right["steps"]):
        raise ValueError("步骤数量不同，需人工确认步骤映射")
    result = copy.deepcopy(left)
    flexible = {"caseId", "title", "steps", "assertions", "priority", "reviewStatus", "review"}
    for key in sorted(set(left) | set(right)):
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
        for key in sorted(set(target) | set(source)):
            if key in {"id", "action"}:
                continue
            a, b = target.get(key), source.get(key)
            if isinstance(a, list) or isinstance(b, list):
                if a is not None and not isinstance(a, list) or b is not None and not isinstance(b, list):
                    raise ValueError("步骤字段类型冲突")
                target[key] = union(a or [], b or [])
            elif a != b:
                raise ValueError(f"步骤字段 {key} 冲突")
    assertion_mapping = {}
    for index, assertion in enumerate(right["assertions"]):
        item = copy.deepcopy(assertion)
        item["stepId"] = mapping[item["stepId"]]
        existing = next((x for x in result["assertions"] if {k: v for k, v in x.items() if k != "evidenceRefs"} == {k: v for k, v in item.items() if k != "evidenceRefs"}), None)
        if existing is None:
            result["assertions"].append(item)
            existing = item
        elif item.get("evidenceRefs"):
            existing["evidenceRefs"] = union(existing.get("evidenceRefs", []), item["evidenceRefs"])
        assertion_mapping[index] = result["assertions"].index(existing)
    validate_steps(result["steps"], result["assertions"])
    if "review" in left or "review" in right:
        result["review"] = merge_review(left, right, mapping, assertion_mapping)
        from generation import review_check
        review_check(result)
    return result


def merge_review(left, right, steps, assertions):
    from generation import review_check, review_row

    review_check(left)
    review_check(right)
    a, b = copy.deepcopy(review_row(left)), copy.deepcopy(review_row(right))
    b["caseId"] = a["caseId"]
    b["stepSources"] = [[steps[sid] for sid in group] for group in b["stepSources"]]
    b["expectedSources"] = [[assertions[index] for index in group] for group in b["expectedSources"]]
    if "stepExemptions" in b:
        b["stepExemptions"] = {steps[sid]: reason for sid, reason in b["stepExemptions"].items()}
    if "assertionExemptions" in b:
        b["assertionExemptions"] = {str(assertions[int(index)]): reason
                                  for index, reason in b["assertionExemptions"].items()}
    mappings = {"stepSources", "expectedSources"}
    if {k: v for k, v in a.items() if k not in mappings} != {k: v for k, v in b.items() if k not in mappings}:
        raise ValueError("评审文案不兼容，保留独立用例")
    for field in mappings:
        a[field] = [union(x, y) for x, y in zip(a[field], b[field])]
    return a


def validate_plan(plan):
    source = cases_of(plan["sourceCases"])
    expected = {(a["caseId"], b["caseId"]) for i, a in enumerate(source) for b in source[i + 1:]}
    tasks = plan["tasks"]
    task_ids = [task["taskId"] for task in tasks]
    if any(not isinstance(tid, str) or not tid or Path(tid).name != tid or tid in {".", ".."}
           for tid in task_ids):
        raise ValueError("去重任务 ID 无效")
    pairs = [tuple(pair) for task in tasks for pair in task["casePairs"]]
    screened, reused = plan.get("screenedPairs", []), plan.get("reusedPairs", [])
    pairs += [tuple(row["caseIds"]) for row in screened + reused]
    if (plan.get("schemaVersion") != 3 or digest(source) != plan.get("sourceHash")
            or len(set(task_ids)) != len(tasks)
            or len(pairs) != len(expected) or set(pairs) != expected):
        raise ValueError("去重计划缺少或重复用例对/任务，或来源已变化")
    if "screeningPolicy" in plan:
        if plan.get("planHash") != digest({k: v for k, v in plan.items() if k != "planHash"}):
            raise ValueError("去重计划 planHash 不一致")
        if plan["screeningPolicy"] == SCREENING_POLICY:
            actual = [row for i, left in enumerate(source) for right in source[i + 1:]
                      if (row := screened_row(left, right))]
            if screened != actual:
                raise ValueError("确定性预筛记录与完整用例不一致")
        counts = {"totalPairs": len(expected), "screenedPairs": len(screened),
                  "reusedPairs": len(reused),
                  "modelPairs": sum(len(task["casePairs"]) for task in tasks)}
        if plan.get("counts") != counts:
            raise ValueError("去重计数与计划不一致")
    elif screened or reused:
        raise ValueError("旧计划不能包含未登记的预筛或复用")


def local_ref(run, value):
    if not isinstance(value, str) or not value:
        raise ValueError("判断引用必须在 run 内")
    ref = Path(value)
    if (ref.is_absolute() or ".." in ref.parts
            or not (run / ref).resolve().is_relative_to(run.resolve())):
        raise ValueError("判断引用必须在 run 内")
    return run / ref


def task_decisions(run, plan, task, cache):
    key = (plan["sourceHash"], task["taskId"])
    if key in cache:
        return cache[key]
    receipt_ref = local_ref(run, f"cases/dedup/results/{task['taskId']}.json")
    if receipt_ref not in cache:
        cache[receipt_ref] = read(receipt_ref)
    receipt = cache[receipt_ref]
    if receipt.get("sourceHash") != plan["sourceHash"] or receipt.get("taskId") != task["taskId"]:
        raise ValueError("去重回执来源或任务不匹配")
    rows = receipt.get("decisions", [])
    if len(rows) != len(task["casePairs"]) or sorted(row.get("caseIds", []) for row in rows) != sorted(task["casePairs"]):
        raise ValueError("去重回执缺少或重复用例对")
    decisions = []
    for row in rows:
        disposition = classify(row, plan["thresholds"])
        if row.get("probabilities") is not None:
            ref = local_ref(run, row.get("rawEvidenceRef"))
            if ref not in cache:
                cache[ref] = read(ref)
            raw = cache[ref]
            answer = raw.get("answers", {}).get(row.get("questionId"))
            if not raw.get("model") or not answer or answer.get("probabilities") != row["probabilities"]:
                raise ValueError("判断概率与模型原始回执不一致")
        decisions.append({**row, "disposition": disposition})
    cache[key] = decisions
    return decisions


def reused_decision(run, plan, entry, cache):
    ref = local_ref(run, entry["planRef"])
    if ref not in cache:
        cache[ref] = read(ref)
        validate_plan(cache[ref])
    origin = cache[ref]
    if digest(origin) != entry["originHash"] or pair_key(plan, entry["caseIds"]) != pair_key(origin, entry["caseIds"]):
        raise ValueError("复用来源、用例内容、题目、阈值或策略已变化")
    task = next((task for task in origin["tasks"] if task["taskId"] == entry["taskId"]), None)
    if task is None:
        raise ValueError("复用判断缺少原始任务")
    row = next((row for row in task_decisions(run, origin, task, cache)
                if set(row["caseIds"]) == set(entry["caseIds"])), None)
    if row is None or row.get("probabilities") is None:
        raise ValueError("复用判断缺少有效原始概率")
    receipt_ref = local_ref(run, f"cases/dedup/results/{task['taskId']}.json")
    if (digest(cache[receipt_ref]) != entry["receiptHash"]
            or digest(cache[local_ref(run, row["rawEvidenceRef"])]) != entry["rawHash"]):
        raise ValueError("复用判断原始回执内容已变化")
    return {**row, "caseIds": entry["caseIds"], "reusedFrom": {
        k: entry[k] for k in ORIGIN_FIELDS}}


def available_origins(run, plan, snapshot_ref=None):
    """Reuse validated original receipts, never report dispositions or copied probabilities."""
    validate_plan(plan)
    found, cache = {}, {}
    for task in plan["tasks"]:
        if not local_ref(run, f"cases/dedup/results/{task['taskId']}.json").exists():
            continue
        for row in task_decisions(run, plan, task, cache):
            if snapshot_ref and row.get("probabilities") is not None:
                found[pair_key(plan, row["caseIds"])] = {
                    "planRef": snapshot_ref, "originHash": digest(plan), "taskId": task["taskId"],
                    "receiptHash": digest(cache[local_ref(run, f"cases/dedup/results/{task['taskId']}.json")]),
                    "rawHash": digest(cache[local_ref(run, row["rawEvidenceRef"])])}
    for entry in plan.get("reusedPairs", []):
        reused_decision(run, plan, entry, cache)
        found[pair_key(plan, entry["caseIds"])] = {
            k: entry[k] for k in ORIGIN_FIELDS}
    return found


def decisions_for(run, plan):
    validate_plan(plan)
    config = config_of()
    if plan.get("thresholds") != config["dedupThresholds"] or plan.get("question") != config["questions"]["case_equivalence"]:
        raise ValueError("去重题目或阈值已变化，需重新计划")
    if "screeningPolicy" in plan and plan["screeningPolicy"] != SCREENING_POLICY:
        raise ValueError("去重预筛策略已变化，需重新计划")
    decisions, cache = copy.deepcopy(plan.get("screenedPairs", [])), {}
    for entry in plan.get("reusedPairs", []):
        decisions.append(reused_decision(run, plan, entry, cache))
    for task in plan["tasks"]:
        decisions.extend(task_decisions(run, plan, task, cache))
    by_pair = {frozenset(row["caseIds"]): row for row in decisions}
    return [by_pair[frozenset((a["caseId"], b["caseId"]))]
            for i, a in enumerate(plan["sourceCases"]) for b in plan["sourceCases"][i + 1:]]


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
              "mergedInto": merged, "decisions": decisions,
              "planHash": plan.get("planHash"), "counts": plan.get("counts")}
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
                or report.get("planHash") != plan.get("planHash") or report.get("counts") != plan.get("counts")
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
            result = {"status": "PLANNED", "tasks": len(plan["tasks"]), "counts": plan.get("counts")}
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
