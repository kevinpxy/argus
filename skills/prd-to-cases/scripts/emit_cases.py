#!/usr/bin/env python3
"""Write cases.json from a step TSV. validate_steps runs before any file is written."""
import argparse
import csv
import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "argus/scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from case_contract import validate_steps
from generation import contract_traps, review_check, review_row

HEADERS = ("caseId", "scenarioId", "title", "priority", "suite", "spec",
           "fixtures", "stepId", "kind", "action", "expected", "exemption",
           "evidence", "assertionEvidence")
ALLOWED_HEADERS = (
    list(HEADERS),
    list(HEADERS[:2]) + ["group"] + list(HEADERS[2:]),
    list(HEADERS) + ["group"],
)
SUITES = {"ui", "api", "performance", "security"}
PRIORITIES = {"P0", "P1", "P2", "P3"}
KINDS = {"action", "setup", "cleanup"}
META = ("title", "priority", "suite", "spec", "scenarioId", "group")


def cell(row, key):
    return (row.get(key) or "").strip()


def parts(value):
    return [part.strip() for part in value.split("|") if part.strip()]


def convert(text, ac_ids=None, review=None, default_group=None):
    reader = csv.DictReader(io.StringIO(text), delimiter="\t")
    if reader.fieldnames not in ALLOWED_HEADERS:
        raise ValueError("TSV header must be " + "\t".join(HEADERS))
    has_group_col = "group" in (reader.fieldnames or [])
    order, groups = [], {}
    for raw in reader:
        case_id = cell(raw, "caseId")
        if not case_id:
            raise ValueError("missing caseId")
        if case_id not in groups:
            order.append(case_id)
            groups[case_id] = []
        groups[case_id].append(raw)
    if not order:
        raise ValueError("用例表为空")
    cases, build_errors, case_groups = [], [], {}
    for case_id in order:
        try:
            cases.append(build(groups[case_id], ac_ids))
            row_group = cell(groups[case_id][0], "group") if has_group_col else ""
            case_groups[case_id] = row_group or (default_group or "").strip()
        except ValueError as exc:
            msg = str(exc)
            build_errors.append(msg if case_id in msg else f"{case_id}: {msg}")
    if build_errors:
        raise ValueError("; ".join(build_errors))
    if isinstance(review, dict):
        review = review["cases"]
    if review is not None:
        if (not isinstance(review, list) or any(not isinstance(row, dict) for row in review)
                or [row.get("caseId") for row in review] != order):
            raise ValueError("review caseIds must match TSV order")
    review_errors = []
    for index, case in enumerate(cases):
        row_review = dict(review[index]) if review is not None else review_row(case)
        if review is None and case_groups.get(case["caseId"]):
            row_review["group"] = case_groups[case["caseId"]]
        case["review"] = row_review
        require_group = review is not None or has_group_col or bool((default_group or "").strip())
        try:
            review_check(case, require_group=require_group)
        except ValueError as exc:
            review_errors.append(str(exc))
    if review_errors:
        raise ValueError("; ".join(review_errors))
    return cases


def build(rows, ac_ids):
    first = rows[0]
    case_id = cell(first, "caseId")
    title = cell(first, "title")
    if (not title or cell(first, "priority") not in PRIORITIES
            or cell(first, "suite") not in SUITES or not parts(cell(first, "scenarioId"))):
        raise ValueError("invalid case fields: " + case_id)
    steps, assertions = [], []
    for row in rows:
        for key in META:
            value = cell(row, key)
            if value and value != cell(first, key):
                raise ValueError(f"{case_id}: {key} differs across steps")
        if row is not first and cell(row, "fixtures") and cell(row, "fixtures") != cell(first, "fixtures"):
            raise ValueError(f"{case_id}: fixtures differ across steps")
        step_id = cell(row, "stepId")
        action = (row.get("action") or "").strip()
        kind = cell(row, "kind") or "action"
        expected = (row.get("expected") or "").strip()
        exemption = (row.get("exemption") or "").strip()
        if not step_id or not action or kind not in KINDS:
            raise ValueError("invalid step: " + case_id)
        if expected and exemption:
            raise ValueError(f"{case_id}: {step_id} has both expected and exemption")
        step = {"id": step_id, "action": action}
        evidence = parts(row.get("evidence") or "")
        if evidence:
            step["evidenceRefs"] = evidence
        if kind != "action":
            step["kind"] = kind
        if exemption:
            step["assertionExemption"] = exemption
        steps.append(step)
        if expected:
            assertion = {"stepId": step_id, "expected": expected}
            assertion_evidence = parts(row.get("assertionEvidence") or "")
            if assertion_evidence:
                assertion["evidenceRefs"] = assertion_evidence
            assertions.append(assertion)
    case = {
        "schemaVersion": 1, "caseId": case_id, "scenarioIds": parts(cell(first, "scenarioId")),
        "title": title, "suite": cell(first, "suite"), "priority": cell(first, "priority"),
        "fixtures": parts(cell(first, "fixtures")), "steps": steps, "assertions": assertions,
        "reviewStatus": "draft", "automationIntent": cell(first, "suite"),
    }
    validate_steps(case["steps"], case["assertions"])
    task = {"scenarioIds": case["scenarioIds"]}
    if ac_ids is not None:
        task["acIds"] = ac_ids
    contract_traps(case, task)
    return case


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tsv", type=Path, required=True)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--ac-ids", help="Comma-separated AC ids owned by this task")
    parser.add_argument("--group", help="Default business group (场景名称) for cases without a TSV group column")
    parser.add_argument("--review", type=Path, help="Review rows with grouped source mappings; defaults to 1:1 TSV text")
    parser.add_argument("--check", action="store_true", help="Validate only; write nothing")
    args = parser.parse_args()
    if not args.check and args.out is None:
        parser.error("--out is required unless --check")
    ac_ids = [part.strip() for part in args.ac_ids.split(",") if part.strip()] if args.ac_ids else None
    try:
        review = json.loads(args.review.read_text(encoding="utf-8")) if args.review else None
        cases = convert(args.tsv.read_text(encoding="utf-8"), ac_ids, review, default_group=args.group)
    except (OSError, ValueError, csv.Error, KeyError, TypeError) as exc:
        print(json.dumps({"schemaVersion": 1, "status": "BLOCKED", "reason": str(exc)}, ensure_ascii=False))
        return 2
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(cases, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    steps = sum(len(case["steps"]) for case in cases)
    print(json.dumps({"schemaVersion": 1, "status": "PASSED", "cases": len(cases), "steps": steps,
                      "reviewChecks": {case["caseId"]: review_check(case) for case in cases}},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
