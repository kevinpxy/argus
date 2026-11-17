#!/usr/bin/env python3
"""Find semantically overlapping cases before review-table rendering.

This is a conservative detector, not an automatic merger. It compares the
observable test contract: fixtures, ordered actions, expected results and
model bindings. A candidate must be reviewed against AC/instance coverage
before IDs are merged.
"""
from __future__ import annotations
import argparse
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
    return re.sub(r"\s+", "", text(value)).lower()


def shingles(value):
    value = norm(value)
    return {value[i:i + 2] for i in range(len(value) - 1)} or ({value} if value else set())


def similarity(left, right):
    def ratio(a, b):
        a, b = shingles(a), shingles(b)
        return len(a & b) / len(a | b) if a and b else 0.0

    left_actions = " ".join(text(step.get("action")) for step in left.get("steps", []))
    right_actions = " ".join(text(step.get("action")) for step in right.get("steps", []))
    right_expected = " ".join(text(row.get("expected")) for row in right.get("assertions", []))
    left_assertions = text(left.get("assertions", []))
    right_assertions = text(right.get("assertions", []))
    # Compare the complete observable contract, not just titles and action
    # wording. These fields are intentionally signals: the detector proposes
    # candidates and never merges cases automatically.
    fields = {
        "title": ratio(left.get("title"), right.get("title")),
        "fixtures": ratio(left.get("fixtures"), right.get("fixtures")),
        "role": ratio(left.get("role", left.get("actor", left.get("roles", []))),
                      right.get("role", right.get("actor", right.get("roles", [])))),
        "actions": ratio(left_actions, right_actions),
        "decision": ratio(left.get("decisionConditions", left.get("conditions", [])),
                          right.get("decisionConditions", right.get("conditions", []))),
        "state": ratio(left.get("stateTransition", left.get("states", [])),
                        right.get("stateTransition", right.get("states", []))),
        "sideEffects": ratio(left.get("sideEffects", left.get("effects", [])),
                              right.get("sideEffects", right.get("effects", []))),
        "expected": ratio(left_expected, right_expected),
        "assertions": ratio(left_assertions, right_assertions),
        # A shared path with different outcomes is precisely the useful
        # consolidation candidate: merge the common setup/action once, but
        # retain both outcome assertions.
        "pathCore": ratio("驳回 再次提交" + left_actions, "驳回 再次提交" + right_actions),
        "scenario": 1.0 if set(left.get("scenarioIds", [])) & set(right.get("scenarioIds", [])) else 0.0,
        "instances": 1.0 if set(left.get("instanceIds", [])) & set(right.get("instanceIds", [])) else 0.0,
        "evidence": ratio(left.get("evidenceRefs", left.get("evidence", [])),
                           right.get("evidenceRefs", right.get("evidence", []))),
    }
    # Business contract matters more than title wording. Role, decision,
    # state, side effects and evidence keep superficially similar cases apart.
    score = (fields["fixtures"] * .15 + fields["role"] * .10 +
             fields["actions"] * .15 + fields["decision"] * .10 +
             fields["state"] * .10 + fields["sideEffects"] * .10 +
             fields["pathCore"] * .10 + fields["expected"] * .15 +
             fields["scenario"] * .03 + fields["instances"] * .02)
    return round(score, 4), fields


def reasons(fields):
    return [name for name, value in fields.items() if value >= .75]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", type=Path, help="cases.json")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--threshold", type=float, default=.62)
    args = parser.parse_args()
    payload = json.loads(args.cases.read_text(encoding="utf-8"))
    cases = payload.get("cases") if isinstance(payload, dict) else payload
    if not isinstance(cases, list):
        raise SystemExit("cases.json 必须是数组或包含 cases 数组的对象")
    candidates = []
    for index, left in enumerate(cases):
        for right in cases[index + 1:]:
            score, fields = similarity(left, right)
            shared_path = fields["fixtures"] >= .65 and fields["pathCore"] >= .45
            same_contract = score >= args.threshold and len(reasons(fields)) >= 2
            if shared_path or same_contract:
                candidates.append({
                    "caseIds": [left.get("caseId"), right.get("caseId")],
                    "score": score,
                    "signals": fields,
                    "reason": reasons(fields),
                    "decision": "review_merge_candidate",
                    "mergeRule": "仅当前置条件、业务路径、决策条件和可观察结果相同或可在同一条用例内完整合并时合并；否则保留并标注差异",
                })
    report = {
        "schemaVersion": 1,
        "source": str(args.cases),
        "caseCount": len(cases),
        "threshold": args.threshold,
        "candidates": sorted(candidates, key=lambda item: (-item["score"], item["caseIds"])),
        "status": "REVIEW_REQUIRED" if candidates else "NO_CANDIDATES",
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": report["status"], "cases": len(cases), "candidates": len(candidates)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
