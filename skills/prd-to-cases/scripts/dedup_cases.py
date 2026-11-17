#!/usr/bin/env python3
"""Find duplicate candidates and verify reviewed merges before rendering."""
from __future__ import annotations
import argparse
import hashlib
import json
import re
from pathlib import Path


def text(value):
    if isinstance(value, list):
        return " ".join(text(item) for item in value)
    if isinstance(value, dict):
        return " ".join(f"{k} {text(v)}" for k, v in sorted(value.items()))
    return str(value or "")


def norm(value):
    return re.sub(r"[\W_]+", "", text(value)).lower()


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def contract(case):
    return (norm(case.get("title")),
            tuple(sorted(norm(item) for item in case.get("fixtures", []))),
            tuple(norm(step.get("action")) for step in case.get("steps", [])),
            tuple(norm(row.get("expected")) for row in case.get("assertions", [])))


def shingles(value):
    value = norm(value)
    return {value[i:i + 2] for i in range(len(value) - 1)} or ({value} if value else set())


def similarity(left, right):
    def ratio(a, b):
        a, b = shingles(a), shingles(b)
        return len(a & b) / len(a | b) if a and b else 0.0

    left_actions = " ".join(text(step.get("action")) for step in left.get("steps", []))
    right_actions = " ".join(text(step.get("action")) for step in right.get("steps", []))
    left_expected = " ".join(text(row.get("expected")) for row in left.get("assertions", []))
    right_expected = " ".join(text(row.get("expected")) for row in right.get("assertions", []))
    fields = {
        "title": ratio(left.get("title"), right.get("title")),
        "fixtures": ratio(left.get("fixtures"), right.get("fixtures")),
        "actions": ratio(left_actions, right_actions),
        "expected": ratio(left_expected, right_expected),
        "scenario": 1.0 if set(left.get("scenarioIds", [])) & set(right.get("scenarioIds", [])) else 0.0,
    }
    score = (fields["title"] * .2 + fields["fixtures"] * .2 +
             fields["actions"] * .3 + fields["expected"] * .3)
    return round(score, 4), fields


def candidates_for(cases, threshold=.62):
    candidates = []
    for index, left in enumerate(cases):
        for right in cases[index + 1:]:
            score, fields = similarity(left, right)
            exact = contract(left) == contract(right) and bool(left.get("steps") or left.get("assertions"))
            similar = (fields["title"] == 1 and fields["actions"] >= .25 or
                       fields["fixtures"] >= .65 and fields["actions"] >= .5 and
                       fields["expected"] >= .2 or
                       score >= threshold and fields["actions"] >= .35)
            if exact or similar:
                candidates.append({"caseIds": [left["caseId"], right["caseId"]],
                                   "score": score, "signals": fields, "exact": exact})
    return sorted(candidates, key=lambda item: (-item["exact"], -item["score"], item["caseIds"]))


def refs(case):
    return {ref for group in (case.get("steps", []), case.get("assertions", []))
            for row in group for ref in row.get("evidenceRefs", [])}


def check(cases, report, sealed=True):
    source = report.get("sourceCases")
    if report.get("schemaVersion") != 2 or not isinstance(source, list):
        return ["去重报告缺失或版本过旧"], {}
    gaps, merged = [], {}
    if report.get("sourceHash") != digest(source):
        gaps.append("去重报告来源哈希不一致")
    original = {row.get("caseId"): row for row in source}
    final = {row.get("caseId"): row for row in cases}
    if None in original or len(original) != len(source) or None in final or len(final) != len(cases):
        return gaps + ["用例 ID 缺失或重复"], {}
    candidates = report.get("candidates", [])
    expected_pairs = {tuple(row["caseIds"]) for row in candidates_for(source, report.get("threshold", .62))}
    if {tuple(row.get("caseIds", [])) for row in candidates} != expected_pairs or len(candidates) != len(expected_pairs):
        gaps.append("去重候选与来源用例不一致")
    for row in candidates:
        pair = row.get("caseIds", [])
        if len(pair) != 2 or any(case_id not in original for case_id in pair):
            gaps.append("去重候选包含未知用例")
            continue
        disposition = row.get("reviewerDisposition")
        if disposition not in {"merge", "keep"} or not str(row.get("reviewReason", "")).strip():
            gaps.append(f"{pair}: 缺少合并或保留的处置及理由")
            continue
        if disposition == "keep":
            if contract(original[pair[0]]) == contract(original[pair[1]]):
                gaps.append(f"{pair}: 完全重复的用例必须合并")
            continue
        canonical = row.get("canonicalId")
        if canonical not in pair:
            gaps.append(f"{pair}: canonicalId 必须属于候选用例")
            continue
        old = pair[0] if pair[1] == canonical else pair[1]
        if old in merged and merged[old] != canonical:
            gaps.append(f"{old}: 合并目标冲突")
        merged[old] = canonical
    if set(merged) & set(merged.values()):
        gaps.append("合并目标不能再次被合并")
    if set(final) != set(original) - set(merged):
        gaps.append("最终用例 ID 与合并映射不一致")
    for case_id in set(original) - set(merged) - set(merged.values()):
        if final.get(case_id) != original[case_id]:
            gaps.append(f"{case_id}: 非合并用例已变化，请重新生成候选")
    for old, canonical in merged.items():
        target = final.get(canonical)
        if target is None:
            gaps.append(f"{old}: 保留用例 {canonical} 不存在")
            continue
        for item in (original[old], original[canonical]):
            if not set(item.get("scenarioIds", [])).issubset(target.get("scenarioIds", [])):
                gaps.append(f"{canonical}: 场景关联丢失")
            if not set(item.get("fixtures", [])).issubset(target.get("fixtures", [])):
                gaps.append(f"{canonical}: 前置数据丢失")
            expected = {norm(row.get("expected")) for row in item.get("assertions", [])}
            got = {norm(row.get("expected")) for row in target.get("assertions", [])}
            if not expected.issubset(got):
                gaps.append(f"{canonical}: 断言丢失")
            if not refs(item).issubset(refs(target)):
                gaps.append(f"{canonical}: 证据引用丢失")
    for row in candidates:
        if row.get("reviewerDisposition") == "keep" and len(row.get("caseIds", [])) == 2:
            left, right = row["caseIds"]
            if merged.get(left, left) == merged.get(right, right):
                gaps.append(f"{left}/{right}: 保留决定与合并映射冲突")
    if any(row["exact"] for row in candidates_for(cases)):
        gaps.append("最终用例仍有完全重复项")
    if sealed:
        if report.get("status") != "SEALED" or report.get("finalHash") != digest(cases):
            gaps.append("去重报告未封存或最终用例已变化")
        if report.get("mergedInto") != merged:
            gaps.append("去重报告的旧 ID 映射不一致")
    return gaps, merged


def check_run(run):
    try:
        cases = json.loads((run / "cases/cases.json").read_text(encoding="utf-8"))
        cases = cases.get("cases") if isinstance(cases, dict) else cases
        report = json.loads((run / "cases/dedup-report.json").read_text(encoding="utf-8"))
        return check(cases, report)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError) as exc:
        return [f"去重报告无法读取：{exc}"], {}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", type=Path, help="cases.json")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--threshold", type=float, default=.62)
    parser.add_argument("--seal", action="store_true", help="检查人工合并结果并封存报告")
    args = parser.parse_args()
    payload = json.loads(args.cases.read_text(encoding="utf-8"))
    cases = payload.get("cases") if isinstance(payload, dict) else payload
    if not isinstance(cases, list):
        raise SystemExit("cases.json 必须是数组或包含 cases 数组的对象")
    if args.seal:
        report = json.loads(args.out.read_text(encoding="utf-8"))
        gaps, merged = check(cases, report, sealed=False)
        if gaps:
            print(json.dumps({"status": "BLOCKED", "gaps": gaps}, ensure_ascii=False))
            return 2
        report.update(finalHash=digest(cases), mergedInto=merged, status="SEALED")
    else:
        report = {"schemaVersion": 2, "source": str(args.cases),
                  "sourceCases": cases, "sourceHash": digest(cases),
                  "caseCount": len(cases), "threshold": args.threshold,
                  "candidates": candidates_for(cases, args.threshold),
                  "status": "REVIEW_REQUIRED"}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": report["status"], "cases": len(cases), "candidates": len(report["candidates"])}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
