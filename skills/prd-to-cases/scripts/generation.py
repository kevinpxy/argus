#!/usr/bin/env python3
"""Validate generation shards and report ready tasks; the host owns dispatch."""
import argparse
import hashlib
import json
import os
import re
from pathlib import Path, PurePosixPath
import tempfile
import unicodedata
import time
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "argus/scripts"))
from case_contract import validate_steps
from slots import CASE_SHARD_CEILING, CASE_SHARD_FLOOR, effective_slots, pack, shard_cap

CONTRACT = Path(__file__).resolve().parents[1] / "references" / "shared-contract.md"
AC_CITE = re.compile(r"(?<![A-Za-z0-9])AC[-_][A-Za-z0-9.]+(?:-[A-Za-z0-9.]+)*")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique(values, label):
    require(isinstance(values, list) and all(isinstance(v, str) and v for v in values), label)
    require(len(values) == len(set(values)), "duplicate " + label)
    return set(values)


def path_names(values):
    canonical = [unicodedata.normalize("NFC", v).casefold() for v in values]
    require(len(set(canonical)) == len(canonical), "aliased filesystem paths")
    require(not any(b.startswith(a + "/") for a in canonical for b in canonical if a != b),
            "file and directory overlap")


def safe_path(root, name):
    require(isinstance(name, str) and name, "empty path")
    path = PurePosixPath(name)
    require(not path.is_absolute() and ".." not in path.parts and str(path) == name
            and name != "." and "\\" not in name, "unsafe path: " + name)
    target = root.resolve()
    for part in path.parts:
        target = target / part
        require(not target.is_symlink(), "symlink path: " + name)
    require(target.resolve().is_relative_to(root.resolve()), "path escapes root")
    return target


def file_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def publish_bytes(target, content):
    """Atomic create; an identical retry is safe, a conflicting write is not."""
    require(not target.is_symlink(), "symlink publication target")
    with tempfile.NamedTemporaryFile(dir=target.parent) as output:
        output.write(content)
        output.flush()
        os.fsync(output.fileno())
        try:
            os.link(output.name, target)
        except FileExistsError:
            require(not target.is_symlink() and target.read_bytes() == content,
                    "publication conflicts with existing artifact: " + str(target))


def frozen_contract(plan, root):
    names = [name for name in (plan.get("inputArtifacts") or {}) if name.endswith("shared-contract.md")]
    if not names:
        return
    require(len(names) == 1, "multiple shared-contract.md inputs")
    expected = file_hash(CONTRACT)
    require(plan["inputArtifacts"][names[0]] == expected
            and file_hash(safe_path(root, names[0])) == expected,
            "shared-contract.md drifted from the skill")


def contract_traps(case, task):
    allowed = task.get("acIds")
    if isinstance(allowed, list):
        cited = set(AC_CITE.findall(json.dumps(case, ensure_ascii=False)))
        extra = cited - set(allowed)
        if extra:
            raise ValueError(case["caseId"] + ": AC outside this slice: " + ",".join(sorted(extra)))
    title = str(case.get("title") or "").strip()
    fixtures = case.get("fixtures") or []
    if title and isinstance(fixtures, list) and [str(x).strip() for x in fixtures] == [title]:
        raise ValueError(case["caseId"] + ": fixtures duplicates title")
    for step in case.get("steps") or []:
        action = str(step.get("action") or "").strip()
        if (action == "准备：流程实例与审批账号已就绪"
                or action.startswith("执行场景：")
                or action.startswith("准备测试数据：")):
            raise ValueError(case["caseId"] + ": placeholder step action: " + action)
        for ref in step.get("evidenceRefs") or []:
            _check_evidence_span(case["caseId"], ref)
    for assertion in case.get("assertions") or []:
        for ref in assertion.get("evidenceRefs") or []:
            _check_evidence_span(case["caseId"], ref)


def _check_evidence_span(case_id, ref):
    matched = re.search(r":(\d+)-(\d+)$", str(ref).strip())
    if matched:
        start, end = int(matched.group(1)), int(matched.group(2))
        if end >= start and (end - start + 1) > 80:
            raise ValueError(f"{case_id}: coarse evidence span > 80 lines: {ref}")


def review_row(case):
    return case["review"] if "review" in case else {
        "caseId": case["caseId"], "group": case.get("group", ""),
        "title": case.get("title", ""), "fixtures": case["fixtures"],
        "steps": [step["action"] for step in case["steps"]],
        "expected": [assertion["expected"] for assertion in case["assertions"]],
        "stepSources": [[step["id"]] for step in case["steps"]],
        "expectedSources": [[index] for index in range(len(case["assertions"]))],
    }


def review_check(case, require_group=False):
    from render_review_table import normalize, presentation_issues, REVIEW_LINE_BUDGET, numbered, wrapped_lines

    row = review_row(case)
    require(isinstance(row, dict) and row.get("caseId") == case["caseId"], "invalid review caseId")
    require(isinstance(row.get("title"), str) and row["title"].strip(), "missing review title: " + case["caseId"])
    for field in ("fixtures", "steps", "expected"):
        require(isinstance(row.get(field), list) and
                all(isinstance(value, str) and value.strip() for value in row[field]),
                "invalid review " + field)
    require("stepSources" in row and "expectedSources" in row, "missing review source mappings")
    for mapping, field in (("stepSources", "steps"), ("expectedSources", "expected")):
        require(isinstance(row[mapping], list) and len(row[mapping]) == len(row[field]) and
                all(isinstance(group, list) and group for group in row[mapping]),
                "invalid review source mappings: " + mapping)
    for field in ("stepExemptions", "assertionExemptions"):
        exemptions = row.get(field, {})
        require(isinstance(exemptions, dict) and all(isinstance(reason, str) and reason.strip()
                for reason in exemptions.values()), "review exemption requires a reason")
    source, errors = {"cases": [case]}, []
    normalize({"cases": [row]}, source, errors)
    # Generation budgets are hard limits; presentation exceptions cannot defer this work.
    errors += presentation_issues({"cases": [{**row, "densityExceptions": {}}]}, source,
                                   require_group=require_group)
    require(not errors, "review text blocked: " + "; ".join(errors))
    return {"status": "PASSED", "reviewHash": digest(row), "sourceMappings": "PASSED",
            "forbiddenText": "PASSED", "density": "PASSED",
            "lines": {field: {"actual": wrapped_lines(numbered(row[field]) if isinstance(row[field], list)
                                                       else row[field], width), "limit": limit}
                      for field, (width, limit) in REVIEW_LINE_BUDGET.items()}}


def frozen_inputs(plan, root):
    for name, expected in plan["inputArtifacts"].items():
        require(file_hash(safe_path(root, name)) == expected, "changed frozen input: " + name)
    run = root.resolve().parent.parent
    for name, expected in plan["inputArtifacts"].items():
        if name.startswith("frozen/") and Path(name).name in {
                "acs.json", "scenarios.json", "decision-table.json", "impact-analysis.json"}:
            current = run / "cases" / Path(name).name
            require(current.is_file() and file_hash(current) == expected,
                    "changed live baseline; freeze a new plan: " + current.name)
    frozen_contract(plan, root)
    return run


def validate_case(case, task, review_status):
    require(case["schemaVersion"] == 1 and case["reviewStatus"] == review_status,
            "case review status must be " + review_status)

    require(case["suite"] in ("ui", "api", "performance", "security")
            and case["priority"] in ("P0", "P1", "P2", "P3")
            and isinstance(case["fixtures"], list), "invalid case fields")
    assigned = unique(case["scenarioIds"], "case scenarios")
    require(assigned and assigned <= set(task["scenarioIds"]), "case outside task scope")
    validate_steps(case["steps"], case["assertions"])
    contract_traps(case, task)
    evidence_refs = set()
    for item in (case.get("steps", []) + case.get("assertions", [])):
        value = item.get("evidenceRefs") if isinstance(item, dict) else None
        if isinstance(value, str): evidence_refs.add(value)
        elif isinstance(value, list): evidence_refs.update(value)
    required_evidence = task.get("requiredEvidenceRefs") or []
    require(set(required_evidence) <= evidence_refs,
            "case missing required evidence: " + case["caseId"])
    return assigned


def validate_automation_ref(case, task, attempt, files, phase):
    if phase == "cases":
        return
    ref = case.get("automationRef")
    require(isinstance(ref, str) and ref.strip(), "missing automationRef: " + case["caseId"])
    entry, separator, title = ref.partition(":")
    require(separator and title.strip(), "automationRef requires an entry title")
    require(entry in {f"{task['taskId']}/{attempt}/{n}" for n in files},
            "automationRef outside owned files")


def validate_plan(plan):
    require(plan["schemaVersion"] == 1 and plan["runId"], "invalid generation identity")
    require(plan.get("phase", "legacy") in ("legacy", "cases"), "unknown generation phase")
    for key in ("inputHash", "baselineHash"):
        value = plan[key]
        require(isinstance(value, str) and len(value) == 64 and
                all(c in "0123456789abcdef" for c in value), "invalid " + key)
    scenarios = unique(plan["scenarioIds"], "scenarioIds")
    require(scenarios and plan["tasks"], "empty generation plan")
    ids = unique([t["taskId"] for t in plan["tasks"]], "taskIds")
    path_names(ids)
    tasks, owned_scenarios, owned_cases = {}, set(), set()
    for task in plan["tasks"]:
        tid = task["taskId"]
        require(tid.isascii() and all(c.isalnum() or c in "_-" for c in tid), "invalid taskId")
        assigned = unique(task["scenarioIds"], "assigned scenarios")
        cases = unique(task["caseIds"], "assigned cases")
        if "acIds" in task:
            unique(task["acIds"], "task acIds")
        deps = unique(task["dependsOn"], "dependencies")
        files = unique(task["outputFiles"], "outputFiles")
        path_names([*files, "result.json"])
        require(assigned and cases and files, "empty task")
        require(not assigned & owned_scenarios and not cases & owned_cases, "duplicate ownership")
        require(deps <= ids and tid not in deps, "invalid dependency")
        for name in files:
            safe_path(Path("/generation-check"), name)
            require(name != "result.json", "reserved result.json")
        owned_scenarios |= assigned
        owned_cases |= cases
        tasks[tid] = task
    require(owned_scenarios == scenarios, "scenario assignment mismatch")
    remaining, ordered = dict(tasks), []
    while remaining:
        ready = sorted(tid for tid, t in remaining.items() if set(t["dependsOn"]) <= set(ordered))
        require(ready, "cyclic generation dependencies")
        for tid in ready:
            ordered.append(tid)
            del remaining[tid]
    require(isinstance(plan["inputArtifacts"], dict) and plan["inputArtifacts"], "missing frozen inputs")
    path_names(plan["inputArtifacts"])
    for name in plan["inputArtifacts"]:
        safe_path(Path("/generation-check"), name)
        require(PurePosixPath(name).parts[0].casefold() not in {tid.casefold() for tid in ids},
                "input overlaps worker directory")
    return tasks, ordered


def evaluate(plan, state, root):
    tasks, ordered = validate_plan(plan)
    plan_hash = digest(plan)
    require(state["schemaVersion"] == 1 and state["planHash"] == plan_hash, "stale generation state")
    attempts = state["attempts"]
    require(set(attempts) == set(tasks) and all(type(n) is int and n > 0 for n in attempts.values()),
            "invalid attempt assignments")
    running = unique(state["running"], "running tasks")
    failed = unique(state["failed"], "failed tasks")
    retry_cases = state.get("retryCaseIds", {})
    require(isinstance(retry_cases, dict) and set(retry_cases) <= tasks.keys(),
            "invalid retryCaseIds")
    for tid, case_ids in retry_cases.items():
        require(tid in failed or attempts[tid] > 1, "retry cases require failed task")
        require(isinstance(case_ids, list) and case_ids and
                set(case_ids) <= set(tasks[tid]["caseIds"]), "invalid retry case IDs")
    require(running <= tasks.keys() and failed <= tasks.keys() and not running & failed,
            "invalid active tasks")
    run = frozen_inputs(plan, root)
    completed, cases, artifacts = {}, [], {}
    for tid in ordered:
        task = tasks[tid]
        directory = safe_path(root, f"{tid}/{attempts[tid]}")
        receipt_path = directory / "result.json"
        if tid in failed | running or not receipt_path.exists():
            continue
        safe_path(root, f"{tid}/{attempts[tid]}/result.json")
        receipt = json.loads(receipt_path.read_text())
        require(receipt["schemaVersion"] == 1 and receipt["runId"] == plan["runId"]
                and receipt["planHash"] == plan_hash and receipt["taskId"] == tid
                and type(receipt["attempt"]) is int and receipt["attempt"] == attempts[tid]
                and receipt["state"] == "completed", "stale or incomplete receipt: " + tid)
        require(set(task["dependsOn"]) <= completed.keys(), "dependency not completed: " + tid)
        require(receipt["dependencyHashes"] == {d: completed[d] for d in task["dependsOn"]},
                "stale dependency artifacts: " + tid)
        require(receipt["resultHash"] == digest({k: v for k, v in receipt.items() if k != "resultHash"}),
                "receipt hash mismatch: " + tid)
        gaps = receipt.get("unresolvedObligations")
        require(isinstance(gaps, list), "missing unresolvedObligations receipt: " + tid)
        require(not gaps, "unresolved obligations in " + tid + ": " + json.dumps(gaps, ensure_ascii=False))
        require(set(receipt["files"]) == set(task["outputFiles"]), "output ownership mismatch: " + tid)
        actual_files = set()
        for path in directory.rglob("*"):
            require(not path.is_symlink(), "symlink in worker output")
            if path.is_file():
                actual_files.add(path.relative_to(directory).as_posix())
        require(actual_files == set(task["outputFiles"]) | {"result.json"}, "unexpected worker files: " + tid)
        for name, expected in receipt["files"].items():
            path = safe_path(directory, name)
            require(file_hash(path) == expected, "artifact hash mismatch: " + tid + "/" + name)
            artifacts[f"{tid}/{attempts[tid]}/{name}"] = expected
        shard_cases = receipt["cases"]
        if plan.get("phase") == "cases":
            require("cases.json" in receipt["files"], "case phase requires cases.json")
            require(json.loads(safe_path(directory, "cases.json").read_text()) == shard_cases,
                    "cases.json differs from receipt cases: " + tid)
        require(unique([c["caseId"] for c in shard_cases], "caseIds") == set(task["caseIds"]),
                "case assignment mismatch: " + tid)
        covered = set()
        checks = {}
        for case in shard_cases:
            covered |= validate_case(case, task, "draft")
            if plan.get("phase") == "cases":
                checks[case["caseId"]] = review_check(case)
            validate_automation_ref(case, task, attempts[tid], receipt["files"], plan.get("phase", "legacy"))
        if plan.get("phase") == "cases":
            require(receipt.get("reviewChecks") == checks, "missing or stale review checks: " + tid)
        require(covered == set(task["scenarioIds"]), "unrepresented assigned scenarios: " + tid)
        completed[tid] = receipt["resultHash"]
        cases.extend(shard_cases)
    ready = [tid for tid in ordered if tid not in completed and tid not in running | failed
             and set(tasks[tid]["dependsOn"]) <= completed.keys()]
    pending = sorted(set(tasks) - completed.keys())
    ordered_ids = [cid for task in plan["tasks"] for cid in task.get("caseIds") or []]
    order_index = {cid: idx for idx, cid in enumerate(ordered_ids)}
    ordered_cases = sorted(cases, key=lambda c: (order_index.get(c["caseId"], len(order_index)), c["caseId"]))
    return {"schemaVersion": 1, "planHash": plan_hash,
            "status": "PASSED" if not pending else "BLOCKED" if failed else "PENDING",
            "completed": completed, "ready": ready, "pending": pending, "failed": sorted(failed),
            "artifacts": artifacts, "cases": ordered_cases}


def seal(plan, state, root, task_id, gaps):
    """Write a validated receipt once; identical retries validate the original."""
    tasks, _ = validate_plan(plan)
    run = frozen_inputs(plan, root)
    require(plan.get("phase") == "cases", "seal supports the cases phase")
    require(task_id in tasks, "unknown task")
    task = tasks[task_id]
    require("cases.json" in task["outputFiles"], "cases phase requires cases.json output")
    plan_hash = digest(plan)
    require(state["schemaVersion"] == 1 and state["planHash"] == plan_hash, "stale generation state")
    attempt = state["attempts"][task_id]
    require(type(attempt) is int and attempt > 0, "invalid attempt")
    require(isinstance(gaps, list), "unresolvedObligations must be a list")
    directory = safe_path(root, f"{task_id}/{attempt}")
    inspection_state = {**state, "running": [tid for tid in state["running"] if tid != task_id],
                        "failed": [tid for tid in state["failed"] if tid != task_id]}
    accepted = evaluate(plan, inspection_state, root)
    if (directory / "result.json").is_file():
        require(task_id in accepted["completed"], "existing receipt was not validated")
        return {"taskId": task_id, "attempt": attempt, "resultHash": accepted["completed"][task_id]}
    require(set(task["dependsOn"]) <= accepted["completed"].keys(), "dependency not completed: " + task_id)
    retry_ids = set((state.get("retryCaseIds") or {}).get(task_id, task["caseIds"]))
    prior_cases = []
    if attempt > 1 and retry_ids != set(task["caseIds"]):
        prior_path = safe_path(root, f"{task_id}/{attempt - 1}/result.json")
        require(prior_path.is_file(), "partial retry requires previous receipt: " + task_id)
        prior = json.loads(prior_path.read_text(encoding="utf-8"))
        require(prior.get("state") == "completed" and prior.get("taskId") == task_id
                and prior.get("runId") == plan["runId"] and prior.get("planHash") == plan_hash
                and prior.get("attempt") == attempt - 1
                and prior.get("resultHash") == digest({k: v for k, v in prior.items() if k != "resultHash"}),
                "invalid previous receipt: " + task_id)
        require(set(prior.get("files", {})) == set(task["outputFiles"]), "invalid previous output ownership")
        for name, expected in prior["files"].items():
            require(file_hash(safe_path(prior_path.parent, name)) == expected, "changed previous output: " + name)
        require(json.loads(safe_path(prior_path.parent, "cases.json").read_text()) == prior["cases"],
                "previous cases.json differs from receipt")
        require(not prior.get("unresolvedObligations"), "previous receipt has unresolved obligations")
        prior_cases = [case for case in prior["cases"] if case["caseId"] not in retry_ids]
    for item in gaps:
        require(isinstance(item, dict) and isinstance(item.get("obligationId"), str) and item["obligationId"]
                and isinstance(item.get("reason"), str) and item["reason"].strip(),
                "invalid unresolved obligation")
    files = {}
    for name in task["outputFiles"]:
        path = safe_path(directory, name)
        require(path.is_file(), "missing worker output: " + name)
        files[name] = file_hash(path)
    worker_cases = json.loads(safe_path(directory, "cases.json").read_text(encoding="utf-8"))
    require(unique([case["caseId"] for case in worker_cases], "caseIds") == retry_ids,
            "retry worker must emit only requested case IDs")
    shard_cases = prior_cases + worker_cases
    require(unique([case["caseId"] for case in shard_cases], "caseIds") == set(task["caseIds"]),
            "case assignment mismatch")
    covered, checks = set(), {}
    for case in shard_cases:
        covered |= validate_case(case, task, "draft")
        validate_automation_ref(case, task, attempt, files, "cases")
        checks[case["caseId"]] = review_check(case)
    require(covered == set(task["scenarioIds"]), "unrepresented assigned scenarios")
    actual_files = set()
    for path in directory.rglob("*"):
        require(not path.is_symlink(), "symlink in worker output")
        if path.is_file():
            actual_files.add(path.relative_to(directory).as_posix())
    require(actual_files == set(task["outputFiles"]), "unexpected worker files: " + task_id)
    if prior_cases:
        from scheduler import save
        save(directory / "cases.json", shard_cases)
        files["cases.json"] = file_hash(directory / "cases.json")
    dependency_hashes = {dep: accepted["completed"][dep] for dep in task["dependsOn"]}
    receipt = {"schemaVersion": 1, "runId": plan["runId"], "planHash": plan_hash, "taskId": task_id,
               "attempt": attempt, "state": "completed", "dependencyHashes": dependency_hashes,
               "files": files, "cases": shard_cases, "unresolvedObligations": gaps,
               "reviewChecks": checks}
    receipt["resultHash"] = digest(receipt)
    publish_bytes(directory / "result.json", (json.dumps(receipt, ensure_ascii=False, indent=2) + "\n").encode())
    return {"taskId": task_id, "attempt": attempt, "resultHash": receipt["resultHash"]}


def seal_ready(plan, state, root, gaps_by_task, skip_running=False):
    """Seal finished tasks; validate existing receipts before accepting a retry."""
    tasks, ordered = validate_plan(plan)
    require(isinstance(gaps_by_task, dict), "gaps file must be an object")
    require(set(gaps_by_task) <= set(tasks), "unknown task in gaps file")
    evaluate(plan, {**state, "running": []}, root)
    sealed = []
    for task_id in ordered:
        task = tasks[task_id]
        if task_id in state["failed"] or (skip_running and task_id in state["running"]):
            continue
        attempt = state["attempts"][task_id]
        directory = safe_path(root, f"{task_id}/{attempt}")
        if (directory / "result.json").is_file():
            continue
        if any(not safe_path(directory, name).is_file() for name in task["outputFiles"]):
            continue
        if any(not (safe_path(root, f"{dep}/{state['attempts'][dep]}") / "result.json").is_file()
               for dep in task["dependsOn"]):
            continue
        sealed.append(seal(plan, state, root, task_id, gaps_by_task.get(task_id, [])))
    return sealed


def packet_main(argv):
    parser = argparse.ArgumentParser(prog="generation.py packet",
                                     description="Write one exploration task packet from checker constants")
    parser.add_argument("--task", required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--prd", required=True, help="PRD path relative to the run")
    parser.add_argument("--source-id", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    from merge_impact_candidates import build_packet
    plan = json.loads(args.plan.read_text(encoding="utf-8"))
    packet = build_packet(plan, args.task, baseline=args.baseline, run=args.run, prd_rel=args.prd,
                           source_id=args.source_id, packet_path=args.out)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(packet, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"path": str(args.out), "checkCommand": packet["checkCommand"]}, ensure_ascii=False))
    return 0


def draft_fingerprint(run):
    paths = []
    paths += [run / "cases" / name for name in
              ("acs.json", "scenarios.json", "impact-analysis.json", "decision-table.json")]
    paths += sorted((run / "cases/sources").rglob("*"))
    paths += sorted(Path(__file__).parent.glob("*.py"))
    return digest({str(path): file_hash(path) if path.is_file() else None for path in paths})


def check_draft(run, root, receipt_only=False):
    from verify_all import draft_gaps
    from scheduler import locked, save

    fingerprint = draft_fingerprint(run)
    receipt = root / "draft-check.json"
    with locked(root / ".draft-check.lock"):
        saved = json.loads(receipt.read_text()) if receipt.exists() else {}
        if saved.get("inputHash") == fingerprint and saved.get("status") == "PASSED":
            return
        require(not receipt_only, "draft receipt missing or stale; evaluate the plan before dispatch")
        gaps = draft_gaps(run, None)
        require(not gaps, "draft baseline blocked: " + "; ".join(gaps))
        save(receipt, {"schemaVersion": 1, "inputHash": fingerprint, "status": "PASSED"})


def init_plan(run, out_dir=None, spec=None, max_cases=None, run_id=None, init_queue=False,
              concurrency=None, check_draft_gate=True, host_slots=None):
    """Deterministically build and freeze cases/generation/plan.json, state.json, and optional queue plan.

    Shard size follows the host's real sub-Agent slots: all cases fit one wave when the
    per-task ceiling allows, so a 3-slot host gets fewer, larger shards than a 10-slot one.
    """
    slots = effective_slots(concurrency, host_slots)
    run = Path(run).resolve()
    out_dir = (Path(out_dir).resolve() if out_dir else (run / "cases/generation").resolve())
    require(out_dir.is_relative_to(run), "generation directory must stay inside runDir")
    manifest_path = run / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
    resolved_run_id = run_id or manifest.get("runId")
    require(isinstance(resolved_run_id, str) and resolved_run_id.strip(), "missing runId in manifest.json or --run-id")
    scenarios_path = run / "cases/scenarios.json"
    require(scenarios_path.is_file(), "missing cases/scenarios.json")
    scenarios = json.loads(scenarios_path.read_text(encoding="utf-8"))
    require(isinstance(scenarios, list) and scenarios, "cases/scenarios.json must be a non-empty array")
    scenario_by_id = {row["scenarioId"]: row for row in scenarios if isinstance(row, dict) and row.get("scenarioId")}
    all_scenario_ids = [row["scenarioId"] for row in scenarios if isinstance(row, dict) and row.get("scenarioId")]
    require(len(all_scenario_ids) == len(scenario_by_id) and all_scenario_ids, "invalid scenarioIds in cases/scenarios.json")

    if check_draft_gate:
        out_dir.mkdir(parents=True, exist_ok=True)
        check_draft(run, out_dir, receipt_only=False)

    tasks = []
    if spec is not None:
        raw_tasks = spec.get("tasks") if isinstance(spec, dict) else spec
        require(isinstance(raw_tasks, list) and raw_tasks, "spec must contain a non-empty tasks list")
        total = sum(len(row.get("caseIds") or row.get("scenarioIds") or [None]) for row in raw_tasks if isinstance(row, dict))
        max_cases = max_cases or shard_cap(total, slots, CASE_SHARD_FLOOR, CASE_SHARD_CEILING)
        for idx, row in enumerate(raw_tasks, 1):
            require(isinstance(row, dict), f"invalid spec task at index {idx}")
            tid = str(row.get("taskId") or f"gen-{idx:02d}").strip()
            sids = list(row.get("scenarioIds") or [])
            cids = list(row.get("caseIds") or [f"CASE-{idx:02d}-{j:02d}" for j in range(1, len(sids) + 1)])
            require(1 <= len(cids) <= max_cases,
                    f"task {tid} has {len(cids)} caseIds; must be between 1 and {max_cases} "
                    f"(host slots {slots}: fewer, larger shards keep all tasks in one wave)")
            unknown_s = [sid for sid in sids if sid not in scenario_by_id]
            require(not unknown_s, f"task {tid} references unknown scenarios: {unknown_s}")
            ac_ids = list(row.get("acIds") or [])
            for sid in sids:
                for aid in scenario_by_id[sid].get("acIds") or []:
                    if aid not in ac_ids:
                        ac_ids.append(aid)
            outputs = list(row.get("outputFiles") or ["cases.json", "notes.md"])
            require(all("/" not in name and "\\" not in name for name in outputs),
                    f"task {tid} outputFiles must be relative filenames inside the attempt dir (e.g. cases.json), not paths: {outputs}")
            require("cases.json" in outputs, f"task {tid} outputFiles must include cases.json")
            task = {
                "taskId": tid,
                "scenarioIds": sids,
                "acIds": ac_ids,
                "caseIds": cids,
                "dependsOn": list(row.get("dependsOn") or []),
                "outputFiles": outputs,
            }
            if isinstance(row.get("group"), str) and row["group"].strip():
                task["group"] = row["group"].strip()
            tasks.append(task)
    else:
        max_cases = max_cases or shard_cap(len(all_scenario_ids), slots, CASE_SHARD_FLOOR, CASE_SHARD_CEILING)
        def group_of(sid):
            value = scenario_by_id[sid].get("group")
            return value.strip() if isinstance(value, str) else ""

        runs = []
        for offset, sid in enumerate(all_scenario_ids, 1):
            if runs and group_of(runs[-1][-1][1]) == group_of(sid):
                runs[-1].append((offset, sid))
            else:
                runs.append([(offset, sid)])
        units = []
        for run_pairs in runs:
            pieces = -(-len(run_pairs) // max_cases)
            units.extend(run_pairs[i * len(run_pairs) // pieces:(i + 1) * len(run_pairs) // pieces]
                         for i in range(pieces))
        buckets = []
        for indexes in pack([len(unit) for unit in units], slots, max_cases):
            pairs = [pair for i in indexes for pair in units[i]]
            groups = {group_of(sid) for _, sid in pairs}
            buckets.append((groups.pop() if len(groups) == 1 else "", pairs))
        for chunk_idx, (grp, pairs) in enumerate(buckets, 1):
            sids = [sid for _, sid in pairs]
            cids = [f"CASE-{offset:02d}" for offset, _ in pairs]
            ac_ids = []
            for sid in sids:
                for aid in scenario_by_id[sid].get("acIds") or []:
                    if aid not in ac_ids:
                        ac_ids.append(aid)
            task = {
                "taskId": f"gen-{chunk_idx:02d}",
                "scenarioIds": sids,
                "acIds": ac_ids,
                "caseIds": cids,
                "dependsOn": [],
                "outputFiles": ["cases.json", "notes.md"],
            }
            if grp:
                task["group"] = grp
            tasks.append(task)

    baseline_files = {}
    for name in ("acs.json", "scenarios.json", "impact-analysis.json", "decision-table.json"):
        path = run / "cases" / name
        if path.is_file():
            baseline_files[name] = file_hash(path)
    input_hash = digest(baseline_files)
    versions = manifest.get("versions") if isinstance(manifest, dict) else {}
    baseline_hash = digest({
        "repoBaseline": (versions or {}).get("repoBaseline"),
        "runConfigHash": (versions or {}).get("runConfigHash"),
        "inputHash": input_hash,
    })

    plan = {
        "schemaVersion": 1,
        "phase": "cases",
        "runId": resolved_run_id,
        "inputHash": input_hash,
        "baselineHash": baseline_hash,
        "scenarioIds": all_scenario_ids,
        "inputArtifacts": {},
        "tasks": tasks,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    plan_path = out_dir / "plan.json"
    if not plan_path.exists():
        plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    import slice_inputs
    report = slice_inputs.build(run, plan_path)

    queue_plan_path = None
    if init_queue:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "argus/scripts"))
        import scheduler
        prepared_plan = json.loads(plan_path.read_text(encoding="utf-8"))
        qplan = scheduler.design_plan(prepared_plan, resolved_run_id, concurrency=concurrency, host_slots=host_slots)
        qplan["timingRun"] = str(run)
        qplan["timingStage"] = "generation"
        queue_dir = out_dir / "queue"
        queue_dir.mkdir(parents=True, exist_ok=True)
        queue_plan_path = queue_dir / "plan.json"
        with scheduler.locked(queue_plan_path.with_suffix(".lock")):
            require(not queue_plan_path.exists() or scheduler.read(queue_plan_path, {}) == qplan,
                    "changed queue plan; use a new generation directory")
            scheduler.save(queue_plan_path, qplan)

    _sync_manifest_generation(
        run,
        plan_path=plan_path,
        state_path=Path(report["state"]),
        plan_hash=report["planHash"],
        tasks=tasks,
        queue_dir=(out_dir / "queue") if queue_plan_path else None,
    )

    return {
        "status": "READY",
        "plan": str(plan_path),
        "state": report["state"],
        "planHash": report["planHash"],
        "tasks": [t["taskId"] for t in tasks],
        **({"queuePlan": str(queue_plan_path), "queueState": str(queue_plan_path.parent / "state.json")}
           if queue_plan_path else {}),
    }


def _sync_manifest_generation(run, *, plan_path, state_path, plan_hash, tasks=None,
                              queue_dir=None, superseded_plan_path=None, merge_path=None):
    """Keep manifest.generation aligned with the latest frozen/merged plan so downstream gates never read stale planRef."""
    manifest_path = run / "manifest.json"
    if not manifest_path.is_file():
        return
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "argus/scripts"))
    from scheduler import locked, save
    with locked(manifest_path.with_suffix(".lock")):
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(manifest, dict):
            return
        gen = dict(manifest.get("generation") or {})
        gen["planRef"] = plan_path.resolve().relative_to(run.resolve()).as_posix()
        gen["planHash"] = plan_hash
        gen["stateRef"] = state_path.resolve().relative_to(run.resolve()).as_posix()
        gen["resultRef"] = plan_path.resolve().parent.relative_to(run.resolve()).as_posix()
        if tasks is not None:
            gen["tasks"] = len(tasks)
        if queue_dir is not None:
            gen["queueRef"] = queue_dir.resolve().relative_to(run.resolve()).as_posix()
        if superseded_plan_path is not None:
            gen["supersededPlanRef"] = superseded_plan_path.resolve().relative_to(run.resolve()).as_posix()
        if merge_path is not None and merge_path.is_file():
            gen["mergedRef"] = merge_path.resolve().relative_to(run.resolve()).as_posix()
            gen["mergedHash"] = file_hash(merge_path)
            gen["status"] = "PASSED"
        manifest["generation"] = gen
        save(manifest_path, manifest)


def _next_generation_dir(run):
    base = run / "cases"
    version = 2
    while (base / f"generation-v{version}").exists():
        version += 1
    return base / f"generation-v{version}"


def refreeze_plan(run, old_plan_path, out_dir=None, spec=None, max_cases=None,
                  init_queue=False, concurrency=None, check_draft_gate=True, host_slots=None):
    """Freeze a new generation plan version and carry over validated receipts for unchanged shards."""
    import shutil

    run = Path(run).resolve()
    old_plan_path = Path(old_plan_path).resolve()
    old_root = old_plan_path.parent
    old_plan = json.loads(old_plan_path.read_text(encoding="utf-8"))
    old_state = json.loads((old_root / "state.json").read_text(encoding="utf-8"))
    old_tasks = {t["taskId"]: t for t in old_plan.get("tasks") or []}

    if spec is None:
        scenarios = json.loads((run / "cases/scenarios.json").read_text(encoding="utf-8"))
        live_sids = {row["scenarioId"] for row in scenarios if isinstance(row, dict) and row.get("scenarioId")}
        spec_tasks = []
        for task in old_plan.get("tasks") or []:
            kept = [sid for sid in task.get("scenarioIds") or [] if sid in live_sids]
            if kept:
                spec_tasks.append({
                    "taskId": task["taskId"],
                    "scenarioIds": kept,
                    "caseIds": task["caseIds"],
                    "dependsOn": task.get("dependsOn") or [],
                    "outputFiles": task["outputFiles"],
                    **({"group": task["group"]} if task.get("group") else {}),
                })
        spec = {"tasks": spec_tasks}
        # Carried shards keep their frozen size even when resumed on a host with more slots.
        max_cases = max_cases or CASE_SHARD_CEILING

    new_dir = Path(out_dir).resolve() if out_dir else _next_generation_dir(run)
    require(new_dir != old_root, "refreeze must write to a new generation directory, not overwrite the old one")
    result = init_plan(
        run,
        out_dir=new_dir,
        spec=spec,
        max_cases=max_cases,
        run_id=old_plan.get("runId"),
        init_queue=init_queue,
        concurrency=concurrency,
        check_draft_gate=check_draft_gate,
        host_slots=host_slots,
    )
    new_plan = json.loads(Path(result["plan"]).read_text(encoding="utf-8"))
    new_state = json.loads(Path(result["state"]).read_text(encoding="utf-8"))
    _, ordered = validate_plan(new_plan)
    new_tasks = {t["taskId"]: t for t in new_plan["tasks"]}
    old_inputs = old_plan.get("inputArtifacts") or {}
    new_inputs = new_plan.get("inputArtifacts") or {}

    carried, needs_dispatch = [], []
    carried_queue_rows = {}
    for tid in ordered:
        new_task = new_tasks[tid]
        old_task = old_tasks.get(tid)
        input_key = f"inputs/{tid}.md"
        old_input_path = old_root / input_key
        same_input = old_inputs.get(input_key) == new_inputs.get(input_key)
        if not same_input and old_input_path.is_file():
            normalized_old = old_input_path.read_text(encoding="utf-8").replace(
                str(old_root.resolve()), str(new_dir.resolve())
            )
            same_input = hashlib.sha256(normalized_old.encode("utf-8")).hexdigest() == new_inputs.get(input_key)
        can_reuse = (
            old_task is not None
            and same_input
            and old_task.get("scenarioIds") == new_task.get("scenarioIds")
            and old_task.get("caseIds") == new_task.get("caseIds")
            and old_task.get("acIds") == new_task.get("acIds")
            and old_task.get("outputFiles") == new_task.get("outputFiles")
            and old_task.get("dependsOn") == new_task.get("dependsOn")
            and all(dep in carried for dep in new_task.get("dependsOn") or [])
            and tid not in (old_state.get("running") or [])
            and tid not in (old_state.get("failed") or [])
        )
        if not can_reuse:
            needs_dispatch.append(tid)
            continue
        old_attempt = (old_state.get("attempts") or {}).get(tid)
        old_dir = safe_path(old_root, f"{tid}/{old_attempt}") if old_attempt else None
        old_receipt_path = (old_dir / "result.json") if old_dir else None
        if not old_receipt_path or not old_receipt_path.is_file():
            needs_dispatch.append(tid)
            continue
        try:
            old_receipt = json.loads(old_receipt_path.read_text(encoding="utf-8"))
            require(old_receipt.get("state") == "completed"
                    and old_receipt.get("planHash") == digest(old_plan)
                    and not old_receipt.get("unresolvedObligations"), "old receipt not reusable")
            require(old_receipt.get("resultHash") == digest({k: v for k, v in old_receipt.items() if k != "resultHash"}),
                    "old receipt tampered")
            for fname, fhash in (old_receipt.get("files") or {}).items():
                require(file_hash(safe_path(old_dir, fname)) == fhash, "old artifact hash mismatch")
            copy_started = time.time()
            target_dir = safe_path(new_dir, f"{tid}/1")
            target_dir.mkdir(parents=True, exist_ok=True)
            for fname in new_task["outputFiles"]:
                src = safe_path(old_dir, fname)
                dst = safe_path(target_dir, fname)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)
            seal(new_plan, new_state, new_dir, tid, [])
            copy_finished = max(time.time(), copy_started + 0.001)
            carried.append(tid)
            carried_queue_rows[tid] = {
                "status": "completed",
                "attempt": 1,
                "worker": "carried-over",
                "startedAt": copy_started,
                "enqueuedAt": copy_started,
                "readyAt": copy_started,
                "finishedAt": copy_finished,
                "evidence": str(target_dir / "result.json"),
                "usage": {
                    "queueSeconds": 0,
                    "dependencyWaitSeconds": 0,
                    "workerSeconds": 0,
                    "agentIdleSeconds": 0,
                    "carriedOver": True,
                },
            }
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
            target_dir = new_dir / tid
            if target_dir.exists():
                shutil.rmtree(target_dir)
            needs_dispatch.append(tid)

    if init_queue and carried_queue_rows and result.get("queuePlan"):
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "argus/scripts"))
        import scheduler
        qplan_path = Path(result["queuePlan"])
        qstate_path = Path(result["queueState"])
        qplan = json.loads(qplan_path.read_text(encoding="utf-8"))
        with scheduler.locked(qstate_path.with_suffix(".lock")):
            qstate = scheduler.read(qstate_path, {
                "schemaVersion": 1,
                "planHash": scheduler.digest(qplan),
                "createdAt": time.time(),
                "tasks": {t["taskId"]: {"status": "pending", "attempt": 0, "enqueuedAt": time.time()}
                          for t in qplan["tasks"]},
                "history": [],
            })
            for tid, crow in carried_queue_rows.items():
                qstate["tasks"][tid] = crow
                qstate["history"].append({"taskId": tid, **crow})
            scheduler.save(qstate_path, qstate)
            if all(r.get("status") == "completed" for r in qstate["tasks"].values()) and (run / "manifest.json").is_file():
                from datetime import datetime, timezone
                sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "argus/scripts"))
                from timing import merge_segment, update as timing_update
                all_rows = list(qstate["tasks"].values())
                s_min = min(r["startedAt"] for r in all_rows)
                e_max = max(r["finishedAt"] for r in all_rows)
                timing_update(run / "manifest.json", lambda t: merge_segment(
                    t, "generation", "queue:" + str(qplan_path.resolve()),
                    {"startedAt": datetime.fromtimestamp(s_min, timezone.utc).isoformat(),
                     "endedAt": datetime.fromtimestamp(e_max, timezone.utc).isoformat(),
                     "wallMs": round((e_max - s_min) * 1000, 1)},
                    probe="scheduler.py", queueStateRef=str(qstate_path.resolve()),
                    queuePlanRef=str(qplan_path.resolve())))

    _sync_manifest_generation(
        run,
        plan_path=Path(result["plan"]),
        state_path=Path(result["state"]),
        plan_hash=result["planHash"],
        tasks=new_plan["tasks"],
        queue_dir=(new_dir / "queue") if init_queue else None,
        superseded_plan_path=old_plan_path,
    )

    result.update({
        "refrozenFrom": str(old_plan_path),
        "carriedOver": carried,
        "needsDispatch": needs_dispatch,
    })
    return result


def init_plan_main(argv):
    parser = argparse.ArgumentParser(prog="generation.py init-plan",
                                     description="Deterministically build and freeze generation plan.json and state.json")
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--spec", type=Path, help="Optional JSON task grouping spec")
    parser.add_argument("--out-dir", type=Path, help="Generation directory (default <run>/cases/generation)")
    parser.add_argument("--max-cases", type=int, help="Override per-task case cap (default sized from host slots)")
    parser.add_argument("--host-slots", type=int, help="Host hard sub-Agent limit from setup agentSlots")
    parser.add_argument("--run-id", help="Override runId (default manifest.json runId)")
    parser.add_argument("--init-queue", action="store_true", help="Also write scheduler queue/plan.json")
    parser.add_argument("--concurrency", type=int, help="Optional concurrency cap for queue plan")
    parser.add_argument("--skip-draft-check", action="store_true", help="Skip draft baseline precheck")
    args = parser.parse_args(argv)
    spec = json.loads(args.spec.read_text(encoding="utf-8")) if args.spec else None
    result = init_plan(
        args.run,
        out_dir=args.out_dir,
        spec=spec,
        max_cases=args.max_cases,
        run_id=args.run_id,
        init_queue=args.init_queue,
        concurrency=args.concurrency,
        check_draft_gate=not args.skip_draft_check,
        host_slots=args.host_slots,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def refreeze_main(argv):
    parser = argparse.ArgumentParser(prog="generation.py refreeze",
                                     description="Freeze a new generation plan version and reuse unchanged shard receipts")
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--from", dest="old_plan", type=Path, required=True, help="Previous generation plan.json")
    parser.add_argument("--spec", type=Path, help="Optional updated JSON task grouping spec")
    parser.add_argument("--out-dir", type=Path, help="New generation directory (default <run>/cases/generation-vN)")
    parser.add_argument("--max-cases", type=int, help="Override per-task case cap (default sized from host slots)")
    parser.add_argument("--host-slots", type=int, help="Host hard sub-Agent limit from setup agentSlots")
    parser.add_argument("--init-queue", action="store_true", help="Also write scheduler queue/plan.json")
    parser.add_argument("--concurrency", type=int, help="Optional concurrency cap for queue plan")
    parser.add_argument("--skip-draft-check", action="store_true", help="Skip draft baseline precheck")
    args = parser.parse_args(argv)
    spec = json.loads(args.spec.read_text(encoding="utf-8")) if args.spec else None
    result = refreeze_plan(
        args.run,
        args.old_plan,
        out_dir=args.out_dir,
        spec=spec,
        max_cases=args.max_cases,
        init_queue=args.init_queue,
        concurrency=args.concurrency,
        check_draft_gate=not args.skip_draft_check,
        host_slots=args.host_slots,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def main():
    if len(sys.argv) > 1 and sys.argv[1] in ("packet", "init-plan", "refreeze"):
        cmd = sys.argv[1]
        try:
            if cmd == "packet":
                return packet_main(sys.argv[2:])
            if cmd == "init-plan":
                return init_plan_main(sys.argv[2:])
            return refreeze_main(sys.argv[2:])
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            print(json.dumps({"status": "BLOCKED", "reason": str(exc)}, ensure_ascii=False))
            return 2
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("state", type=Path)
    parser.add_argument("--root", type=Path, required=True, help="Private generation directory")
    parser.add_argument("--merge", type=Path, help="Write draft cases only when all shards are complete")
    parser.add_argument("--seal", help="Write result.json for this cases-phase task from its output files")
    parser.add_argument("--retry-case-ids", help="Comma-separated case IDs regenerated in this attempt")
    parser.add_argument("--seal-ready", action="store_true",
                        help="Seal every finished cases-phase task that has no receipt")
    parser.add_argument("--gaps", default="[]", help="JSON array of unresolved obligations for --seal")
    parser.add_argument("--gaps-file", type=Path,
                        help="taskId to unresolvedObligations object for --seal-ready")
    parser.add_argument("--metrics", type=Path, help="Run metrics.jsonl")
    args = parser.parse_args()
    if args.seal and args.merge:
        parser.error("seal does not merge")
    if args.seal_ready and (args.seal or args.merge):
        parser.error("seal-ready does not combine with seal or merge")
    if args.gaps_file and not args.seal_ready:
        parser.error("--gaps-file requires --seal-ready")
    if args.retry_case_ids and not args.seal:
        parser.error("--retry-case-ids requires --seal")
    started = time.monotonic()
    status = "BLOCKED"
    command = "seal" if args.seal else "seal-ready" if args.seal_ready else "merge" if args.merge else "evaluate"
    error_reason = None
    try:
        plan = json.loads(args.plan.read_text())
        state = json.loads(args.state.read_text())
        if args.retry_case_ids:
            case_ids = [item.strip() for item in args.retry_case_ids.split(",") if item.strip()]
            require(case_ids, "empty retry case IDs")
            state.setdefault("retryCaseIds", {})[args.seal] = case_ids
        if plan.get("phase") == "cases":
            check_draft(args.root.resolve().parent.parent, args.root,
                        receipt_only=bool(args.seal or args.seal_ready))
        if args.seal or args.seal_ready:
            if args.seal:
                result = seal(plan, state, args.root, args.seal, json.loads(args.gaps))
            else:
                gaps_by_task = json.loads(args.gaps_file.read_text()) if args.gaps_file else {}
                result = seal_ready(plan, state, args.root, gaps_by_task)
            status = "PASSED"
            print(json.dumps(result, ensure_ascii=False))
            return 0
        if plan.get("phase") == "cases":
            seal_ready(plan, state, args.root, {}, skip_running=True)
        result = evaluate(plan, state, args.root)
        if args.merge:
            require(result["status"] == "PASSED", "cannot merge incomplete generation")
            content = json.dumps(result["cases"], ensure_ascii=False, indent=2) + "\n"
            publish_bytes(args.merge, content.encode("utf-8"))
            run_root = args.root.resolve().parent.parent
            if plan.get("phase") == "cases" and (run_root / "manifest.json").is_file():
                _sync_manifest_generation(
                    run_root,
                    plan_path=args.plan.resolve(),
                    state_path=args.state.resolve(),
                    plan_hash=digest(plan),
                    tasks=plan.get("tasks"),
                    merge_path=args.merge.resolve(),
                )
        result.pop("cases")
        status = result["status"]
        result["durationMs"] = round((time.monotonic() - started) * 1000, 3)
        print(json.dumps(result, ensure_ascii=False))
        return 2 if result["status"] == "BLOCKED" else 0
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
        error_reason = str(exc)
        print(json.dumps({"schemaVersion": 1, "status": "BLOCKED", "reason": error_reason}, ensure_ascii=False))
        return 2
    finally:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "argus/scripts"))
        from metrics import record
        extra = {"contractErrorRetries": 0, "command": command}
        if args.seal:
            extra["task"] = args.seal
        if error_reason:
            extra["reason"] = error_reason[:300]
        record(args.metrics or args.root / "validation.metrics.jsonl", "validation", started, status, **extra)


if __name__ == "__main__":
    raise SystemExit(main())
