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
from common import (digest, run_layout, file_hash, path_names, publish_bytes, require, safe_path, unique,
                    write_bytes_atomic, write_json_atomic)
from case_contract import (CASES, DB_CHECKS, DB_REVIEW,
                           execution_cases as convert, load_cases, render_review_artifact, require_judgeable,
                           review_artifact_matches, review_artifacts)
from case_reuse import (APPROVE_DECISION, REUSE_DECISION, approval_scope, evaluate_reuse, expected_input_hash,
                        extract_reuse_meta, freeze_approval_snapshot, human_evidence, public_reuse_report,
                        verify_approval_snapshot)


@contextmanager
def locked(run):
    with safe_path(run, ".lifecycle.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def read(run, name):
    return json.loads(safe_path(run, name).read_text())


def approved_cases(run, manifest):
    require(manifest.get("state") not in ("awaiting_case_review", "awaiting_user"),
            "pending human response conflicts with approval")
    safe_path(run, "cases/cases.json")
    doc = load_cases(run)
    cases = convert(doc)
    gate = manifest.get("gates", {}).get("humanCaseReview", {})
    config = read(run, run_layout.rel(run, "config"))
    require(config.get("runId") == manifest.get("runId"), "stale frozen configuration")
    require(manifest.get("runConfigHash") == file_hash(run_layout.path(run, "config")),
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
        source = manifest.get("source")
        if isinstance(source, dict) and (source.get("prdHash") or source.get("revision")):
            require(digest(cases) == manifest["baselineHash"], "stale review baselineHash")
            require(
                manifest["inputHash"] == expected_input_hash(manifest, matrix_deferred=bool(gate.get("matrixDeferred"))),
                "stale review inputHash",
            )
        snap_gaps = verify_approval_snapshot(run, gate)
        require(not snap_gaps, "; ".join(snap_gaps))
        approval_mode = gate.get("approvalMode", "direct")
        require(approval_mode in ("direct", "reused"), "invalid approval mode")
        reuse_meta = extract_reuse_meta(gate)
        case_ids = sorted(unique([c["caseId"] for c in cases], "review case IDs"))
        scope = approval_scope(
            manifest,
            hashes,
            case_ids,
            matrix_deferred=bool(gate.get("matrixDeferred")),
            snapshot=gate.get("snapshot"),
            reuse_meta=reuse_meta,
        )
        decision = REUSE_DECISION if approval_mode == "reused" else APPROVE_DECISION
        evidence = human_evidence(run, gate["approvalRef"], gate.get("approvalHash"), decision, scope)
        require(gate["reviewer"] == evidence["actor"] and gate["reviewedAt"] == evidence["recordedAt"],
                "review identity/time mismatch")
        if approval_mode == "reused":
            info = evaluate_reuse(run, manifest, doc)
            require(info["status"] in ("REUSABLE_EXACT", "REUSABLE_SCOPE_EXPANSION"),
                    "reused approval source invalid: " + "; ".join(info.get("gaps") or [info["status"]]))
            require(not info.get("missingMatrix"), "; ".join(info.get("gaps") or ["missing requiredMatrix"]))
            if info["status"] == "REUSABLE_SCOPE_EXPANSION":
                require(
                    gate.get("scopeExpansionConfirmed") is True
                    and gate.get("addedMatrix") == info["addedMatrix"]
                    and gate.get("parentRequiredMatrix") == info["parentMatrix"],
                    "reused approval missing confirmed platform scope expansion",
                )
            parent = info["parent"]
            require(
                gate.get("reusedFrom") == info["reusedFrom"]
                and gate.get("parentApprovalHash") == parent["approvalHash"]
                and gate.get("parentCasesHash") == parent["approvedCasesSourceDigest"]
                and gate.get("rootApproval") == parent["rootApproval"],
                "reused approval provenance mismatch",
            )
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


def _validate_review_import(run, manifest):
    imported = manifest.get("reviewImport")
    if imported is None:
        return []
    refs = imported.get("artifactRefs") if isinstance(imported, dict) else None
    require(isinstance(refs, list) and bool(refs), "review import artifacts are not approved")
    for ref in refs:
        require(safe_path(run, ref).is_file(), f"missing review import artifact: {ref}")
    return list(refs)


def approve(run, raw_ref, actor, recorded_at, source_ref, review_round):
    """Record an explicit human approval and freeze immutable snapshots of the approved artifacts."""
    receipt_ref = run_layout.rel(run, "caseReviewReceipt")
    from phase_gate import verify_design_proof
    from scheduler import save
    with locked(run):
        manifest = read(run, "manifest.json")
        config = read(run, run_layout.rel(run, "config"))
        require(config.get("runId") == manifest.get("runId"), "stale frozen configuration")
        require(manifest.get("runConfigHash") == file_hash(run_layout.path(run, "config")),
                "missing or changed frozen configuration hash")
        require(config["config"].get("execution", {}).get("requireHumanCaseReview", True) is True,
                "human review is disabled in frozen configuration")
        require(manifest.get("gates", {}).get("design", {}).get("status") == "PASSED", "design gate is not PASSED")
        gaps = verify_design_proof(run, manifest)
        require(not gaps, "; ".join(gaps))
        cr_path = safe_path(run, receipt_ref)
        if cr_path.is_file():
            cr = json.loads(cr_path.read_text(encoding="utf-8"))
            require(not (isinstance(cr, dict) and cr.get("mode") == "reused"),
                    "reused case-review receipt requires reuse-approval instead of direct approve")
        require(datetime.fromisoformat(recorded_at).utcoffset() is not None, "recordedAt requires timezone")
        raw_path = safe_path(run, raw_ref)
        require(raw_path.is_file(), "missing raw human evidence")
        source = manifest.get("source") or {}
        require(bool(source.get("prdHash")) and bool(source.get("revision")), "missing manifest.source.prdHash/revision")
        matrix = manifest.get("requiredMatrix")
        if matrix is not None:
            require(isinstance(matrix, list) and matrix, "missing required review matrix")
            unique(matrix, "review matrix")
        import_refs = _validate_review_import(run, manifest)
        doc = load_cases(run)
        cases = convert(doc)
        manifest["baselineHash"] = digest(cases)
        manifest["inputHash"] = expected_input_hash(manifest, matrix_deferred=matrix is None)
        names = list(review_artifacts(run, doc)) + import_refs
        hashes = {name: file_hash(safe_path(run, name)) for name in names}
        snapshot = freeze_approval_snapshot(run, review_round, doc, manifest)
        scope = approval_scope(
            manifest,
            hashes,
            sorted(c["caseId"] for c in cases),
            matrix_deferred=matrix is None,
            snapshot=snapshot,
        )
        approval_ref = f"cases/review/{review_round}/approval.json"
        target = safe_path(run, approval_ref)
        target.parent.mkdir(parents=True, exist_ok=True)
        publish_bytes(target, (json.dumps({
            "schemaVersion": 1, "sourceRef": source_ref, "actorType": "human", "actor": actor,
            "recordedAt": recorded_at, "decision": APPROVE_DECISION, "rawRef": raw_ref,
            "rawHash": file_hash(raw_path), "scope": scope,
        }, ensure_ascii=False, indent=2) + "\n").encode())
        manifest["state"] = "case_review_passed"
        gate = {
            "status": "PASSED", "runId": manifest["runId"], "baselineHash": manifest["baselineHash"],
            "inputHash": manifest["inputHash"], "artifactHashes": hashes, "snapshot": snapshot,
            "reviewer": actor, "reviewedAt": recorded_at, "approvalRef": approval_ref,
            "approvalHash": file_hash(target),
        }
        if matrix is None:
            gate["matrixDeferred"] = True
        manifest.setdefault("gates", {})["humanCaseReview"] = gate
        manifest.setdefault("timing", {}).setdefault("review", {})["approvedAt"] = recorded_at
        approved_cases(run, manifest)
        save(safe_path(run, "manifest.json"), manifest)
    return {"status": "PASSED", "approvalRef": approval_ref, "snapshotDir": snapshot["dir"], "cases": len(cases)}


def _format_invalid_reuse(info):
    parts = list(info.get("gaps") or [])
    for key, label in (("snapshotVsWorkingDiff", "快照与当前目录用例差异"), ("unverifiedDiff", "与来源目录用例差异")):
        diff = info.get(key)
        if isinstance(diff, dict) and not diff.get("identical"):
            changed = "、".join(diff.get("changedCaseIds") or [])
            rules = "、".join(diff.get("affectedRuleIds") or [])
            if changed:
                parts.append(f"{label}（未核验，不能直接放行）：变更用例 {changed}，受影响规则 {rules or '无'}")
    return "; ".join(parts) or "invalid reuse source"


def reuse_approval(run, raw_ref, actor, recorded_at, source_ref, review_round=1, confirm_scope_expansion=False):
    """Inherit verified independent review and human case approval from manifest.source.reusedFrom."""
    receipt_ref = run_layout.rel(run, "caseReviewReceipt")
    from phase_gate import complete_design, verify_design_proof
    from scheduler import save
    with locked(run):
        manifest = read(run, "manifest.json")
        config = read(run, run_layout.rel(run, "config"))
        require(config.get("runId") == manifest.get("runId"), "stale frozen configuration")
        require(manifest.get("runConfigHash") == file_hash(run_layout.path(run, "config")),
                "missing or changed frozen configuration hash")
        require(config["config"].get("execution", {}).get("requireHumanCaseReview", True) is True,
                "human review is disabled in frozen configuration")
        require(datetime.fromisoformat(recorded_at).utcoffset() is not None, "recordedAt requires timezone")
        raw_path = safe_path(run, raw_ref)
        require(raw_path.is_file(), "missing raw human evidence")
        require(type(review_round) is int and review_round > 0, "invalid review round")
        import_refs = _validate_review_import(run, manifest)

        info = evaluate_reuse(run, manifest)
        status = info["status"]
        require(status != "NOT_REUSED", "manifest.source.reusedFrom 未设置，无法沿用历史审批")
        if status == "INVALID_SOURCE":
            raise ValueError(_format_invalid_reuse(info))
        if status == "DELTA_REVIEW_REQUIRED":
            diff = info["diff"]
            changed = "、".join(diff.get("changedCaseIds") or []) or "非用例字段"
            rules = "、".join(diff.get("affectedRuleIds") or []) or "无"
            raise ValueError(
                f"用例与来源已批准版本存在差异（变更用例：{changed}；受影响规则：{rules}），"
                "不能跳过评审；请先运行 dispatch.py case_review 对差异做独立评审再人工确认"
            )
        if status == "REUSABLE_SCOPE_EXPANSION":
            if info.get("missingMatrix"):
                raise ValueError("; ".join(info["gaps"]))
            require(
                confirm_scope_expansion,
                f"来源 run {info['reusedFrom']} 原审批限定矩阵 {info['parentMatrix']}，"
                f"新增平台范围 {info['addedMatrix']} 须由人员确认后传入 --confirm-scope-expansion",
            )

        parent = info["parent"]
        parent_dir = Path(info["parentDir"])
        cases_target = safe_path(run, CASES)
        if not info["casesPresent"]:
            write_bytes_atomic(cases_target, safe_path(parent_dir, parent["approvedCasesRef"]).read_bytes())
        for rel in (DB_CHECKS, DB_REVIEW):  # 回执绑定已批准用例哈希，用例变了自然失效
            inherited = safe_path(parent_dir, rel)
            if not safe_path(run, rel).is_file() and inherited.is_file():
                write_bytes_atomic(safe_path(run, rel), inherited.read_bytes())

        doc = load_cases(run)
        if not review_artifact_matches(run, doc):
            render_review_artifact(run, doc)
        require(review_artifact_matches(run, doc), "评审表与 cases.json 不一致")

        reused_cr = {
            "schemaVersion": 1,
            "role": "case_review",
            "mode": "reused",
            "status": "completed",
            "reusedFrom": info["reusedFrom"],
            "parentApprovalRef": parent["approvalRef"],
            "parentApprovalHash": parent["approvalHash"],
            "parentCaseReviewReceiptRef": parent["caseReviewReceiptRef"],
            "parentCaseReviewReceiptHash": parent["caseReviewReceiptHash"],
            "parentCasesHash": parent["approvedCasesSourceDigest"],
            "casesHashAfterReview": file_hash(cases_target),
            "recordedAt": recorded_at,
        }
        cr_path = safe_path(run, receipt_ref)
        existing_cr = json.loads(cr_path.read_text(encoding="utf-8")) if cr_path.is_file() else None
        if existing_cr != reused_cr:
            write_json_atomic(cr_path, reused_cr)

        design_ok = (
            ((manifest.get("gates") or {}).get("design") or {}).get("status") == "PASSED"
            and not verify_design_proof(run, manifest)
        )
        if not design_ok:
            design_gate = complete_design(run)
            require(not design_gate.gaps, "; ".join(design_gate.gaps))

        manifest = read(run, "manifest.json")
        matrix = manifest.get("requiredMatrix")
        if matrix is not None:
            require(isinstance(matrix, list) and matrix, "missing required review matrix")
            unique(matrix, "review matrix")
        cases = convert(doc)
        manifest["baselineHash"] = digest(cases)
        manifest["inputHash"] = expected_input_hash(manifest, matrix_deferred=matrix is None)
        names = list(review_artifacts(run, doc)) + import_refs
        hashes = {name: file_hash(safe_path(run, name)) for name in names}
        snapshot = freeze_approval_snapshot(run, review_round, doc, manifest)
        reuse_meta = {
            "approvalMode": "reused",
            "reusedFrom": info["reusedFrom"],
            "parentApprovalRef": parent["approvalRef"],
            "parentApprovalHash": parent["approvalHash"],
            "parentCasesHash": parent["approvedCasesSourceDigest"],
            "rootApproval": parent["rootApproval"],
        }
        if status == "REUSABLE_SCOPE_EXPANSION":
            reuse_meta["scopeExpansionConfirmed"] = True
            reuse_meta["parentRequiredMatrix"] = info["parentMatrix"]
            reuse_meta["addedMatrix"] = info["addedMatrix"]
        scope = approval_scope(
            manifest,
            hashes,
            sorted(c["caseId"] for c in cases),
            matrix_deferred=matrix is None,
            snapshot=snapshot,
            reuse_meta=reuse_meta,
        )
        approval_ref = f"cases/review/{review_round}/approval.json"
        target = safe_path(run, approval_ref)
        target.parent.mkdir(parents=True, exist_ok=True)
        publish_bytes(target, (json.dumps({
            "schemaVersion": 1, "sourceRef": source_ref, "actorType": "human", "actor": actor,
            "recordedAt": recorded_at, "decision": REUSE_DECISION, "rawRef": raw_ref,
            "rawHash": file_hash(raw_path), "scope": scope,
        }, ensure_ascii=False, indent=2) + "\n").encode())
        manifest["state"] = "case_review_passed"
        gate = {
            "status": "PASSED", "runId": manifest["runId"], "baselineHash": manifest["baselineHash"],
            "inputHash": manifest["inputHash"], "artifactHashes": hashes, "snapshot": snapshot,
            "reviewer": actor, "reviewedAt": recorded_at, "approvalRef": approval_ref,
            "approvalHash": file_hash(target), **reuse_meta,
        }
        if matrix is None:
            gate["matrixDeferred"] = True
        manifest.setdefault("gates", {})["humanCaseReview"] = gate
        manifest.setdefault("timing", {}).setdefault("review", {})["approvedAt"] = recorded_at
        approved_cases(run, manifest)
        save(safe_path(run, "manifest.json"), manifest)
    return {
        "status": "PASSED",
        "approvalMode": "reused",
        "reusedFrom": info["reusedFrom"],
        "approvalRef": approval_ref,
        "snapshotDir": snapshot["dir"],
        "cases": len(cases),
        "formatConversion": info["formatConversion"],
        "scopeExpansionConfirmed": bool(reuse_meta.get("scopeExpansionConfirmed")),
        "addedMatrix": info["addedMatrix"],
    }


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
    snapshot_ref_path = run_layout.rel(run, "caseReviewSnapshot")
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
    snapshot = json.loads(safe_path(run, snapshot_ref_path).read_text(encoding="utf-8"))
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
    """Record case-review-receipt.json from the locked pre-review baseline and current files."""
    baseline_ref = run_layout.rel(run, "caseReviewBaseline")
    diff_ref = run_layout.rel(run, "caseReviewDiff")
    receipt_ref = run_layout.rel(run, "caseReviewReceipt")
    snapshot_ref_path = run_layout.rel(run, "caseReviewSnapshot")
    with locked(run):
        manifest = read(run, "manifest.json")
        cases_path = safe_path(run, CASES)
        require(cases_path.is_file(), f"missing {CASES}")
        require_judgeable(load_cases(run))
        baseline_path = safe_path(run, baseline_ref)
        require(baseline_path.is_file(),
                f"missing {baseline_ref} (run dispatch.py <runConfigPath> case_review before spawning review)")
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
        require(isinstance(baseline, dict) and baseline.get("schemaVersion") == 1
                and baseline.get("role") == "case_review", f"invalid {baseline_ref}")
        before_hash = str(baseline.get("casesHashBeforeReview") or "")
        require(bool(re.fullmatch(r"[0-9a-f]{64}", before_hash)), f"invalid casesHashBeforeReview in {baseline_ref}")
        if manifest.get("runId") and baseline.get("runId"):
            require(baseline["runId"] == manifest["runId"], f"{baseline_ref} runId mismatch")
        snapshot_path = safe_path(run, snapshot_ref_path)
        require(snapshot_path.is_file() and file_hash(snapshot_path) == before_hash,
                f"missing or stale {snapshot_ref_path} (rerun dispatch.py <runConfigPath> case_review --refresh-baseline)")
        clean_agent = str(agent_id or "").strip()
        require(bool(clean_agent) and clean_agent.lower() not in {"self", "main", "parent"},
                "agent_id must name an isolated case_review subagent")
        ev_rel = normalize_run_rel(run, evidence_ref, "evidence")
        ev_path = safe_path(run, ev_rel)
        receipt_path = safe_path(run, receipt_ref)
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
            "baselineRef": baseline_ref,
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
        diff_path = safe_path(run, diff_ref)
        if diff_path.is_file():
            try:
                diff_doc = json.loads(diff_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                diff_doc = None
            if isinstance(diff_doc, dict) and diff_doc.get("casesHashBeforeReview") == before_hash:
                receipt["reviewScope"] = "delta"
                receipt["diffRef"] = diff_ref
        write_json_atomic(receipt_path, receipt)
        return {
            "status": "PASSED",
            "receiptRef": receipt_ref,
            "baselineRef": baseline_ref,
            "casesHashBeforeReview": before_hash,
            "casesHashAfterReview": after_hash,
            "evidenceRef": ev_rel,
            "evidenceHash": ev_hash,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("operation", choices=("publish", "cleanup", "bind", "approve", "case-review", "check-reuse", "reuse-approval"))
    parser.add_argument("task", nargs="?")
    parser.add_argument("--attempt", type=int)
    parser.add_argument("--raw", help="approve/reuse-approval: run 内保存的人员原始回复或平台审批回执")
    parser.add_argument("--actor", help="approve/reuse-approval: 原始记录中的人员身份")
    parser.add_argument("--recorded-at", help="approve/reuse-approval: 原始记录时间，ISO 8601 带时区")
    parser.add_argument("--source-ref", help="approve/reuse-approval: 可重新读取的真实消息或审批记录引用")
    parser.add_argument("--round", type=int, default=1, help="approve/reuse-approval: 评审轮次")
    parser.add_argument("--confirm-scope-expansion", action="store_true",
                        help="reuse-approval: 人员已明确确认新增平台/矩阵范围")
    parser.add_argument("--agent-id", help="case-review: 独立评审子代理标识")
    parser.add_argument("--evidence", help="case-review: run 内保存的评审意见文件路径")
    parser.add_argument("--dispositions", help="case-review: run 内逐条处置评审意见的 JSON 文件")
    parser.add_argument("--review-model", help="case-review: 独立评审实际使用的模型标识（可选）")
    args = parser.parse_args()
    try:
        if args.operation == "check-reuse":
            info = evaluate_reuse(args.run)
            print(json.dumps(public_reuse_report(info), ensure_ascii=False, indent=2))
            return 0 if info["status"] in ("REUSABLE_EXACT", "REUSABLE_SCOPE_EXPANSION", "DELTA_REVIEW_REQUIRED") else 2
        if args.operation == "reuse-approval":
            require(all((args.raw, args.actor, args.recorded_at, args.source_ref)),
                    "reuse-approval requires --raw --actor --recorded-at --source-ref")
            result = reuse_approval(
                args.run, args.raw, args.actor, args.recorded_at, args.source_ref,
                args.round, args.confirm_scope_expansion,
            )
        elif args.operation == "approve":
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
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(json.dumps({"status": "BLOCKED", "reason": str(exc), "retryable": False}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
