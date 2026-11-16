#!/usr/bin/env python3
"""Materialize unresolved evidence paths as reviewable pending items."""
from __future__ import annotations
import argparse, json
from pathlib import Path

UNRESOLVED = {"partial", "unknown", "needs_confirmation", "mismatch"}

def read(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []

def main():
    p = argparse.ArgumentParser(); p.add_argument("run", type=Path); p.add_argument("--out", type=Path)
    a = p.parse_args(); cases = a.run / "cases"; out = a.out or cases / "pending-evidence.json"
    scope = read(cases / "evidence-scope.json"); items = []
    for name, kind in (("frontend-evidence.json", "frontend"), ("backend-evidence.json", "backend"), ("path-matrix.json", "path")):
        data = read(cases / name)
        if isinstance(data, dict): data = data.get("items", data.get("paths", data.get("entries", [])))
        for row in data if isinstance(data, list) else []:
            if not isinstance(row, dict) or row.get("status") not in UNRESOLVED: continue
            items.append({"scenarioId": row.get("scenarioId") or row.get("scenarioIds", [None])[0], "evidenceType": kind, "status": row.get("status"), "reason": row.get("reason") or f"{kind} evidence is {row.get('status')}", "evidenceRefs": [x for x in [row.get("pageRef"), row.get("handlerRef"), row.get("apiRef"), row.get("controllerRef"), row.get("serviceRef"), row.get("observableRef")] if x]})
    out.parent.mkdir(parents=True, exist_ok=True); out.write_text(json.dumps(items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status":"PASSED", "pending":len(items), "out":str(out)}, ensure_ascii=False))

if __name__ == "__main__": raise SystemExit(main())
