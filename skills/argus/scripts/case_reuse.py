"""Approved case snapshots, parent approval verification and delta diffing for Argus runs."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import re

from case_contract import (
    CASES,
    IMPORT_BASELINE,
    case_format,
    execution_cases,
    load_cases_file,
    review_artifacts,
    source_digest,
)
from common import digest, file_hash, publish_bytes, require, run_layout, safe_path, unique

APPROVE_DECISION = "approve-cases-and-validate"
REUSE_DECISION = "reuse-approved-cases"
HEX64 = re.compile(r"^[0-9a-f]{64}$")
CASE_COMPARE_FIELDS = ("group", "title", "priority", "rules", "preconditions", "steps", "expected", "suite")
META_FIELDS = ("feature", "version", "source")


def _read_json_safe(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"{path.name} JSON 解析失败：{exc}") from exc


def human_evidence(run: Path, reference: str | None, expected_hash: str | None, decision: str, scope: dict) -> dict:
    require(bool(reference) and bool(expected_hash), "missing human evidence reference/hash")
    require(file_hash(safe_path(run, reference)) == expected_hash, "changed human evidence")
    evidence = json.loads(safe_path(run, reference).read_text(encoding="utf-8"))
    require(
        evidence.get("schemaVersion") == 1
        and evidence.get("actorType") == "human"
        and evidence.get("actor")
        and evidence.get("sourceRef"),
        "missing human evidence provenance",
    )
    require(
        evidence.get("decision") == decision and evidence.get("scope") == scope,
        "human evidence decision/scope mismatch",
    )
    require(
        datetime.fromisoformat(evidence["recordedAt"]).utcoffset() is not None,
        "human evidence timestamp requires timezone",
    )
    require(evidence.get("rawRef") and evidence.get("rawHash"), "missing raw human evidence")
    require(file_hash(safe_path(run, evidence["rawRef"])) == evidence["rawHash"], "changed raw human evidence")
    return evidence


def expected_input_hash(manifest: dict, *, matrix_deferred: bool = False) -> str:
    payload = {
        "source": manifest.get("source") or {},
        "runConfigHash": manifest.get("runConfigHash"),
        "baselineHash": manifest["baselineHash"],
    }
    if not matrix_deferred:
        matrix = manifest.get("requiredMatrix")
        if matrix is not None:
            payload["requiredMatrix"] = matrix
    return digest(payload)


def approval_scope(
    manifest: dict,
    hashes: dict[str, str],
    case_ids: list[str],
    *,
    matrix_deferred: bool = False,
    snapshot: dict | None = None,
    reuse_meta: dict | None = None,
) -> dict:
    scope = {key: manifest[key] for key in ("runId", "baselineHash", "inputHash", "runConfigHash")}
    scope.update(artifactHashes=hashes, caseIds=case_ids)
    if not matrix_deferred:
        matrix = manifest.get("requiredMatrix")
        require(isinstance(matrix, list) and matrix, "missing required review matrix")
        unique(matrix, "review matrix")
        scope["requiredMatrix"] = matrix
    if snapshot is not None:
        scope["snapshot"] = snapshot
    if reuse_meta is not None:
        scope["reuse"] = reuse_meta
    return scope


def extract_reuse_meta(gate: dict) -> dict | None:
    if gate.get("approvalMode") != "reused":
        return None
    meta = {
        "approvalMode": "reused",
        "reusedFrom": gate.get("reusedFrom"),
        "parentApprovalRef": gate.get("parentApprovalRef"),
        "parentApprovalHash": gate.get("parentApprovalHash"),
        "parentCasesHash": gate.get("parentCasesHash"),
        "rootApproval": gate.get("rootApproval"),
    }
    if gate.get("scopeExpansionConfirmed"):
        meta["scopeExpansionConfirmed"] = True
        meta["parentRequiredMatrix"] = gate.get("parentRequiredMatrix")
        meta["addedMatrix"] = gate.get("addedMatrix")
    return meta


def snapshot_ref(review_round: int, rel: str) -> str:
    return f"cases/review/{review_round}/snapshot/{rel}"


def freeze_approval_snapshot(run_dir: Path, review_round: int, doc: dict, manifest: dict) -> dict:
    """Atomically copy approved cases, review deliverable and receipts into cases/review/<round>/snapshot/."""
    baseline_ref = run_layout.rel(run_dir, "caseReviewBaseline")
    diff_ref = run_layout.rel(run_dir, "caseReviewDiff")
    receipt_ref = run_layout.rel(run_dir, "caseReviewReceipt")
    require(type(review_round) is int and review_round > 0, "invalid review round")
    snap_dir = f"cases/review/{review_round}/snapshot"
    prefix = snap_dir + "/"
    review_rel = review_artifacts(run_dir, doc)[1]
    design_rel = ((manifest.get("gates") or {}).get("design") or {}).get("receiptRef") or run_layout.rel(run_dir, "designReceipt")

    candidates: list[str] = [CASES, review_rel]
    optional: list[str] = [design_rel, receipt_ref, baseline_ref, diff_ref]

    receipt_path = safe_path(run_dir, receipt_ref)
    case_review_ev_rel = None
    if receipt_path.is_file():
        try:
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            receipt = None
        if isinstance(receipt, dict):
            ev_ref = receipt.get("evidenceRef")
            if isinstance(ev_ref, str) and ev_ref.strip():
                safe_path(run_dir, ev_ref.strip())
                case_review_ev_rel = ev_ref.strip()
                optional.append(case_review_ev_rel)

    for imp_ref in (manifest.get("reviewImport") or {}).get("artifactRefs") or []:
        if isinstance(imp_ref, str) and imp_ref.strip() and not imp_ref.startswith(prefix):
            optional.append(imp_ref.strip())

    refs: list[str] = []
    for rel in candidates:
        if rel not in refs:
            refs.append(rel)
    for rel in optional:
        if rel in refs or rel.startswith(prefix):
            continue
        if safe_path(run_dir, rel).is_file():
            refs.append(rel)

    hashes: dict[str, str] = {}
    for rel in refs:
        src = safe_path(run_dir, rel)
        require(src.is_file(), f"missing file for approval snapshot: {rel}")
        dest_rel = snapshot_ref(review_round, rel)
        dest = safe_path(run_dir, dest_rel)
        dest.parent.mkdir(parents=True, exist_ok=True)
        content = src.read_bytes()
        publish_bytes(dest, content)
        hashes[dest_rel] = file_hash(dest)

    snapshot = {
        "schemaVersion": 1,
        "dir": snap_dir,
        "casesRef": snapshot_ref(review_round, CASES),
        "reviewRef": snapshot_ref(review_round, review_rel),
        "hashes": hashes,
    }
    if snapshot_ref(review_round, design_rel) in hashes:
        snapshot["designReceiptRef"] = snapshot_ref(review_round, design_rel)
    if snapshot_ref(review_round, receipt_ref) in hashes:
        snapshot["caseReviewReceiptRef"] = snapshot_ref(review_round, receipt_ref)
    if case_review_ev_rel and snapshot_ref(review_round, case_review_ev_rel) in hashes:
        snapshot["caseReviewEvidenceRef"] = snapshot_ref(review_round, case_review_ev_rel)
    return snapshot


def verify_approval_snapshot(run_dir: Path, gate: dict) -> list[str]:
    """Verify frozen snapshot files under cases/review/<round>/snapshot/ against recorded hashes."""
    snapshot = gate.get("snapshot")
    if snapshot is None:
        return []
    if not isinstance(snapshot, dict) or snapshot.get("schemaVersion") != 1:
        return ["invalid approval snapshot schema"]
    snap_dir = snapshot.get("dir")
    cases_ref = snapshot.get("casesRef")
    review_ref = snapshot.get("reviewRef")
    hashes = snapshot.get("hashes")
    if not (
        isinstance(snap_dir, str)
        and snap_dir
        and isinstance(cases_ref, str)
        and isinstance(review_ref, str)
        and isinstance(hashes, dict)
        and hashes
    ):
        return ["incomplete approval snapshot metadata"]

    gaps: list[str] = []
    required_refs = [cases_ref, review_ref]
    for opt_key in ("designReceiptRef", "caseReviewReceiptRef", "caseReviewEvidenceRef"):
        val = snapshot.get(opt_key)
        if val is not None:
            if not isinstance(val, str) or not val:
                gaps.append(f"invalid approval snapshot {opt_key}")
            else:
                required_refs.append(val)
    for req_ref in required_refs:
        if req_ref not in hashes:
            gaps.append(f"approval snapshot missing hash entry: {req_ref}")

    prefix = snap_dir.rstrip("/") + "/"
    for rel, expected in hashes.items():
        if not isinstance(rel, str) or not rel.startswith(prefix) or not HEX64.fullmatch(str(expected or "")):
            gaps.append(f"invalid approval snapshot entry: {rel}")
            continue
        try:
            path = safe_path(run_dir, rel)
        except ValueError as exc:
            gaps.append(f"invalid approval snapshot path: {rel} ({exc})")
            continue
        if not path.is_file():
            gaps.append(f"missing approved snapshot: {rel}")
        elif file_hash(path) != expected:
            gaps.append(f"changed approved snapshot: {rel}")

    art_hashes = gate.get("artifactHashes") or {}
    if CASES in art_hashes and cases_ref in hashes and hashes[cases_ref] != art_hashes[CASES]:
        gaps.append(f"approval snapshot cases hash mismatch: {cases_ref}")
    orig_review_rel = review_ref[len(prefix):] if review_ref.startswith(prefix) else None
    if orig_review_rel and orig_review_rel in art_hashes and review_ref in hashes:
        if hashes[review_ref] != art_hashes[orig_review_rel]:
            gaps.append(f"approval snapshot review hash mismatch: {review_ref}")
    return gaps


def diff_case_docs(parent_doc: dict, current_doc: dict) -> dict:
    """Compare two validated cases.json documents and return changed cases and affected rules."""
    parent_hash = source_digest(parent_doc)
    current_hash = source_digest(current_doc)

    parent_cases = {c["id"]: c for c in parent_doc.get("cases") or []}
    current_cases = {c["id"]: c for c in current_doc.get("cases") or []}
    parent_order = [c["id"] for c in parent_doc.get("cases") or []]
    current_order = [c["id"] for c in current_doc.get("cases") or []]

    added_cases = []
    removed_cases = []
    modified_cases = []
    unchanged_ids = []
    affected_rule_ids: set[str] = set()

    for case in current_doc.get("cases") or []:
        cid = case["id"]
        if cid not in parent_cases:
            added_cases.append({
                "caseId": cid,
                "title": case["title"],
                "group": case["group"],
                "rules": list(case.get("rules") or []),
            })
            affected_rule_ids.update(case.get("rules") or [])
            continue
        old = parent_cases[cid]
        if old == case:
            unchanged_ids.append(cid)
            continue
        changed_fields = []
        before_fields = {}
        after_fields = {}
        all_keys = list(CASE_COMPARE_FIELDS) + sorted(
            (set(old) | set(case)) - set(CASE_COMPARE_FIELDS) - {"id"}
        )
        for field in all_keys:
            if old.get(field) != case.get(field):
                changed_fields.append(field)
                before_fields[field] = old.get(field)
                after_fields[field] = case.get(field)
        case_rules = sorted(set(old.get("rules") or []) | set(case.get("rules") or []))
        modified_cases.append({
            "caseId": cid,
            "title": case["title"],
            "changedFields": changed_fields,
            "rules": case_rules,
            "before": before_fields,
            "after": after_fields,
        })
        affected_rule_ids.update(case_rules)

    for case in parent_doc.get("cases") or []:
        cid = case["id"]
        if cid not in current_cases:
            removed_cases.append({
                "caseId": cid,
                "title": case["title"],
                "group": case["group"],
                "rules": list(case.get("rules") or []),
            })
            affected_rule_ids.update(case.get("rules") or [])

    parent_rules = {r["id"]: r for r in parent_doc.get("rules") or []}
    current_rules = {r["id"]: r for r in current_doc.get("rules") or []}
    added_rules = [r for r in current_doc.get("rules") or [] if r["id"] not in parent_rules]
    removed_rules = [r for r in parent_doc.get("rules") or [] if r["id"] not in current_rules]
    modified_rules = [
        {"id": r["id"], "before": parent_rules[r["id"]], "after": r}
        for r in current_doc.get("rules") or []
        if r["id"] in parent_rules and parent_rules[r["id"]] != r
    ]
    affected_rule_ids.update(r["id"] for r in added_rules)
    affected_rule_ids.update(r["id"] for r in removed_rules)
    affected_rule_ids.update(r["id"] for r in modified_rules)

    parent_oos = {o["rule"]: o for o in parent_doc.get("outOfScope") or []}
    current_oos = {o["rule"]: o for o in current_doc.get("outOfScope") or []}
    for rid in set(parent_oos) | set(current_oos):
        if parent_oos.get(rid) != current_oos.get(rid):
            affected_rule_ids.add(rid)

    ordered_affected = []
    seen_rules: set[str] = set()
    for rule in list(current_doc.get("rules") or []) + list(parent_doc.get("rules") or []):
        rid = rule["id"]
        if rid in affected_rule_ids and rid not in seen_rules:
            ordered_affected.append({"id": rid, "ref": rule.get("ref"), "text": rule.get("text")})
            seen_rules.add(rid)

    meta_changed = [k for k in META_FIELDS if parent_doc.get(k) != current_doc.get(k)]
    changed_case_ids = sorted(
        {c["caseId"] for c in added_cases}
        | {c["caseId"] for c in removed_cases}
        | {c["caseId"] for c in modified_cases}
    )

    return {
        "identical": parent_hash == current_hash,
        "parentCasesHash": parent_hash,
        "currentCasesHash": current_hash,
        "totalParentCases": len(parent_cases),
        "totalCurrentCases": len(current_cases),
        "unchangedCaseIds": unchanged_ids,
        "changedCaseIds": changed_case_ids,
        "addedCases": added_cases,
        "removedCases": removed_cases,
        "modifiedCases": modified_cases,
        "orderChanged": parent_order != current_order and not changed_case_ids,
        "addedRules": added_rules,
        "removedRules": removed_rules,
        "modifiedRules": modified_rules,
        "affectedRuleIds": [r["id"] for r in ordered_affected],
        "affectedRules": ordered_affected,
        "questionsChanged": (parent_doc.get("questions") or []) != (current_doc.get("questions") or []),
        "outOfScopeChanged": (parent_doc.get("outOfScope") or []) != (current_doc.get("outOfScope") or []),
        "codeSurveyChanged": (parent_doc.get("codeSurvey") or {}) != (current_doc.get("codeSurvey") or {}),
        "metaChanged": meta_changed,
    }


def safe_sibling_run(run_dir: Path, reused_from: str) -> Path:
    require(isinstance(reused_from, str) and bool(reused_from.strip()), "empty reusedFrom")
    name = reused_from.strip()
    require(
        name not in {".", ".."} and "/" not in name and "\\" not in name and "\x00" not in name,
        f"unsafe reusedFrom run id: {name}",
    )
    runs_root = run_dir.resolve().parent
    sibling = runs_root / name
    require(not sibling.is_symlink(), f"symlink reusedFrom run: {name}")
    resolved = sibling.resolve()
    require(resolved.parent == runs_root, f"reusedFrom escapes runs directory: {name}")
    require(resolved != run_dir.resolve(), f"reusedFrom cannot reference self: {name}")
    require(sibling.is_dir(), f"来源 run 不存在：{name}")
    return resolved


def _verify_parent_case_review(
    parent_dir: Path,
    receipt_ref: str,
    expected_cases_hash: str,
    *,
    snapshot: dict | None = None,
) -> tuple[list[str], str | None, dict | None]:
    try:
        receipt_path = safe_path(parent_dir, receipt_ref)
    except ValueError as exc:
        return [f"来源独立评审回执路径非法：{receipt_ref}（{exc}）"], None, None
    if not receipt_path.is_file():
        return [f"来源 run 缺少独立评审回执：{receipt_ref}"], None, None
    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"来源独立评审回执解析失败：{receipt_ref}（{exc}）"], None, None
    if not isinstance(receipt, dict):
        return [f"来源独立评审回执格式无效：{receipt_ref}"], None, None

    gaps: list[str] = []
    if receipt.get("schemaVersion") != 1:
        gaps.append(f"{receipt_ref}: schemaVersion 必须为 1")
    if receipt.get("role") != "case_review":
        gaps.append(f"{receipt_ref}: role 必须为 case_review")
    if receipt.get("status") != "completed":
        gaps.append(f"{receipt_ref}: status 必须为 completed")
    if receipt.get("casesHashAfterReview") != expected_cases_hash:
        gaps.append(f"{receipt_ref}: casesHashAfterReview 与已批准用例不一致")

    if receipt.get("mode") == "import_unchanged":
        if not HEX64.fullmatch(str(receipt.get("importBaselineHash") or "")):
            gaps.append(f"{receipt_ref}: 原样接入回执缺少 importBaselineHash")
    elif receipt.get("mode") == "reused":
        if not str(receipt.get("reusedFrom") or "").strip():
            gaps.append(f"{receipt_ref}: 复用型评审回执缺少 reusedFrom")
        if not HEX64.fullmatch(str(receipt.get("parentCaseReviewReceiptHash") or "")):
            gaps.append(f"{receipt_ref}: 复用型评审回执缺少 parentCaseReviewReceiptHash")
    else:
        agent_id = str(receipt.get("agentId") or "").strip()
        if not agent_id or agent_id.lower() in {"self", "main", "parent"}:
            gaps.append(f"{receipt_ref}: agentId 必须记录独立评审子代理标识")
        if receipt.get("isolated") is not True or receipt.get("forkTurns") not in (None, "none"):
            gaps.append(f"{receipt_ref}: 独立评审须以 isolated=true 且 forkTurns=none 启动")
        if not HEX64.fullmatch(str(receipt.get("casesHashBeforeReview") or "")):
            gaps.append(f"{receipt_ref}: casesHashBeforeReview 无效")
        disp = receipt.get("disposition")
        has_disp = (isinstance(disp, str) and bool(disp.strip())) or (isinstance(disp, (list, dict)) and bool(disp))
        if not has_disp:
            gaps.append(f"{receipt_ref}: disposition 不能为空")
        ev_ref = receipt.get("evidenceRef")
        if not isinstance(ev_ref, str) or not ev_ref.strip():
            gaps.append(f"{receipt_ref}: 缺少 evidenceRef")
        else:
            ev_candidate = (snapshot or {}).get("caseReviewEvidenceRef")
            target_ref = ev_candidate if ev_candidate else ev_ref.strip()
            try:
                ev_path = safe_path(parent_dir, target_ref)
            except ValueError as exc:
                gaps.append(f"{receipt_ref}: evidenceRef 非法（{exc}）")
            else:
                if not ev_path.is_file() or not ev_path.read_text(encoding="utf-8", errors="ignore").strip():
                    gaps.append(f"{receipt_ref}: 评审意见文件缺失或为空 {target_ref}")
                elif receipt.get("evidenceHash") != file_hash(ev_path):
                    gaps.append(f"{receipt_ref}: evidenceHash 与 {target_ref} 当前内容不一致")

    return gaps, file_hash(receipt_path), receipt


def _try_load_json_doc(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) and isinstance(data.get("cases"), list) else None
    except (OSError, ValueError):
        return None


def verify_parent_approval(parent_dir: Path, _seen: set[Path] | None = None) -> dict:
    """Verify a historical run's approval record, frozen snapshot (or legacy artifacts) and case-review receipt."""
    receipt_ref = run_layout.rel(parent_dir, "caseReviewReceipt")
    seen = set(_seen or set())
    resolved = parent_dir.resolve()
    run_label = parent_dir.name
    if resolved in seen:
        return {"valid": False, "runId": run_label, "gaps": [f"reusedFrom 存在循环引用：{run_label}"]}
    seen.add(resolved)

    def fail(gaps: list[str], *, manifest=None, diag_doc=None, snapshot_diff=None) -> dict:
        result = {
            "valid": False,
            "runId": (manifest or {}).get("runId") or run_label,
            "gaps": gaps,
            "manifest": manifest,
            "doc": None,
            "diagnosticDoc": diag_doc,
        }
        if snapshot_diff is not None:
            result["snapshotVsWorkingDiff"] = snapshot_diff
        return result

    try:
        manifest = _read_json_safe(safe_path(resolved, "manifest.json"))
    except ValueError as exc:
        return fail([f"来源 run {run_label} manifest.json 无效：{exc}"])
    if not isinstance(manifest, dict):
        return fail([f"来源 run {run_label} 缺少 manifest.json"])

    run_id = str(manifest.get("runId") or run_label)
    config_path = run_layout.path(resolved, "config")
    config_name = config_path.name
    if not config_path.is_file():
        return fail([f"来源 run {run_id} 缺少 {config_name}"], manifest=manifest)
    try:
        config = _read_json_safe(config_path)
    except ValueError as exc:
        return fail([f"来源 run {run_id} {config_name} 无效：{exc}"], manifest=manifest)
    if not isinstance(config, dict) or config.get("runId") != run_id:
        return fail([f"来源 run {run_id} {config_name} runId 不一致"], manifest=manifest)
    if manifest.get("runConfigHash") != file_hash(config_path):
        return fail([f"来源 run {run_id} 冻结配置哈希与 {config_name} 不一致"], manifest=manifest)

    gate = (manifest.get("gates") or {}).get("humanCaseReview") or {}
    status = gate.get("status")
    if status != "PASSED":
        return fail([f"来源 run {run_id} 未通过人工用例评审（status={status or 'MISSING'}）"], manifest=manifest)

    meta_gaps: list[str] = []
    for key in ("runId", "baselineHash", "inputHash"):
        if not manifest.get(key) or gate.get(key) != manifest.get(key):
            meta_gaps.append(f"来源 run {run_id} 审批记录 {key} 缺失或不一致")
    for key in ("reviewer", "reviewedAt", "approvalRef", "approvalHash"):
        if not gate.get(key):
            meta_gaps.append(f"来源 run {run_id} 审批记录缺少 {key}")
    hashes = gate.get("artifactHashes")
    if not isinstance(hashes, dict) or not hashes:
        meta_gaps.append(f"来源 run {run_id} 审批记录缺少 artifactHashes")
    if meta_gaps:
        return fail(meta_gaps, manifest=manifest, diag_doc=_try_load_json_doc(resolved / CASES))

    snapshot = gate.get("snapshot")
    has_snapshot = snapshot is not None
    diag_working = _try_load_json_doc(resolved / CASES)

    if has_snapshot:
        snap_gaps = verify_approval_snapshot(resolved, gate)
        if snap_gaps:
            snapshot_diff = None
            snap_cases_ref = snapshot.get("casesRef") if isinstance(snapshot, dict) else None
            diag_snap = None
            if isinstance(snap_cases_ref, str):
                try:
                    diag_snap = _try_load_json_doc(safe_path(resolved, snap_cases_ref))
                except ValueError:
                    diag_snap = None
            if diag_snap is not None and diag_working is not None:
                try:
                    cand = diff_case_docs(diag_working, diag_snap)
                    if not cand["identical"]:
                        snapshot_diff = cand
                except (KeyError, TypeError, ValueError):
                    snapshot_diff = None
            return fail(
                [f"来源 run {run_id} {g}" for g in snap_gaps],
                manifest=manifest,
                diag_doc=diag_snap or diag_working,
                snapshot_diff=snapshot_diff,
            )
        approved_cases_ref = snapshot["casesRef"]
        approved_review_ref = snapshot["reviewRef"]
        case_review_ref = snapshot.get("caseReviewReceiptRef") or receipt_ref
    else:
        art_gaps: list[str] = []
        for rel, expected in hashes.items():
            try:
                path = safe_path(resolved, rel)
            except ValueError as exc:
                art_gaps.append(f"来源 run {run_id} 审批文件路径非法：{rel}（{exc}）")
                continue
            if not path.is_file():
                art_gaps.append(f"来源 run {run_id} 缺少审批原件：{rel}")
            elif file_hash(path) != expected:
                art_gaps.append(f"来源 run {run_id} 审批原件已变更：{rel}（与审批哈希不一致，无法还原当时批准内容）")
        if art_gaps:
            return fail(art_gaps, manifest=manifest, diag_doc=diag_working)
        approved_cases_ref = CASES
        approved_review_ref = next((k for k in hashes if k != CASES), None)
        case_review_ref = receipt_ref

    approved_cases_path = safe_path(resolved, approved_cases_ref)
    try:
        parent_doc = load_cases_file(approved_cases_path, approved_cases_ref)
        parent_cases = execution_cases(parent_doc)
    except (OSError, ValueError) as exc:
        return fail([f"来源 run {run_id} 已批准用例不可读或未通过 lint：{exc}"], manifest=manifest)

    if digest(parent_cases) != manifest["baselineHash"]:
        return fail([f"来源 run {run_id} 已批准用例 baselineHash 校验失败"], manifest=manifest, diag_doc=parent_doc)

    parent_source = manifest.get("source") or {}
    if not parent_source.get("prdHash") or not parent_source.get("revision"):
        return fail([f"来源 run {run_id} 缺少 manifest.source.prdHash/revision"], manifest=manifest, diag_doc=parent_doc)
    if manifest["inputHash"] != expected_input_hash(manifest, matrix_deferred=bool(gate.get("matrixDeferred"))):
        return fail([f"来源 run {run_id} manifest.source 或矩阵与审批 inputHash 不一致"], manifest=manifest, diag_doc=parent_doc)

    expected_review_arts = review_artifacts(resolved, parent_doc)
    if not set(expected_review_arts) <= hashes.keys():
        return fail([f"来源 run {run_id} 审批 artifactHashes 缺少用例或评审文件"], manifest=manifest, diag_doc=parent_doc)
    if not has_snapshot:
        approved_review_ref = expected_review_arts[1]

    if has_snapshot and snapshot.get("designReceiptRef"):
        try:
            design_receipt = _read_json_safe(safe_path(resolved, snapshot["designReceiptRef"]))
        except ValueError as exc:
            return fail([f"来源 run {run_id} 设计门禁快照无效：{exc}"], manifest=manifest, diag_doc=parent_doc)
        if not isinstance(design_receipt, dict) or design_receipt.get("status") != "PASSED" or design_receipt.get("runId") != run_id:
            return fail([f"来源 run {run_id} 设计门禁快照未通过或 runId 不一致"], manifest=manifest, diag_doc=parent_doc)

    approval_mode = gate.get("approvalMode", "direct")
    if approval_mode not in ("direct", "reused"):
        return fail([f"来源 run {run_id} 未知 approvalMode：{approval_mode}"], manifest=manifest, diag_doc=parent_doc)
    decision = REUSE_DECISION if approval_mode == "reused" else APPROVE_DECISION
    reuse_meta = extract_reuse_meta(gate)

    try:
        case_ids = sorted(unique([c["caseId"] for c in parent_cases], "review case IDs"))
        expected_scope = approval_scope(
            manifest,
            hashes,
            case_ids,
            matrix_deferred=bool(gate.get("matrixDeferred")),
            snapshot=snapshot,
            reuse_meta=reuse_meta,
        )
        evidence = human_evidence(resolved, gate["approvalRef"], gate["approvalHash"], decision, expected_scope)
        require(
            gate["reviewer"] == evidence["actor"] and gate["reviewedAt"] == evidence["recordedAt"],
            "review identity/time mismatch",
        )
        imported = manifest.get("reviewImport")
        if imported is not None:
            refs = imported.get("artifactRefs")
            require(isinstance(refs, list) and refs and set(refs) <= hashes.keys(), "review import artifacts are not approved")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return fail([f"来源 run {run_id} 审批回执核验失败：{exc}"], manifest=manifest, diag_doc=parent_doc)

    approved_cases_hash = file_hash(approved_cases_path)
    approved_cases_digest = source_digest(parent_doc)
    review_gaps, cr_hash, cr_receipt = _verify_parent_case_review(
        resolved, case_review_ref, approved_cases_hash, snapshot=snapshot if has_snapshot else None
    )
    if review_gaps:
        return fail([f"来源 run {run_id} {g}" for g in review_gaps], manifest=manifest, diag_doc=parent_doc)

    matrix_deferred = bool(gate.get("matrixDeferred"))
    if approval_mode == "reused":
        grandparent_name = gate.get("reusedFrom")
        try:
            gp_dir = safe_sibling_run(resolved, grandparent_name)
        except ValueError as exc:
            return fail([f"来源 run {run_id} 上游引用无效：{exc}"], manifest=manifest, diag_doc=parent_doc)
        gp = verify_parent_approval(gp_dir, seen)
        if not gp["valid"]:
            return fail([f"来源 run {run_id} 上游审批核验失败：" + "; ".join(gp["gaps"])], manifest=manifest, diag_doc=parent_doc)
        gp_manifest = gp["manifest"]
        gp_source = gp_manifest.get("source") or {}
        cur_source = manifest.get("source") or {}
        chain_gaps: list[str] = []
        if cur_source.get("reusedFrom") != grandparent_name:
            chain_gaps.append("manifest.source.reusedFrom 与审批记录不一致")
        if manifest.get("projectId") != gp_manifest.get("projectId"):
            chain_gaps.append("projectId 与上游不一致")
        if cur_source.get("prdHash") != gp_source.get("prdHash"):
            chain_gaps.append("prdHash 与上游不一致")
        if cur_source.get("revision") != gp_source.get("revision"):
            chain_gaps.append("revision 与上游不一致")
        if gate.get("parentApprovalHash") != gp["approvalHash"]:
            chain_gaps.append("parentApprovalHash 与上游不一致")
        if gate.get("parentCasesHash") != gp["approvedCasesSourceDigest"] or gp["approvedCasesSourceDigest"] != approved_cases_digest:
            chain_gaps.append("用例内容与上游已批准版本不一致")
        if gate.get("rootApproval") != gp["rootApproval"]:
            chain_gaps.append("rootApproval 与上游不一致")
        if not (cr_receipt and cr_receipt.get("mode") == "reused"):
            chain_gaps.append("沿用审批缺少复用型独立评审回执")
        else:
            if cr_receipt.get("reusedFrom") != grandparent_name:
                chain_gaps.append("复用型独立评审回执 reusedFrom 与上游不一致")
            if cr_receipt.get("parentApprovalHash") != gp["approvalHash"]:
                chain_gaps.append("复用型独立评审回执 parentApprovalHash 与上游不一致")
            if cr_receipt.get("parentCasesHash") != gp["approvedCasesSourceDigest"]:
                chain_gaps.append("复用型独立评审回执 parentCasesHash 与上游不一致")
            if cr_receipt.get("parentCaseReviewReceiptHash") != gp["caseReviewReceiptHash"]:
                chain_gaps.append("复用型独立评审回执与上游不一致")
        if not gp["matrixDeferred"]:
            cur_matrix = manifest.get("requiredMatrix")
            if matrix_deferred or not isinstance(cur_matrix, list) or not cur_matrix:
                chain_gaps.append("上游审批已限定 requiredMatrix，中间节点不能延迟或省略矩阵")
            else:
                added = [m for m in cur_matrix if m not in set(gp["approvedMatrix"] or [])]
                if added and not (
                    gate.get("scopeExpansionConfirmed") is True
                    and gate.get("parentRequiredMatrix") == gp["approvedMatrix"]
                    and gate.get("addedMatrix") == added
                ):
                    chain_gaps.append("中间节点扩大了上游矩阵范围但缺少有效平台扩展确认")
        if chain_gaps:
            return fail([f"来源 run {run_id} 沿用链核验失败：" + "；".join(chain_gaps)], manifest=manifest, diag_doc=parent_doc)
        root_approval = gp["rootApproval"]
    else:
        if cr_receipt and cr_receipt.get("mode") == "reused":
            return fail([f"来源 run {run_id} 直接审批却关联复用型独立评审回执"], manifest=manifest, diag_doc=parent_doc)
        root_approval = {
            "runId": run_id,
            "reviewer": gate["reviewer"],
            "reviewedAt": gate["reviewedAt"],
            "approvalRef": gate["approvalRef"],
            "approvalHash": gate["approvalHash"],
        }

    approved_matrix = None if matrix_deferred else list(manifest.get("requiredMatrix") or [])
    return {
        "valid": True,
        "runId": run_id,
        "gaps": [],
        "manifest": manifest,
        "gate": gate,
        "doc": parent_doc,
        "caseFormat": case_format(resolved),
        "approvedCasesRef": approved_cases_ref,
        "approvedCasesHash": approved_cases_hash,
        "approvedCasesSourceDigest": approved_cases_digest,
        "approvedReviewRef": approved_review_ref,
        "caseReviewReceiptRef": case_review_ref,
        "caseReviewReceiptHash": cr_hash,
        "approvalRef": gate["approvalRef"],
        "approvalHash": gate["approvalHash"],
        "approvedMatrix": approved_matrix,
        "matrixDeferred": matrix_deferred,
        "rootApproval": root_approval,
        "hasSnapshot": has_snapshot,
    }


def evaluate_reuse(run_dir: Path, manifest: dict | None = None, current_doc: dict | None = None) -> dict:
    """Evaluate whether a run declaring source.reusedFrom can inherit approval, needs delta review, or is invalid."""
    resolved = run_dir.resolve()
    if manifest is None:
        manifest = _read_json_safe(resolved / "manifest.json")
    if not isinstance(manifest, dict):
        return {"status": "NOT_REUSED"}

    source = manifest.get("source") or {}
    reused_from = str(source.get("reusedFrom") or "").strip()
    if not reused_from:
        return {"status": "NOT_REUSED"}

    try:
        parent_dir = safe_sibling_run(resolved, reused_from)
    except ValueError as exc:
        return {"status": "INVALID_SOURCE", "reusedFrom": reused_from, "gaps": [str(exc)]}

    parent = verify_parent_approval(parent_dir)
    gaps: list[str] = []

    parent_manifest = parent.get("manifest") or {}
    parent_source = parent_manifest.get("source") or {}
    if parent_manifest:
        if not manifest.get("projectId") or manifest.get("projectId") != parent_manifest.get("projectId"):
            gaps.append(
                f"projectId 不一致（当前 {manifest.get('projectId')!r}，来源 {parent_manifest.get('projectId')!r}）"
            )
        if not source.get("prdHash") or source.get("prdHash") != parent_source.get("prdHash"):
            gaps.append("PRD 哈希已变化或缺失（source.prdHash 与来源 run 不一致）")
        if not source.get("revision") or source.get("revision") != parent_source.get("revision"):
            gaps.append(
                f"源码/应用基线已变化或缺失（当前 {source.get('revision')!r}，来源 {parent_source.get('revision')!r}）"
            )

    if not parent["valid"]:
        gaps.extend(parent["gaps"])

    cases_path = None
    cases_present = current_doc is not None
    current_load_error = None
    try:
        cases_path = safe_path(resolved, CASES)
        if not cases_present:
            cases_present = cases_path.is_file()
    except ValueError as exc:
        current_load_error = str(exc)
        cases_present = True
    if current_doc is None and cases_path is not None and cases_path.is_file():
        try:
            current_doc = load_cases_file(cases_path, CASES)
        except (OSError, ValueError) as exc:
            current_load_error = str(exc)

    if gaps:
        result: dict = {
            "status": "INVALID_SOURCE",
            "reusedFrom": reused_from,
            "casesPresent": cases_present,
            "gaps": gaps,
        }
        diag_parent_doc = parent.get("diagnosticDoc") or parent.get("doc")
        diag_cur_doc = current_doc or (_try_load_json_doc(cases_path) if cases_path is not None else None)
        if diag_parent_doc is not None and diag_cur_doc is not None:
            try:
                result["unverifiedDiff"] = diff_case_docs(diag_parent_doc, diag_cur_doc)
            except (KeyError, TypeError, ValueError):
                pass
        if parent.get("snapshotVsWorkingDiff") is not None:
            result["snapshotVsWorkingDiff"] = parent["snapshotVsWorkingDiff"]
        return result

    if current_load_error is not None:
        return {
            "status": "INVALID_SOURCE",
            "reusedFrom": reused_from,
            "casesPresent": True,
            "gaps": [f"当前 {current_load_error}"],
        }

    child_fmt = case_format(resolved)
    format_conversion = child_fmt != parent["caseFormat"]

    if current_doc is None:
        diff = diff_case_docs(parent["doc"], parent["doc"])
    else:
        diff = diff_case_docs(parent["doc"], current_doc)

    child_matrix = manifest.get("requiredMatrix")
    parent_matrix = parent["approvedMatrix"]
    matrix_deferred = parent["matrixDeferred"]
    if child_matrix is not None:
        if not isinstance(child_matrix, list) or not child_matrix or not all(isinstance(m, str) and m for m in child_matrix):
            return {
                "status": "INVALID_SOURCE",
                "reusedFrom": reused_from,
                "casesPresent": cases_present,
                "gaps": ["当前 manifest.requiredMatrix 无效"],
            }
        if len(child_matrix) != len(set(child_matrix)):
            return {
                "status": "INVALID_SOURCE",
                "reusedFrom": reused_from,
                "casesPresent": cases_present,
                "gaps": ["当前 manifest.requiredMatrix 存在重复项"],
            }

    missing_matrix = False
    if not matrix_deferred:
        if child_matrix is None:
            missing_matrix = True
            added_matrix = []
            scope_covered = False
        else:
            added_matrix = [m for m in child_matrix if m not in set(parent_matrix or [])]
            scope_covered = not added_matrix
    else:
        added_matrix = []
        scope_covered = True

    if not diff["identical"]:
        status = "DELTA_REVIEW_REQUIRED"
    elif scope_covered:
        status = "REUSABLE_EXACT"
    else:
        status = "REUSABLE_SCOPE_EXPANSION"

    scope_gaps = (
        [
            f"来源 run {reused_from} 原审批限定了 requiredMatrix {parent_matrix}，"
            "请先在本 run 的 manifest.requiredMatrix 声明本次平台矩阵再核验适用范围"
        ]
        if missing_matrix
        else []
    )

    return {
        "status": status,
        "reusedFrom": reused_from,
        "casesPresent": cases_present,
        "parentDir": str(parent_dir),
        "parent": parent,
        "scopeCovered": scope_covered,
        "missingMatrix": missing_matrix,
        "parentMatrix": parent_matrix,
        "matrixDeferred": matrix_deferred,
        "addedMatrix": added_matrix,
        "formatConversion": format_conversion,
        "parentCaseFormat": parent["caseFormat"],
        "currentCaseFormat": child_fmt,
        "rootApproval": parent["rootApproval"],
        "diff": diff,
        "gaps": scope_gaps,
    }


def verify_reused_case_review_receipt(run_dir: Path, manifest: dict | None, receipt: dict) -> list[str]:
    """Verify an inherited case-review-receipt.json (mode='reused') against the parent run."""
    receipt_ref = run_layout.rel(run_dir, "caseReviewReceipt")
    gaps: list[str] = []
    if receipt.get("schemaVersion") != 1:
        gaps.append(f"{receipt_ref}: schemaVersion 必须为 1")
    if receipt.get("role") != "case_review":
        gaps.append(f"{receipt_ref}: role 必须为 case_review")
    if receipt.get("status") != "completed":
        gaps.append(f"{receipt_ref}: status 必须为 completed")

    cases_path = safe_path(run_dir, CASES)
    after = str(receipt.get("casesHashAfterReview") or "")
    if not HEX64.fullmatch(after):
        gaps.append(f"{receipt_ref}: casesHashAfterReview 须为当前 cases.json 的 SHA-256")
    elif cases_path.is_file() and after != file_hash(cases_path):
        gaps.append(f"{receipt_ref}: casesHashAfterReview 与当前 cases/cases.json 不一致")

    info = evaluate_reuse(run_dir, manifest)
    if info["status"] == "NOT_REUSED":
        gaps.append(f"{receipt_ref}: mode=reused 需要 manifest.source.reusedFrom 指向已批准来源 run")
        return gaps
    if info["status"] == "INVALID_SOURCE":
        gaps.extend(f"{receipt_ref}: 无法沿用来源评审：{g}" for g in info["gaps"])
        return gaps
    if info["status"] == "DELTA_REVIEW_REQUIRED":
        changed = "、".join(info["diff"]["changedCaseIds"]) or "非用例字段"
        rules = "、".join(info["diff"]["affectedRuleIds"]) or "无"
        gaps.append(
            f"{receipt_ref}: 用例与来源已批准版本存在差异（变更：{changed}；受影响规则：{rules}），"
            "须对差异执行独立评审，不能沿用历史评审回执"
        )
        return gaps

    parent = info["parent"]
    if receipt.get("reusedFrom") != info["reusedFrom"]:
        gaps.append(f"{receipt_ref}: reusedFrom 与 manifest.source.reusedFrom 不一致")
    if receipt.get("parentApprovalHash") != parent["approvalHash"]:
        gaps.append(f"{receipt_ref}: parentApprovalHash 与来源 run 不一致")
    if receipt.get("parentCaseReviewReceiptHash") != parent["caseReviewReceiptHash"]:
        gaps.append(f"{receipt_ref}: parentCaseReviewReceiptHash 与来源 run 不一致")
    if receipt.get("parentCasesHash") != parent["approvedCasesSourceDigest"]:
        gaps.append(f"{receipt_ref}: parentCasesHash 与来源已批准用例不一致")
    return gaps


def import_diff(run_dir: Path, current_doc: dict) -> tuple[str, dict] | None:
    """外部接入的原样转换稿哈希及其与当前用例的差异；没有转换稿时返回 None。"""
    path = safe_path(run_dir, IMPORT_BASELINE)
    if not path.is_file():
        return None
    return file_hash(path), diff_case_docs(load_cases_file(path, IMPORT_BASELINE), current_doc)


def import_unchanged(diff: dict) -> bool:
    return not diff["changedCaseIds"] and not diff["affectedRuleIds"]


def verify_import_unchanged_receipt(run_dir: Path, receipt: dict) -> list[str]:
    """原样接入免评审回执只在当前用例与转换稿的用例、规则都一致时有效。"""
    receipt_ref = run_layout.rel(run_dir, "caseReviewReceipt")
    cases_path = safe_path(run_dir, CASES)
    try:
        found = import_diff(run_dir, load_cases_file(cases_path, CASES))
    except (OSError, ValueError) as exc:
        return [f"{receipt_ref}: 无法比对原样转换稿（{exc}）"]
    if found is None:
        return [f"{receipt_ref}: mode=import_unchanged 需要 {IMPORT_BASELINE}"]
    baseline_hash, diff = found
    gaps = []
    if receipt.get("importBaselineHash") != baseline_hash:
        gaps.append(f"{receipt_ref}: importBaselineHash 与 {IMPORT_BASELINE} 不一致")
    if receipt.get("casesHashAfterReview") != file_hash(cases_path):
        gaps.append(f"{receipt_ref}: casesHashAfterReview 与当前 cases/cases.json 不一致")
    if not import_unchanged(diff):
        changed = "、".join(diff["changedCaseIds"]) or "无"
        rules = "、".join(diff["affectedRuleIds"]) or "无"
        gaps.append(f"{receipt_ref}: 用例已偏离原样转换稿（变更用例 {changed}，受影响规则 {rules}），"
                    "须重新运行 dispatch.py case_review 对改动做独立评审")
    return gaps


def public_reuse_report(info: dict) -> dict:
    """Strip bulky parent doc/manifest payloads for concise CLI JSON output."""
    out = {k: v for k, v in info.items() if k not in ("parent", "parentDir")}
    parent = info.get("parent")
    if isinstance(parent, dict):
        out["parentSummary"] = {
            "runId": parent["runId"],
            "hasSnapshot": parent["hasSnapshot"],
            "approvalRef": parent["approvalRef"],
            "approvalHash": parent["approvalHash"],
            "approvedCasesRef": parent["approvedCasesRef"],
            "caseReviewReceiptRef": parent["caseReviewReceiptRef"],
        }
    return out
