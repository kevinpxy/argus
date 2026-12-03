#!/usr/bin/env python3
"""Reconcile the IDs a UI list showed with the IDs the API returned for the same parameters.

Usage: python3 compare.py <ui.json> <api.json> --mapping <mapping.json> [--no-order] [--out <report.json>]
mapping.json: {"ui": {"items": "<dotted path to list>", "key": "<id field>"}, "api": {...}}; "items" may be
omitted when the file itself is the list. Exit 0 = MATCH, 1 = MISMATCH.
"""
import argparse
import json
from pathlib import Path


def extract(payload, mapping):
    items = payload
    for part in filter(None, mapping.get("items", "").split(".")):
        if not isinstance(items, dict) or part not in items:
            raise ValueError(f"path {mapping['items']} not found in payload")
        items = items[part]
    return [str(item[mapping["key"]]) for item in items]


def duplicates(ids):
    seen, repeated = set(), []
    for value in ids:
        if value in seen and value not in repeated:
            repeated.append(value)
        seen.add(value)
    return repeated


def reconcile(ui_ids, api_ids, check_order=True):
    ui_set, api_set = set(ui_ids), set(api_ids)
    report = {"uiCount": len(ui_ids), "apiCount": len(api_ids),
              "missingInUi": [i for i in dict.fromkeys(api_ids) if i not in ui_set],
              "extraInUi": [i for i in dict.fromkeys(ui_ids) if i not in api_set],
              "duplicates": {"ui": duplicates(ui_ids), "api": duplicates(api_ids)}, "orderMismatch": None}
    if check_order:
        common = ui_set & api_set
        ui_order = [i for i in dict.fromkeys(ui_ids) if i in common]
        api_order = [i for i in dict.fromkeys(api_ids) if i in common]
        report["orderMismatch"] = next(({"position": n, "ui": u, "api": a}
                                        for n, (u, a) in enumerate(zip(ui_order, api_order)) if u != a), None)
    differs = (report["uiCount"] != report["apiCount"] or report["missingInUi"] or report["extraInUi"]
               or report["duplicates"]["ui"] or report["duplicates"]["api"] or report["orderMismatch"])
    report["status"] = "MISMATCH" if differs else "MATCH"
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("ui", type=Path)
    parser.add_argument("api", type=Path)
    parser.add_argument("--mapping", type=Path, required=True)
    parser.add_argument("--no-order", action="store_true", help="the API order is not the display order")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    mapping = json.loads(args.mapping.read_text())
    report = reconcile(extract(json.loads(args.ui.read_text()), mapping["ui"]),
                       extract(json.loads(args.api.read_text()), mapping["api"]), not args.no_order)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n")
    print(text)
    return 0 if report["status"] == "MATCH" else 1


if __name__ == "__main__":
    raise SystemExit(main())
