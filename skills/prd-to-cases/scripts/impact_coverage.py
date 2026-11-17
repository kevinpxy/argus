#!/usr/bin/env python3
"""Check impact matrix coverage against a reusable source evidence bundle."""
from __future__ import annotations
import argparse, json
from pathlib import Path

DIMENSIONS = ("data", "inflight", "lifecycle", "permission", "side_effect", "ordering")
UNKNOWN_STATUSES = {"partial", "unknown", "needs_confirmation", "frontend_only", "backend_only"}

def read(path):
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))

def evidence_ids(bundle):
    ids = set()
    if not isinstance(bundle, dict):
        return ids
    for key in ("frontend", "backend", "pathMatrix", "variants"):
        for row in bundle.get(key) or []:
            if isinstance(row, dict):
                ids.add(row.get("evidenceId"))
                for ref_key in ("apiRef", "handlerRef", "pageRef", "controllerRef", "serviceRef", "sourceRef"):
                    if row.get(ref_key): ids.add(row[ref_key])
                for ref_key in ("frontendRefs", "backendRefs"):
                    ids.update(row.get(ref_key) or [])
    return {item for item in ids if item}

def check(bundle, objects, checks):
    known = evidence_ids(bundle)
    gaps = []
    consumed = set()
    matrix = {}
    for obj in objects:
        oid = obj.get("objectId")
        matrix[oid] = {}
        for dimension in DIMENSIONS:
            rows = [row for row in checks if row.get("objectId") == oid and dimension in (row.get("dimensions") or [row.get("dimension")])]
            matrix[oid][dimension] = [row.get("disposition") for row in rows]
            if not rows:
                gaps.append({"gapId": f"GAP-{oid}-{dimension}", "objectId": oid, "dimension": dimension,
                             "question": f"{oid} 的 {dimension} 维度本轮未核查，是否影响本次需求？"})
            for row in rows:
                ref = row.get("evidenceRef", "")
                refs = [part.strip() for part in ref.split(";")] if isinstance(ref, str) else []
                consumed.update(refs)
                if row.get("disposition") == "not_applicable" and not str(row.get("reason") or "").strip():
                    gaps.append({"gapId": f"INVALID-{row.get('checkId')}", "objectId": oid, "dimension": dimension,
                                 "question": "not_applicable 必须有具体理由"})
    unconsumed = sorted(known - consumed)
    return {"schemaVersion": 1, "status": "BLOCKED" if gaps else "READY",
            "dimensions": list(DIMENSIONS), "matrix": matrix, "gaps": gaps,
            "unconsumedEvidence": unconsumed, "evidenceCount": len(known),
            "consumedEvidenceCount": len(consumed & known)}

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("run", type=Path)
    parser.add_argument("--bundle", type=Path)
    parser.add_argument("--impact", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    bundle = read(args.bundle or args.run / "cases/exploration/evidence-bundle.json") or {}
    impact = read(args.impact or args.run / "cases/impact-analysis.json") or {}
    result = check(bundle, impact.get("objects") or [], impact.get("checks") or [])
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] == "READY" else 2

if __name__ == "__main__":
    raise SystemExit(main())
