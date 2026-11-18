#!/usr/bin/env python3
"""Merge frontend/backend/path evidence into one fingerprinted bundle.

The bundle is an evidence index, not an impact conclusion. Conflicting facts and
partial/unknown paths are retained so later coverage checks can create targeted
follow-up work instead of silently treating missing evidence as N/A.
"""
from __future__ import annotations
import argparse, hashlib, json
from pathlib import Path

ARTIFACTS = {
    "frontend": "frontend-evidence.json",
    "backend": "backend-evidence.json",
    "pathMatrix": "path-matrix.json",
    "variants": "code-variants.json",
}

def digest_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()

def digest(value) -> str:
    return digest_bytes(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode())

def load(path: Path):
    if not path.is_file():
        return []
    value = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(value, dict):
        for key in ("items", "paths", "entries"):
            if isinstance(value.get(key), list):
                return value[key]
    if not isinstance(value, list):
        raise ValueError(f"{path.name} 必须是数组或包含 items/paths/entries")
    return value

def ref_keys(kind):
    return {
        "frontend": ("apiRef", "handlerRef", "pageRef"),
        "backend": ("controllerRef", "serviceRef"),
        "pathMatrix": ("frontendRefs", "backendRefs"),
        "variants": ("sourceRef",),
    }[kind]

def stable_id(kind, row):
    explicit = row.get("evidenceId") or row.get("pathId")
    if explicit:
        return str(explicit)
    parts = [kind]
    for key in ref_keys(kind):
        value = row.get(key)
        if isinstance(value, list):
            parts.append(";".join(map(str, value)))
        else:
            parts.append(str(value or ""))
    parts.append(str(row.get("api") or row.get("capability") or row.get("value") or ""))
    return "E-" + hashlib.sha256("|".join(parts).encode()).hexdigest()[:20]

def normalize(kind, rows, baseline_sha, input_hash, source_path):
    result = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError(f"{source_path.name} 含非对象证据")
        item = dict(row)
        item.setdefault("evidenceId", stable_id(kind, item))
        item.setdefault("kind", kind)
        item.setdefault("status", "unknown")
        item.setdefault("baselineSha", baseline_sha)
        item.setdefault("inputHash", input_hash)
        item.setdefault("sourceHash", digest(item))
        item.setdefault("sourceFile", source_path.name)
        result.append(item)
    return result

def build_bundle(directory: Path, *, baseline_sha="", input_hash=""):
    raw = {kind: load(directory / name) for kind, name in ARTIFACTS.items()}
    calculated_input = input_hash or digest({key: raw[key] for key in ARTIFACTS})
    all_items = {}
    conflicts = []
    sections = {}
    for kind, rows in raw.items():
        normalized = normalize(kind, rows, baseline_sha, calculated_input, directory / ARTIFACTS[kind])
        sections[kind] = normalized
        for row in normalized:
            ident = row["evidenceId"]
            previous = all_items.setdefault(ident, [])
            if row not in previous:
                previous.append(row)
            if len(previous) > 1:
                conflicts.append(ident)
    paths = sections["pathMatrix"]
    unresolved = [row for row in paths if row.get("status") in {"partial", "unknown", "needs_confirmation", "frontend_only", "backend_only"}]
    unresolved += [row for row in sections["backend"] if row.get("status") in {"partial", "unknown", "needs_confirmation"}]
    bundle = {
        "schemaVersion": 1,
        "baselineSha": baseline_sha,
        "inputHash": calculated_input,
        "frontend": sections["frontend"], "backend": sections["backend"],
        "pathMatrix": paths, "variants": sections["variants"],
        "handoffs": [], "unresolved": unresolved,
        "conflicts": sorted(set(conflicts)),
        "sourceFiles": {kind: ARTIFACTS[kind] for kind in ARTIFACTS},
    }
    return bundle


def write_json(path, value):
    content = json.dumps(value, ensure_ascii=False, indent=2) + "\n"
    if not path.is_file() or path.read_text(encoding="utf-8") != content:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def merge(directory: Path, out: Path, *, baseline_sha="", input_hash=""):
    bundle = build_bundle(directory, baseline_sha=baseline_sha, input_hash=input_hash)
    write_json(out, bundle)
    return bundle


def policy_hash():
    directory = Path(__file__).resolve().parent
    return digest({name: digest_bytes((directory / name).read_bytes())
                   for name in ("merge_source_evidence.py", "evidence_check.py")})


def source_hashes(directory):
    return {name: digest_bytes((directory / name).read_bytes()) if (directory / name).is_file() else None
            for name in (*ARTIFACTS.values(), "evidence-scope.json")}


def validate_sources(run):
    from evidence_check import check
    result = check(run, required=True, include_cases=False)
    if result["status"] != "PASSED":
        raise ValueError("evidence freeze blocked: " + "; ".join(result["gaps"]))


def freeze(run: Path, *, baseline_sha="", input_hash=""):
    """Validate raw evidence before generation; unchanged inputs keep bundle bytes."""
    run = Path(run); directory = run / "cases"
    validate_sources(run)
    bundle = merge(directory, directory / "evidence-bundle.json",
                   baseline_sha=baseline_sha, input_hash=input_hash)
    receipt = {"schemaVersion": 1, "status": "PASSED", "sourceHashes": source_hashes(directory),
               "policyHash": policy_hash(), "baselineSha": baseline_sha,
               "inputHash": bundle["inputHash"], "bundleHash": digest(bundle)}
    write_json(directory / "evidence-freeze.json", receipt)
    return bundle


def require_frozen(run: Path, *, baseline_sha=None, input_hash=None):
    """Verify the index against raw facts, never a saved PASSED flag alone."""
    run = Path(run); directory = run / "cases"
    receipt = json.loads((directory / "evidence-freeze.json").read_text(encoding="utf-8"))
    bundle = json.loads((directory / "evidence-bundle.json").read_text(encoding="utf-8"))
    baseline = receipt.get("baselineSha") if baseline_sha is None else baseline_sha
    identity = receipt.get("inputHash") if input_hash is None else input_hash
    expected = build_bundle(directory, baseline_sha=baseline, input_hash=identity)
    wanted = {"schemaVersion": 1, "status": "PASSED", "sourceHashes": source_hashes(directory),
              "policyHash": policy_hash(), "baselineSha": baseline,
              "inputHash": expected["inputHash"], "bundleHash": digest(expected)}
    if receipt != wanted or bundle != expected:
        raise ValueError("stale or tampered evidence freeze; freeze evidence before generation")
    validate_sources(run)
    return bundle

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--baseline-sha", default="")
    parser.add_argument("--input-hash", default="")
    parser.add_argument("--freeze", action="store_true", help="validate and freeze the run cases directory before generation")
    args = parser.parse_args()
    if args.freeze:
        if args.directory.name != "cases" or args.out.resolve() != (args.directory / "evidence-bundle.json").resolve():
            parser.error("--freeze requires RUN/cases and --out RUN/cases/evidence-bundle.json")
        result = freeze(args.directory.parent, baseline_sha=args.baseline_sha, input_hash=args.input_hash)
    else:
        result = merge(args.directory, args.out, baseline_sha=args.baseline_sha, input_hash=args.input_hash)
    print(json.dumps({"status": "PASSED", "evidence": sum(len(result[k]) for k in ("frontend", "backend", "pathMatrix", "variants")), "conflicts": len(result["conflicts"])}, ensure_ascii=False))

if __name__ == "__main__":
    main()
