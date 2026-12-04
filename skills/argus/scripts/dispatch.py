#!/usr/bin/env python3
"""Print host spawn parameters for one frozen role. Null means omit that argument."""
import argparse
import copy
from datetime import datetime, timezone
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from agent_roles import ROLE_PURPOSES
from case_contract import (CASES, IMPORT_BASELINE, load_cases, load_cases_file, require_judgeable)
from case_reuse import evaluate_reuse, import_diff, import_unchanged
from common import file_hash, run_layout, safe_path, write_json_atomic

INHERIT = {"inherit-parent", "auto", "host.default"}
SUFFIX_HOSTS = {"pi"}  # hosts that take the thinking level only as a model suffix
BINDING_KEYS = {"mode", "model", "provider", "effort"}
ADJUSTMENT_KEYS = {"revision", "requestedAt", "requestRef", "baseConfigHash", "previousRevision",
                   "fieldDiff", "overrides", "decisionRef", "capabilityEvidenceRef",
                   "effectiveFrom"}
EVIDENCE_KEYS = ("requestedAt", "requestRef", "decisionRef", "capabilityEvidenceRef",
                 "effectiveFrom")


def host_id(value):
    if (not isinstance(value, str) or value == "unknown" or "://" in value
            or not re.fullmatch(r"[A-Za-z0-9_./:@+-]{1,160}", value)):
        return None
    return value


def qualify(model, provider):
    """Registry ids that carry a level suffix must name the provider."""
    if model and provider and not model.startswith(provider + "/"):
        return f"{provider}/{model}"
    return model


def adjusted_config(snapshot, raw, path):
    """Layer verified per-run adjustments on the frozen snapshot.

    Returns (config, revision, rejection). Adjustments live next to the snapshot and are
    applied in revision order over the frozen config; the first unverifiable entry ends the
    chain, so the call keeps using the last revision that did verify.
    """
    document = path.parent / "model-adjustments.json"
    if not document.is_file():
        return snapshot["config"], 0, None
    try:
        data = json.loads(document.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return snapshot["config"], 0, f"model-adjustments.json unreadable: {exc}"
    digest = hashlib.sha256(raw).hexdigest()
    if not isinstance(data, dict) or data.get("schemaVersion") != 1:
        return snapshot["config"], 0, "model-adjustments.json is not schemaVersion 1"
    if data.get("runId") != snapshot.get("runId"):
        return snapshot["config"], 0, "model-adjustments.json belongs to a different run"
    entries = data.get("adjustments")
    if not isinstance(entries, list):
        return snapshot["config"], 0, "model-adjustments.json has no adjustments list"
    config = copy.deepcopy(snapshot["config"])
    revision = 0
    for entry in entries:
        problem = adjustment_problem(entry, revision, digest, config)
        if problem:
            return config, revision, f"revision {revision + 1} not applied: {problem}"
        overrides = entry["overrides"]
        for role, binding in overrides.get("roles", {}).items():
            config["roles"][role] = dict(binding)
        if "defaultEffort" in overrides:
            config["defaultEffort"] = overrides["defaultEffort"]
        revision = entry["revision"]
    return config, revision, None


def adjustment_problem(entry, applied, digest, config):
    if not isinstance(entry, dict):
        return "entry is not an object"
    if set(entry) - ADJUSTMENT_KEYS:
        return "unknown fields " + ", ".join(sorted(set(entry) - ADJUSTMENT_KEYS))
    if entry.get("revision") != applied + 1 or entry.get("previousRevision") != applied:
        return "revision chain is not consecutive"
    if entry.get("baseConfigHash") != digest:
        return "baseConfigHash does not match the frozen snapshot"
    for key in EVIDENCE_KEYS:
        if not isinstance(entry.get(key), str) or not entry[key].strip():
            return "missing " + key
    overrides = entry.get("overrides")
    if not isinstance(overrides, dict) or set(overrides) - {"roles", "defaultEffort"}:
        return "overrides may only change roles and defaultEffort"
    roles = overrides.get("roles", {})
    if not isinstance(roles, dict):
        return "overrides.roles is not an object"
    for role, binding in roles.items():
        if role not in ROLE_PURPOSES:
            return f"{role} is not a supported role"
        if role not in config["roles"]:
            return f"{role} is not a frozen role"
        if not isinstance(binding, dict) or set(binding) - BINDING_KEYS:
            return f"{role} binding has unknown fields"
    if "defaultEffort" in overrides and host_id(overrides["defaultEffort"]) is None and \
            overrides["defaultEffort"] not in {"session", "model-default"}:
        return "defaultEffort is not a host effort id"
    return None


def resolve_role(snapshot, role, config=None):
    if role not in ROLE_PURPOSES:
        raise ValueError("unknown role")
    config = config if config is not None else snapshot["config"]
    if role not in config.get("roles", {}):
        raise ValueError(f"frozen run has no {role} binding; reconfigure setup-argus and start a new run with --new-task")
    binding = config["roles"][role]
    configured = binding.get("model", "inherit-parent")
    if configured in INHERIT:
        model = None
    else:
        model = host_id(configured)
        if model is None:
            raise ValueError("frozen model is not a host model id")
    requested = binding.get("effort", config.get("defaultEffort", "session"))
    session = snapshot.get("sessionEffective") or {}
    if requested in {"session", "model-default"}:
        effort = host_id(session.get("effort")) if requested == "session" else None
    else:
        effort = host_id(requested)
        if effort is None:
            raise ValueError("frozen effort is not a host effort id")
    if effort is not None and snapshot.get("host") in SUFFIX_HOSTS:
        base = qualify(model or host_id(session.get("model")),
                       host_id(binding.get("provider")) or host_id(session.get("provider")))
        if base is None:
            raise ValueError("session model is unknown; record it with --session-model at run init")
        card = {"role": role, "modelParameter": f"{base}:{effort}", "effortParameter": None,
                "resolvedEffort": effort, "agentType": None}
    else:
        card = {"role": role, "modelParameter": model, "effortParameter": effort,
                "resolvedEffort": effort, "agentType": None}
    if role == "case_review":
        card["forkTurns"] = "none"
    return card


def lock_case_review_baseline(run_dir, run_id, refresh=False):
    """Lock the pre-review cases.json SHA-256 before spawning an isolated case_review agent."""
    baseline_ref = run_layout.rel(run_dir, "caseReviewBaseline")
    receipt_ref = run_layout.rel(run_dir, "caseReviewReceipt")
    snapshot_ref_path = run_layout.rel(run_dir, "caseReviewSnapshot")
    cases_path = safe_path(run_dir, CASES)
    if not cases_path.is_file():
        if (run_dir / "manifest.json").is_file():
            raise ValueError(f"{CASES} 不存在，请先写用例并通过 lint 再派发 case_review")
        return None
    require_judgeable(load_cases(run_dir))
    current_hash = file_hash(cases_path)
    baseline_path = safe_path(run_dir, baseline_ref)
    receipt_path = safe_path(run_dir, receipt_ref)
    snapshot_path = safe_path(run_dir, snapshot_ref_path)
    existing = None
    if baseline_path.is_file():
        try:
            existing = json.loads(baseline_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            existing = None
    valid_existing = (
        isinstance(existing, dict)
        and existing.get("schemaVersion") == 1
        and existing.get("role") == "case_review"
        and bool(re.fullmatch(r"[0-9a-f]{64}", str(existing.get("casesHashBeforeReview") or "")))
        and snapshot_path.is_file() and file_hash(snapshot_path) == existing["casesHashBeforeReview"]
    )
    should_write = refresh or not valid_existing
    if not should_write and receipt_path.is_file():
        try:
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            receipt = None
        if isinstance(receipt, dict) and receipt.get("casesHashAfterReview") != current_hash:
            should_write = True
    if not should_write:
        return existing
    # 快照供 case-review 逐条核对“已修改”的处置确实改动了对应用例
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    snapshot_path.write_bytes(cases_path.read_bytes())
    baseline = {
        "schemaVersion": 1,
        "runId": run_id,
        "role": "case_review",
        "casesRef": CASES,
        "casesHashBeforeReview": current_hash,
        "recordedAt": datetime.now(timezone.utc).isoformat(),
    }
    write_json_atomic(baseline_path, baseline)
    return baseline


def case_review_reuse_scope(run_dir, run_id, baseline):
    """Inspect manifest.source.reusedFrom and persist case-review-diff.json for delta reviews."""
    diff_ref = run_layout.rel(run_dir, "caseReviewDiff")
    snapshot_ref_path = run_layout.rel(run_dir, "caseReviewSnapshot")
    diff_path = safe_path(run_dir, diff_ref)
    snapshot_path = safe_path(run_dir, snapshot_ref_path)
    locked_doc = load_cases_file(snapshot_path, snapshot_ref_path) if snapshot_path.is_file() else None
    info = evaluate_reuse(run_dir, current_doc=locked_doc)
    status = info["status"]
    if status == "NOT_REUSED":
        return import_review_scope(run_dir, run_id, baseline, locked_doc, diff_path, diff_ref)
    if status == "DELTA_REVIEW_REQUIRED":
        diff = info["diff"]
        parent = info["parent"]
        write_json_atomic(diff_path, {
            "schemaVersion": 1,
            "runId": run_id,
            "reusedFrom": info["reusedFrom"],
            "parentApprovalRef": parent["approvalRef"],
            "parentApprovalHash": parent["approvalHash"],
            "casesHashBeforeReview": baseline["casesHashBeforeReview"],
            "diff": diff,
        })
        return {
            "reviewScope": "delta",
            "reusedFrom": info["reusedFrom"],
            "diffRef": diff_ref,
            "changedCaseIds": diff["changedCaseIds"],
            "affectedRuleIds": diff["affectedRuleIds"],
            "unchangedCaseCount": len(diff["unchangedCaseIds"]),
        }
    diff_path.unlink(missing_ok=True)
    if status in ("REUSABLE_EXACT", "REUSABLE_SCOPE_EXPANSION"):
        return {
            "reviewScope": "reusable_no_review_needed",
            "reusedFrom": info["reusedFrom"],
            "reuseStatus": status,
            "addedMatrix": info["addedMatrix"],
        }
    return {
        "reviewScope": "full",
        "reusedFrom": info["reusedFrom"],
        "reuseStatus": status,
        "reuseGaps": info.get("gaps") or [],
    }


def import_review_scope(run_dir, run_id, baseline, locked_doc, diff_path, diff_ref):
    """外部接入的用例只评审相对原样转换稿改写或补充的部分；原样未改时记免评审回执，没有转换稿时全量评审。"""
    found = import_diff(run_dir, locked_doc) if locked_doc is not None else None
    if found is None:
        diff_path.unlink(missing_ok=True)
        return {}
    import_hash, diff = found
    if import_unchanged(diff):
        diff_path.unlink(missing_ok=True)
        receipt_ref = run_layout.rel(run_dir, "caseReviewReceipt")
        write_json_atomic(safe_path(run_dir, receipt_ref), {
            "schemaVersion": 1,
            "role": "case_review",
            "mode": "import_unchanged",
            "importBaselineRef": IMPORT_BASELINE,
            "importBaselineHash": import_hash,
            "casesHashBeforeReview": baseline["casesHashBeforeReview"],
            "casesHashAfterReview": baseline["casesHashBeforeReview"],
            "status": "completed",
            "disposition": "原样接入，无改写或补充，独立评审不适用",
            "recordedAt": datetime.now(timezone.utc).isoformat(),
        })
        return {"reviewScope": "import_unchanged", "importBaselineRef": IMPORT_BASELINE,
                "receiptRef": receipt_ref, "note": "用例与原样转换稿一致，已记录免评审回执，无需派发评审子 Agent"}
    write_json_atomic(diff_path, {
        "schemaVersion": 1,
        "runId": run_id,
        "importBaselineRef": IMPORT_BASELINE,
        "importBaselineHash": import_hash,
        "casesHashBeforeReview": baseline["casesHashBeforeReview"],
        "diff": diff,
    })
    return {
        "reviewScope": "delta",
        "importBaselineRef": IMPORT_BASELINE,
        "diffRef": diff_ref,
        "changedCaseIds": diff["changedCaseIds"],
        "affectedRuleIds": diff["affectedRuleIds"],
        "unchangedCaseCount": len(diff["unchangedCaseIds"]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path, help="Frozen run snapshot (run-config.json; older runs argus-model.json)")
    parser.add_argument("role", choices=ROLE_PURPOSES)
    parser.add_argument("--refresh-baseline", action="store_true",
                        help="case_review: refresh the pre-review cases.json baseline hash")
    args = parser.parse_args()
    try:
        raw = args.config.read_bytes()
        snapshot = json.loads(raw)
        config, revision, rejection = adjusted_config(snapshot, raw, args.config)
        card = resolve_role(snapshot, args.role, config)
        if args.role == "case_review":
            run_dir = args.config.resolve().parent
            baseline = lock_case_review_baseline(
                run_dir, snapshot.get("runId"), args.refresh_baseline)
            if baseline is not None:
                card["baselineRef"] = run_layout.rel(run_dir, "caseReviewBaseline")
                card["casesHashBeforeReview"] = baseline["casesHashBeforeReview"]
                card.update(case_review_reuse_scope(run_dir, snapshot.get("runId"), baseline))
    except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        print(json.dumps({"status": "BLOCKED", "reason": str(exc)}, ensure_ascii=False))
        return 2
    card["configRevision"] = revision
    card["permissions"] = {
        "targetRepo": "read-only",
        "allowAppBuild": False,
        "writeScope": str(args.config.resolve().parent),
    }
    if rejection:
        card["adjustmentRejection"] = rejection
    print(json.dumps(card, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
