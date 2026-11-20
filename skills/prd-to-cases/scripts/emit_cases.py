#!/usr/bin/env python3
"""Write cases.json from a step TSV. validate_steps runs before any file is written."""
import argparse
import csv
import io
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "argus/scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from case_contract import validate_steps
from generation import check_draft, contract_traps, require, review_check, review_row, seal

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


def _record_validation_metric(root, started, status, task_id, error_reason=None):
    argus_scripts = str(Path(__file__).resolve().parents[2] / "argus/scripts")
    if argus_scripts not in sys.path:
        sys.path.insert(0, argus_scripts)
    from metrics import record
    extra = {"contractErrorRetries": 0, "command": "seal", "task": task_id}
    if error_reason:
        extra["reason"] = str(error_reason)[:300]
    record(root / "validation.metrics.jsonl", "validation", started, status, **extra)


def _run_atomic_seal(args, ac_ids, review):
    started = time.monotonic()
    task_id = args.seal
    root = args.root.resolve() if args.root else (
        args.plan.resolve().parent if args.plan else (
            args.out.resolve().parents[2] if args.out and args.out.resolve().parent.parent.name == task_id else None
        )
    )
    if root is None:
        raise ValueError("--seal 需要 --root <generation目录>（或 --plan）")
    plan_path = (args.plan or root / "plan.json").resolve()
    state_path = (args.state or root / "state.json").resolve()
    status = "BLOCKED"
    error_reason = None
    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        state = json.loads(state_path.read_text(encoding="utf-8"))
        task_map = {t["taskId"]: t for t in plan.get("tasks") or [] if isinstance(t, dict) and t.get("taskId")}
        require(task_id in task_map, f"unknown task: {task_id}")
        task = task_map[task_id]
        attempts = state.get("attempts") or {}
        attempt = attempts.get(task_id)
        require(type(attempt) is int and attempt > 0, f"invalid attempt for {task_id}")
        attempt_dir = (root / task_id / str(attempt)).resolve()
        tsv_resolved = args.tsv.resolve()
        if tsv_resolved.is_relative_to(attempt_dir):
            raise ValueError(f"TSV 不得放在独占输出目录 {attempt_dir} 内，请写到 {root / f'{task_id}.rows.tsv'}")

        effective_ac_ids = ac_ids if ac_ids is not None else (task.get("acIds") or None)
        effective_group = args.group if args.group else (
            task["group"].strip() if isinstance(task.get("group"), str) and task["group"].strip() else None
        )
        cases = convert(tsv_resolved.read_text(encoding="utf-8"), effective_ac_ids, review, default_group=effective_group)

        if args.retry_case_ids:
            retry_ids = [item.strip() for item in args.retry_case_ids.split(",") if item.strip()]
            require(retry_ids, "empty retry case IDs")
            state.setdefault("retryCaseIds", {})[task_id] = retry_ids

        if plan.get("phase") == "cases":
            check_draft(root.parent.parent, root, receipt_only=True)

        notes_text = None
        if "notes.md" in (task.get("outputFiles") or []):
            notes_target = attempt_dir / "notes.md"
            if args.notes is not None:
                notes_src = args.notes.resolve()
                require(notes_src.is_file(), f"missing notes file: {args.notes}")
                if notes_src != notes_target:
                    notes_text = notes_src.read_text(encoding="utf-8")
            elif not notes_target.is_file():
                fallback_notes = root / f"{task_id}.notes.md"
                require(fallback_notes.is_file(), f"missing notes file: 请传入 --notes 或写入 {fallback_notes}")
                notes_text = fallback_notes.read_text(encoding="utf-8")

        attempt_dir.mkdir(parents=True, exist_ok=True)
        if notes_text is not None:
            (attempt_dir / "notes.md").write_text(notes_text, encoding="utf-8")
        out_cases = args.out.resolve() if args.out else (attempt_dir / "cases.json")
        out_cases.parent.mkdir(parents=True, exist_ok=True)
        out_cases.write_text(json.dumps(cases, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        seal_res = seal(plan, state, root, task_id, json.loads(args.gaps))
        status = "PASSED"
        steps = sum(len(case["steps"]) for case in cases)
        return {
            "schemaVersion": 1,
            "status": "PASSED",
            "cases": len(cases),
            "steps": steps,
            "reviewChecks": {case["caseId"]: review_check(case) for case in cases},
            **seal_res,
        }
    except (OSError, ValueError, csv.Error, KeyError, TypeError, json.JSONDecodeError) as exc:
        error_reason = str(exc)
        raise
    finally:
        if root.is_dir():
            _record_validation_metric(root, started, status, task_id, error_reason)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tsv", type=Path, required=True)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--ac-ids", help="Comma-separated AC ids owned by this task")
    parser.add_argument("--group", help="Default business group (场景名称) for cases without a TSV group column")
    parser.add_argument("--review", type=Path, help="Review rows with grouped source mappings; defaults to 1:1 TSV text")
    parser.add_argument("--check", action="store_true", help="Validate only; write nothing")
    parser.add_argument("--root", type=Path, help="Generation directory (for --seal)")
    parser.add_argument("--plan", type=Path, help="Optional generation plan.json (defaults to <root>/plan.json)")
    parser.add_argument("--state", type=Path, help="Optional generation state.json (defaults to <root>/state.json)")
    parser.add_argument("--notes", type=Path, help="Optional task notes.md to copy into attempt dir during --seal")
    parser.add_argument("--seal", metavar="TASK_ID", help="Validate TSV, write attempt outputs, and seal result.json atomically")
    parser.add_argument("--retry-case-ids", help="Comma-separated case IDs regenerated in this attempt (with --seal)")
    parser.add_argument("--gaps", default="[]", help="JSON array of unresolved obligations (with --seal)")
    args = parser.parse_args()
    if args.check and args.seal:
        parser.error("--check cannot be combined with --seal")
    if not args.check and not args.seal and args.out is None:
        parser.error("--out is required unless --check or --seal")
    ac_ids = [part.strip() for part in args.ac_ids.split(",") if part.strip()] if args.ac_ids else None
    try:
        review = json.loads(args.review.read_text(encoding="utf-8")) if args.review else None
        if args.seal:
            payload = _run_atomic_seal(args, ac_ids, review)
            print(json.dumps(payload, ensure_ascii=False))
            return 0
        cases = convert(args.tsv.read_text(encoding="utf-8"), ac_ids, review, default_group=args.group)
    except (OSError, ValueError, csv.Error, KeyError, TypeError, json.JSONDecodeError) as exc:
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
