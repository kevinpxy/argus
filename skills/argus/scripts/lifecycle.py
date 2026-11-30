#!/usr/bin/env python3
"""Publish validated specs and remove only task-owned scratch resources."""
import argparse
from datetime import datetime, timezone
from contextlib import contextmanager
import fcntl
import json
from pathlib import Path
import re
import shutil
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (digest, file_hash, path_names, publish_bytes, require, safe_path, unique,
                    write_json_atomic)
from case_contract import (CASE_REVIEW_BASELINE, CASE_REVIEW_RECEIPT, CASE_REVIEW_SNAPSHOT, CASES,
                           execution_cases as convert, load_cases, require_judgeable, review_artifacts)


@contextmanager
def locked(run):
    with safe_path(run, ".lifecycle.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def read(run, name):
    return json.loads(safe_path(run, name).read_text())


def human_evidence(run, reference, expected_hash, decision, scope):
    require(bool(reference) and bool(expected_hash), "missing human evidence reference/hash")
    require(file_hash(safe_path(run, reference)) == expected_hash, "changed human evidence")
    evidence = read(run, reference)
    require(evidence.get("schemaVersion") == 1 and evidence.get("actorType") == "human"
            and evidence.get("actor") and evidence.get("sourceRef"), "missing human evidence provenance")
    require(evidence.get("decision") == decision and evidence.get("scope") == scope,
            "human evidence decision/scope mismatch")
    require(datetime.fromisoformat(evidence["recordedAt"]).utcoffset() is not None,
            "human evidence timestamp requires timezone")
    require(evidence.get("rawRef") and evidence.get("rawHash"), "missing raw human evidence")
    require(file_hash(safe_path(run, evidence["rawRef"])) == evidence["rawHash"],
            "changed raw human evidence")
    # shortcut: local hashes prove consistency only; the host must verify the original human source.
    return evidence


def approved_cases(run, manifest):
    require(manifest.get("state") not in ("awaiting_case_review", "awaiting_user"),
            "pending human response conflicts with approval")
    safe_path(run, "cases/cases.json")
    doc = load_cases(run)
    cases = convert(doc)
    gate = manifest.get("gates", {}).get("humanCaseReview", {})
    config = read(run, "argus-model.json")
    require(config.get("runId") == manifest.get("runId"), "stale frozen configuration")
    require(manifest.get("runConfigHash") == file_hash(safe_path(run, "argus-model.json")),
            "missing or changed frozen configuration hash")
    enabled = config["config"].get("execution", {}).get("requireHumanCaseReview", True)
    require(type(enabled) is bool, "invalid review configuration")
    if enabled:
        require(gate.get("status") == "PASSED", "human review gate is not PASSED")
        for key in ("runId", "baselineHash", "inputHash"):
            require(manifest.get(key) and gate.get(key) == manifest[key], "stale review " + key)
        require(all(gate.get(k) for k in ("reviewer", "reviewedAt", "approvalRef")), "missing approval evidence")
        hashes = gate.get("artifactHashes", {})
        require(set(review_artifacts(run, doc)) <= hashes.keys(), "incomplete approval artifact hashes")
        for name, expected in hashes.items():
            require(file_hash(safe_path(run, name)) == expected, "changed approved artifact: " + name)
        case_ids = sorted(unique([c["caseId"] for c in cases], "review case IDs"))
        scope = {key: manifest[key] for key in ("runId", "baselineHash", "inputHash", "runConfigHash")}
        scope.update(artifactHashes=hashes, caseIds=case_ids)
        if not gate.get("matrixDeferred"):
            matrix = manifest.get("requiredMatrix")
            require(isinstance(matrix, list) and matrix, "missing required review matrix")
            unique(matrix, "review matrix")
            scope["requiredMatrix"] = matrix
        evidence = human_evidence(run, gate["approvalRef"], gate.get("approvalHash"),
                                  "approve-cases-and-validate", scope)
        require(gate["reviewer"] == evidence["actor"] and gate["reviewedAt"] == evidence["recordedAt"],
                "review identity/time mismatch")
        imported = manifest.get("reviewImport")
        if imported is not None:
            refs = imported.get("artifactRefs")
            require(isinstance(refs, list) and refs and set(refs) <= hashes.keys(),
                    "review import artifacts are not approved")
    else:
        require(gate.get("status") == "N/A" and gate.get("reason"), "disabled review requires N/A and reason")
        human_evidence(run, gate.get("authorizationRef"), gate.get("authorizationHash"),
                       "disable-human-review", {key: manifest[key] for key in ("runId", "runConfigHash")})
    return cases


def approve(run, raw_ref, actor, recorded_at, source_ref, review_round):
    """Record an explicit human approval; every hash is computed here, never hand-written."""
    from phase_gate import verify_design_proof
    from scheduler import save
    with locked(run):
        manifest = read(run, "manifest.json")
        require(manifest.get("gates", {}).get("design", {}).get("status") == "PASSED", "design gate is not PASSED")
        gaps = verify_design_proof(run, manifest)
        require(not gaps, "; ".join(gaps))
        require(datetime.fromisoformat(recorded_at).utcoffset() is not None, "recordedAt requires timezone")
        source = manifest.get("source") or {}
        require(bool(source.get("prdHash")) and bool(source.get("revision")), "missing manifest.source.prdHash/revision")
        matrix = manifest.get("requiredMatrix")
        if matrix is not None:
            require(isinstance(matrix, list) and matrix, "missing required review matrix")
            unique(matrix, "review matrix")
        doc = load_cases(run)
        cases = convert(doc)
        manifest["baselineHash"] = digest(cases)
        input_payload = {"source": source, "runConfigHash": manifest.get("runConfigHash"),
                         "baselineHash": manifest["baselineHash"]}
        if matrix is not None:
            input_payload["requiredMatrix"] = matrix
        manifest["inputHash"] = digest(input_payload)
        names = list(review_artifacts(run, doc)) + list((manifest.get("reviewImport") or {}).get("artifactRefs") or [])
        hashes = {name: file_hash(safe_path(run, name)) for name in names}
        scope = {key: manifest[key] for key in ("runId", "baselineHash", "inputHash", "runConfigHash")}
        scope.update(artifactHashes=hashes, caseIds=sorted(c["caseId"] for c in cases))
        if matrix is not None:
            scope["requiredMatrix"] = matrix
        approval_ref = f"cases/review/{review_round}/approval.json"
        target = safe_path(run, approval_ref)
        target.parent.mkdir(parents=True, exist_ok=True)
        publish_bytes(target, (json.dumps({
            "schemaVersion": 1, "sourceRef": source_ref, "actorType": "human", "actor": actor,
            "recordedAt": recorded_at, "decision": "approve-cases-and-validate", "rawRef": raw_ref,
            "rawHash": file_hash(safe_path(run, raw_ref)), "scope": scope,
        }, ensure_ascii=False, indent=2) + "\n").encode())
        manifest["state"] = "case_review_passed"
        gate = {
            "status": "PASSED", "runId": manifest["runId"], "baselineHash": manifest["baselineHash"],
            "inputHash": manifest["inputHash"], "artifactHashes": hashes, "reviewer": actor,
            "reviewedAt": recorded_at, "approvalRef": approval_ref, "approvalHash": file_hash(target)}
        if matrix is None:
            gate["matrixDeferred"] = True
        manifest.setdefault("gates", {})["humanCaseReview"] = gate
        manifest.setdefault("timing", {}).setdefault("review", {})["approvedAt"] = recorded_at
        approved_cases(run, manifest)
        save(safe_path(run, "manifest.json"), manifest)
    return {"status": "PASSED", "approvalRef": approval_ref, "cases": len(cases)}


def publication_inputs(run, task_id):
    manifest = read(run, "manifest.json")
    cases = approved_cases(run, manifest)
    plan = read(run, "cases/scripts/plan.json")
    require(plan.get("schemaVersion") == 1 and plan.get("runId") == manifest["runId"], "stale script plan")
    require(plan.get("approvedCasesHash") == digest(cases), "changed approved cases")
    tasks = plan["tasks"]
    unique([t["taskId"] for t in tasks], "script task IDs")
    path_names([t["taskId"] for t in tasks])
    path_names([t["specFile"] for t in tasks])
    assigned = [cid for t in tasks for cid in t["caseIds"]]
    require(unique(assigned, "script case IDs") == unique([c["caseId"] for c in cases], "approved case IDs"),
            "script case ownership mismatch")
    ids = {t["taskId"] for t in tasks}
    for task in tasks:
        role = task.get("moduleRole", "test")
        require(role in ("test", "locator", "page", "flow", "assertion", "fixture", "db-helper"),
                "invalid module role")
        require(isinstance(task["caseIds"], list) and
                (bool(task["caseIds"]) if role == "test" else task["caseIds"] == []),
                "only test tasks own cases")
        deps = unique(task.get("dependsOn", []), "module dependencies")
        require(deps <= ids and task["taskId"] not in deps, "invalid module dependencies")
        require(all(t.get("moduleRole", "test") != "test" for t in tasks if t["taskId"] in deps),
                "modules cannot import test tasks")
        tid = task["taskId"]
        require(tid.isascii() and all(c.isalnum() or c in "_-" for c in tid), "invalid taskId")
        safe_path(run, "harness/tests/" + task["specFile"])
    done = set()
    while len(done) < len(tasks):
        ready = {t["taskId"] for t in tasks if set(t.get("dependsOn", [])) <= done} - done
        require(ready, "cyclic module dependencies")
        done |= ready
    selected = [t for t in tasks if t["taskId"] == task_id]
    require(len(selected) == 1, "unknown script task")
    task = selected[0]
    receipt = read(run, f"cases/scripts/{task_id}/result.json")
    require(receipt.get("runId") == manifest["runId"] and receipt.get("planHash") == digest(plan)
            and receipt.get("taskId") == task_id, "stale script receipt")
    require(unique(receipt["caseIds"], "receipt cases") == set(task["caseIds"]), "receipt case ownership mismatch")
    source = safe_path(run, f"cases/scripts/{task_id}/" + task["specFile"])
    content = source.read_bytes()
    import hashlib
    require(hashlib.sha256(content).hexdigest() == receipt["specFileHash"], "spec hash mismatch")
    dependency_hashes = {}
    for dependency_id in task.get("dependsOn", []):
        _, dependency, _ = publication_inputs(run, dependency_id)
        dependency_hashes[dependency_id] = published_hash(run, plan, dependency)
    require(receipt.get("dependencyHashes", {}) == dependency_hashes, "changed module dependencies")
    titles = {}
    for case in cases:
        if case["caseId"] not in task["caseIds"]:
            continue
        titles[case["caseId"]] = case["title"]
    require(receipt.get("discoveredTitles") == titles, "script title ownership mismatch")
    return plan, task, content


def published_hash(run, plan, task):
    receipt = read(run, f"cases/scripts/{task['taskId']}/published.json")
    target_hash = file_hash(safe_path(run, "harness/tests/" + task["specFile"]))
    require(receipt.get("state") == "Published" and receipt.get("planHash") == digest(plan)
            and receipt.get("runId") == plan["runId"] and receipt.get("taskId") == task["taskId"]
            and receipt.get("specFile") == task["specFile"]
            and receipt.get("specFileHash") == target_hash
            and read(run, f"cases/scripts/{task['taskId']}/result.json").get("specFileHash") == target_hash,
            f"invalid published spec/module: {task['specFile']}")
    return target_hash


def unpublished_specs(run, plan):
    """源 spec 在发布后又被改过：runner 执行的仍是旧发布版本。"""
    stale = []
    for task in plan.get("tasks") or []:
        folder = f"cases/scripts/{task['taskId']}/"
        source = safe_path(run, folder + task["specFile"])
        if source.is_file() and file_hash(source) != read(run, folder + "result.json").get("specFileHash"):
            stale.append(task["specFile"])
    return stale


def validate_published_scripts(run):
    manifest = read(run, "manifest.json") if (run / "manifest.json").is_file() else {}
    plan_ref = (manifest.get("scripts") or {}).get("planRef")
    if not plan_ref and not (run / "cases/scripts/plan.json").exists():
        require(not (run / "cases/execution-cases.json").exists(), "missing script plan for bound cases")
        return {}
    plan = read(run, plan_ref or "cases/scripts/plan.json")
    require(plan.get("runId") and plan["runId"] == manifest.get("runId"), "stale script plan")
    require(isinstance(plan.get("tasks"), list) and plan["tasks"], "empty script plan")
    for task in plan["tasks"]:
        published_hash(run, plan, task)
    stale = unpublished_specs(run, plan)
    require(not stale, "unpublished spec edits: " + ", ".join(stale))
    return plan


def event(run, operation, task, started, status, **details):
    record = {"schemaVersion": 1, "operation": operation, "taskId": task,
              "runDir": str(run.resolve()), "recordedAt": time.time(),
              "status": status, "durationMs": round((time.monotonic() - started) * 1000, 3), **details}
    with safe_path(run, "lifecycle.jsonl").open("a") as output:
        output.write(json.dumps(record, ensure_ascii=False) + "\n")
    from metrics import record as measure
    measure(safe_path(run, "timing.metrics.jsonl"), operation, started, status)
    return record


def publish(run, task_id):
    from phase_gate import Gate
    started = time.monotonic()
    with locked(run):
        try:
            gate = Gate(run)
            gate.publish(task_id)
            require(not gate.gaps, "; ".join(gate.gaps))
            plan, task, content = gate.publication
            target = safe_path(run, "harness/tests/" + task["specFile"])
            target.parent.mkdir(parents=True, exist_ok=True)
            publish_bytes(target, content)
            # Each spec commits independently; a later task failure does not regenerate it.
            receipt = {"schemaVersion": 1, "state": "Published", "runId": plan["runId"],
                       "planHash": digest(plan), "taskId": task_id, "specFile": task["specFile"],
                       "specFileHash": file_hash(target)}
            publish_bytes(safe_path(run, f"cases/scripts/{task_id}/published.json"),
                          (json.dumps(receipt, sort_keys=True) + "\n").encode())
            return event(run, "publish", task_id, started, "Published", specFile=task["specFile"])
        except (ValueError, OSError, KeyError, TypeError) as exc:
            event(run, "publish", task_id, started, "BLOCKED", errorType=type(exc).__name__)
            raise


def cleanup(run, task_id, attempt):
    started = time.monotonic()
    with locked(run):
        try:
            manifest = read(run, "manifest.json")
            plan = read(run, "cases/scripts/plan.json")
            require(plan["runId"] == manifest["runId"] and task_id in {t["taskId"] for t in plan["tasks"]},
                    "cleanup task ownership mismatch")
            require(task_id.isascii() and all(c.isalnum() or c in "_-" for c in task_id)
                    and type(attempt) is int and attempt > 0, "invalid cleanup identity")
            scratch = safe_path(run, f"tmp/{task_id}/{attempt}")
            removed = scratch.exists()
            if removed:
                owner = read(run, f"tmp/{task_id}/{attempt}/owner.json")
                require(owner == {"runId": manifest["runId"], "taskId": task_id, "attempt": attempt,
                                  "state": "stopped"}, "scratch owner must confirm stopped worker")
                require(not any(p.is_symlink() for p in scratch.rglob("*")), "symlink in scratch resources")
                shutil.rmtree(scratch)
            return event(run, "cleanup", task_id, started, "PASSED", attempt=attempt, removed=removed)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            event(run, "cleanup", task_id, started, "BLOCKED", errorType=type(exc).__name__)
            raise


def execution_cases(run):
    manifest = read(run, "manifest.json")
    cases = approved_cases(run, manifest)
    plan = read(run, "cases/scripts/plan.json")
    refs = {}
    for task in plan["tasks"]:
        publication_inputs(run, task["taskId"])
        published_hash(run, plan, task)
        target = "harness/tests/" + task["specFile"]
        for cid in task["caseIds"]:
            source_receipt = read(run, f"cases/scripts/{task['taskId']}/result.json")
            refs[cid] = target + "::" + source_receipt["discoveredTitles"][cid]
    return [{**c, "automationRef": refs[c["caseId"]]}
            for c in cases]


def normalize_run_rel(run, ref, label):
    require(isinstance(ref, str) and bool(ref.strip()), f"missing {label}")
    raw = ref.strip()
    candidate = Path(raw)
    if candidate.is_absolute():
        resolved_run = run.resolve()
        resolved = candidate.resolve()
        require(resolved.is_relative_to(resolved_run), f"{label} escapes run directory")
        raw = resolved.relative_to(resolved_run).as_posix()
    safe_path(run, raw)
    return raw


FINDING_TYPES = {"遗漏", "重复", "凑数", "含糊", "口径", "冗长", "脱节"}


def _json_file(run, ref, field):
    rel = normalize_run_rel(run, ref, field)
    path = safe_path(run, rel)
    require(path.is_file(), f"missing {field} file: {rel}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ValueError(f"{field} file is not JSON: {rel} ({exc})") from exc


def check_dispositions(run, findings_doc, dispositions_doc):
    """逐条核对评审意见都有处置：fixed 须真改了用例，rejected 须写理由，question 须落进 questions。"""
    findings = findings_doc.get("findings") if isinstance(findings_doc, dict) else None
    require(isinstance(findings, list),
            'review evidence must be JSON {"findings": [{"id","type","cases","issue","suggestion"}]}; no issue = []')
    ids = []
    for f in findings:
        require(isinstance(f, dict) and str(f.get("id") or "").strip(), "each finding needs an id")
        require(f.get("type") in FINDING_TYPES, f"finding {f['id']}: type must be one of {sorted(FINDING_TYPES)}")
        ids.append(str(f["id"]).strip())
    require(len(ids) == len(set(ids)), "finding ids must be unique")
    entries = dispositions_doc.get("dispositions") if isinstance(dispositions_doc, dict) else None
    require(isinstance(entries, list), 'dispositions file must be JSON {"dispositions": [...]}')
    by_id = {}
    for d in entries:
        require(isinstance(d, dict) and str(d.get("finding") or "").strip() in ids,
                f"disposition {d!r} must reference a finding id in {ids}")
        require(d["finding"] not in by_id, f"finding {d['finding']} disposed twice")
        by_id[d["finding"]] = d
    missing = [i for i in ids if i not in by_id]
    require(not missing, f"findings without disposition: {', '.join(missing)}")
    snapshot = json.loads(safe_path(run, CASE_REVIEW_SNAPSHOT).read_text(encoding="utf-8"))
    current = json.loads(safe_path(run, CASES).read_text(encoding="utf-8"))
    before = {c.get("id"): c for c in snapshot.get("cases", [])}
    after = {c.get("id"): c for c in current.get("cases", [])}
    topics = {str(q.get("topic") or "").strip() for q in current.get("questions", []) if isinstance(q, dict)}
    for fid, d in by_id.items():
        action = d.get("action")
        if action == "fixed":
            cases = d.get("cases")
            require(isinstance(cases, list) and bool(cases), f"finding {fid}: fixed needs the changed case ids")
            same = [c for c in cases if before.get(c) == after.get(c)]
            require(not same, f"finding {fid}: marked fixed but {', '.join(map(str, same))} unchanged since review")
        elif action == "rejected":
            require(bool(str(d.get("reason") or "").strip()), f"finding {fid}: rejected needs a reason")
        elif action == "question":
            require(str(d.get("topic") or "").strip() in topics,
                    f"finding {fid}: question topic {d.get('topic')!r} not found in cases.json questions")
        else:
            raise ValueError(f"finding {fid}: action must be fixed / rejected / question")
    return [by_id[i] for i in ids]


def record_case_review(run, agent_id, evidence_ref, dispositions_ref, review_model=None):
    """Record evidence/case-review-receipt.json from the locked pre-review baseline and current files."""
    with locked(run):
        manifest = read(run, "manifest.json")
        cases_path = safe_path(run, CASES)
        require(cases_path.is_file(), f"missing {CASES}")
        require_judgeable(load_cases(run))
        baseline_path = safe_path(run, CASE_REVIEW_BASELINE)
        require(baseline_path.is_file(),
                f"missing {CASE_REVIEW_BASELINE} (run dispatch.py <runConfigPath> case_review before spawning review)")
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
        require(isinstance(baseline, dict) and baseline.get("schemaVersion") == 1
                and baseline.get("role") == "case_review", f"invalid {CASE_REVIEW_BASELINE}")
        before_hash = str(baseline.get("casesHashBeforeReview") or "")
        require(bool(re.fullmatch(r"[0-9a-f]{64}", before_hash)), f"invalid casesHashBeforeReview in {CASE_REVIEW_BASELINE}")
        if manifest.get("runId") and baseline.get("runId"):
            require(baseline["runId"] == manifest["runId"], f"{CASE_REVIEW_BASELINE} runId mismatch")
        snapshot_path = safe_path(run, CASE_REVIEW_SNAPSHOT)
        require(snapshot_path.is_file() and file_hash(snapshot_path) == before_hash,
                f"missing or stale {CASE_REVIEW_SNAPSHOT} (rerun dispatch.py <runConfigPath> case_review --refresh-baseline)")
        clean_agent = str(agent_id or "").strip()
        require(bool(clean_agent) and clean_agent.lower() not in {"self", "main", "parent"},
                "agent_id must name an isolated case_review subagent")
        ev_rel = normalize_run_rel(run, evidence_ref, "evidence")
        ev_path = safe_path(run, ev_rel)
        receipt_path = safe_path(run, CASE_REVIEW_RECEIPT)
        forbidden = {cases_path.resolve(), receipt_path.resolve(), baseline_path.resolve()}
        require(ev_path.is_file() and ev_path.resolve() not in forbidden,
                f"invalid or missing review evidence file: {ev_rel}")
        require(bool(ev_path.read_text(encoding="utf-8", errors="ignore").strip()),
                f"review evidence file is empty: {ev_rel}")
        try:
            findings_doc = json.loads(ev_path.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise ValueError(f"review evidence must be JSON: {ev_rel} ({exc})") from exc
        dispositions_doc = _json_file(run, dispositions_ref, "dispositions")
        disposition = check_dispositions(run, findings_doc, dispositions_doc) or "评审意见为无"
        after_hash = file_hash(cases_path)
        ev_hash = file_hash(ev_path)
        receipt = {
            "schemaVersion": 1,
            "role": "case_review",
            "agentId": clean_agent,
            "isolated": True,
            "forkTurns": "none",
            "baselineRef": CASE_REVIEW_BASELINE,
            "casesHashBeforeReview": before_hash,
            "casesHashAfterReview": after_hash,
            "evidenceRef": ev_rel,
            "evidenceHash": ev_hash,
            "status": "completed",
            "disposition": disposition,
            "recordedAt": datetime.now(timezone.utc).isoformat(),
        }
        if review_model and str(review_model).strip():
            receipt["reviewModel"] = str(review_model).strip()
        write_json_atomic(receipt_path, receipt)
        return {
            "status": "PASSED",
            "receiptRef": CASE_REVIEW_RECEIPT,
            "baselineRef": CASE_REVIEW_BASELINE,
            "casesHashBeforeReview": before_hash,
            "casesHashAfterReview": after_hash,
            "evidenceRef": ev_rel,
            "evidenceHash": ev_hash,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("operation", choices=("publish", "cleanup", "bind", "approve", "case-review"))
    parser.add_argument("task", nargs="?")
    parser.add_argument("--attempt", type=int)
    parser.add_argument("--raw", help="approve: run 内保存的人员原始回复或平台审批回执")
    parser.add_argument("--actor", help="approve: 原始记录中的人员身份")
    parser.add_argument("--recorded-at", help="approve: 原始记录时间，ISO 8601 带时区")
    parser.add_argument("--source-ref", help="approve: 可重新读取的真实消息或审批记录引用")
    parser.add_argument("--round", type=int, default=1, help="approve: 评审轮次")
    parser.add_argument("--agent-id", help="case-review: 独立评审子代理标识")
    parser.add_argument("--evidence", help="case-review: run 内保存的评审意见文件路径")
    parser.add_argument("--dispositions", help="case-review: run 内逐条处置评审意见的 JSON 文件")
    parser.add_argument("--review-model", help="case-review: 独立评审实际使用的模型标识（可选）")
    args = parser.parse_args()
    try:
        if args.operation == "approve":
            require(all((args.raw, args.actor, args.recorded_at, args.source_ref)),
                    "approve requires --raw --actor --recorded-at --source-ref")
            result = approve(args.run, args.raw, args.actor, args.recorded_at, args.source_ref, args.round)
        elif args.operation == "case-review":
            require(bool(args.agent_id) and bool(args.evidence) and bool(args.dispositions),
                    "case-review requires --agent-id --evidence --dispositions")
            result = record_case_review(args.run, args.agent_id, args.evidence, args.dispositions, args.review_model)
        elif args.operation == "bind":
            with locked(args.run):
                cases = execution_cases(args.run)
                publish_bytes(safe_path(args.run, "cases/execution-cases.json"),
                              (json.dumps(cases, ensure_ascii=False, indent=2) + "\n").encode())
            result = {"status": "PASSED", "cases": len(cases)}
        else:
            require(bool(args.task), "task is required")
            result = publish(args.run, args.task) if args.operation == "publish" else cleanup(args.run, args.task, args.attempt)
        print(json.dumps(result))
        return 0
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(json.dumps({"status": "BLOCKED", "reason": str(exc), "retryable": False}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
