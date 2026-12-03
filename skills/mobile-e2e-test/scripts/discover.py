#!/usr/bin/env python3
"""Collect the harness tests with the real pytest runner and write <runDir>/cases/discovered.txt.

Usage: python3 discover.py <runDir> [--python <harness interpreter>]
Exit codes: 0 = written, 2 = BLOCKED (missing/duplicate case markers, placeholder stubs,
fixed time.sleep or page_source polling loops, missing/invalid network-rules.json for
network capabilities, or collection error).
"""
import argparse
import ast
import json
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import netproxy  # noqa: E402


def _find_function(tree, qualname):
    parts = [p for p in str(qualname).split(".") if p and p != "<locals>"]
    scope = tree.body
    node = None
    for part in parts:
        node = next((n for n in scope if isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                     and n.name == part), None)
        if node is None:
            return None
        scope = node.body
    return node if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else None


def _is_placeholder_stmt(stmt):
    if isinstance(stmt, ast.Pass):
        return True
    if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and stmt.value.value is Ellipsis:
        return True
    if isinstance(stmt, ast.Assert) and isinstance(stmt.test, ast.Constant) and not stmt.test.value:
        return True
    if isinstance(stmt, ast.Raise):
        exc = stmt.exc
        if isinstance(exc, ast.Name) and exc.id == "NotImplementedError":
            return True
        if isinstance(exc, ast.Call) and isinstance(exc.func, ast.Name) and exc.func.id == "NotImplementedError":
            return True
    if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
        func = stmt.value.func
        if isinstance(func, ast.Name) and func.id in ("skip", "xfail", "fail"):
            return True
        if isinstance(func, ast.Attribute) and func.attr in ("skip", "xfail", "fail"):
            return True
    return False


def _is_placeholder_body(func_node):
    stmts = list(func_node.body)
    if stmts and isinstance(stmts[0], ast.Expr) and isinstance(stmts[0].value, ast.Constant) \
            and isinstance(stmts[0].value.value, str):
        stmts = stmts[1:]
    return not stmts or all(_is_placeholder_stmt(stmt) for stmt in stmts)


def _resolve_file_and_qualname(run_dir, row):
    file_path = Path(row["file"]) if row.get("file") else None
    qualname = row.get("qualname")
    if file_path and qualname:
        return file_path, qualname
    ref = row.get("automationRef", "")
    rel_file, _, tail = ref.partition("::")
    if not rel_file or not tail:
        return None, None
    return run_dir / rel_file, tail.replace("::", ".").split("[", 1)[0]


def _check_stubs(run_dir, rows, problems):
    cache = {}
    for row in rows:
        file_path, qualname = _resolve_file_and_qualname(run_dir, row)
        if not file_path or not file_path.is_file() or not qualname:
            continue
        if file_path not in cache:
            try:
                cache[file_path] = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
            except (OSError, SyntaxError):
                cache[file_path] = None
        tree = cache[file_path]
        if tree is None:
            continue
        func = _find_function(tree, qualname)
        if func is not None and _is_placeholder_body(func):
            problems.append(
                f"{row['caseId']} ({row['automationRef']}): placeholder test body; "
                "implement real steps and assertions instead of stubbing on missing runtime capability"
            )


def _reads_page_source(node):
    return any(isinstance(sub, ast.Attribute) and sub.attr == "page_source" for sub in ast.walk(node))


def _check_wait_and_source(run_dir, problems):
    """Block fixed time.sleep() and polling page_source inside loops or wait_until predicates."""
    tests_dir = run_dir / "harness/tests"
    if not tests_dir.is_dir():
        return
    trees = {}
    ps_funcs = {}
    for path in sorted(p for p in tests_dir.rglob("*.py") if "__pycache__" not in p.parts):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except (OSError, SyntaxError):
            continue
        trees[path] = tree
        ps_funcs[path.stem] = {
            node.name for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _reads_page_source(node)
        }

    for path, tree in trees.items():
        rel = path.relative_to(run_dir).as_posix()
        time_mods, sleep_names, mod_aliases, imported_ps = set(), set(), {}, set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    bound = alias.asname or alias.name.split(".")[0]
                    if alias.name == "time":
                        time_mods.add(bound)
                    mod_aliases[bound] = alias.name.split(".")[-1]
            elif isinstance(node, ast.ImportFrom) and node.module:
                mod = node.module.split(".")[-1]
                for alias in node.names:
                    bound = alias.asname or alias.name
                    if node.module == "time" and alias.name == "sleep":
                        sleep_names.add(bound)
                    if alias.name in ps_funcs.get(mod, ()):
                        imported_ps.add(bound)
        local_ps = ps_funcs.get(path.stem, set())
        seen = set()

        def report(lineno, kind, message):
            key = (lineno, kind)
            if key not in seen:
                seen.add(key)
                problems.append(f"{rel}:{lineno}: {message}")

        def is_sleep_call(call):
            func = call.func
            if isinstance(func, ast.Name) and func.id in sleep_names:
                return True
            return isinstance(func, ast.Attribute) and func.attr == "sleep" \
                and isinstance(func.value, ast.Name) and func.value.id in time_mods

        def is_wait_until_call(call):
            func = call.func
            if isinstance(func, ast.Name) and func.id == "wait_until":
                return True
            return isinstance(func, ast.Attribute) and func.attr == "wait_until"

        def is_ps_ref(expr):
            if isinstance(expr, ast.Name) and expr.id in (local_ps | imported_ps):
                return True
            if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name):
                return expr.attr in ps_funcs.get(mod_aliases.get(expr.value.id, ""), ())
            return False

        def walk(node, in_loop=False):
            if isinstance(node, ast.Call):
                if is_sleep_call(node):
                    report(node.lineno, "sleep",
                           "avoid fixed time.sleep(); use mobile_kit.locate / wait_any / wait_gone / wait_until instead")
                if in_loop and is_ps_ref(node.func):
                    report(node.lineno, "page_source",
                           "avoid polling page_source inside loops or wait_until; wait on native locators with "
                           "mobile_kit.locate / wait_any / wait_gone and read page_source at most once on a stable screen")
                if is_wait_until_call(node):
                    pred = node.args[0] if node.args else next(
                        (kw.value for kw in node.keywords if kw.arg == "predicate"), None
                    )
                    if isinstance(pred, ast.Lambda):
                        walk(pred.body, in_loop=True)
                    elif pred is not None and is_ps_ref(pred):
                        report(pred.lineno, "page_source",
                               "avoid polling page_source inside loops or wait_until; wait on native locators with "
                               "mobile_kit.locate / wait_any / wait_gone and read page_source at most once on a stable screen")
                    for arg in node.args[1:]:
                        walk(arg, in_loop=in_loop)
                    for kw in node.keywords:
                        if kw.arg != "predicate":
                            walk(kw.value, in_loop=in_loop)
                    walk(node.func, in_loop=in_loop)
                    return
            elif isinstance(node, ast.Attribute) and node.attr == "page_source" and in_loop:
                report(node.lineno, "page_source",
                       "avoid polling page_source inside loops or wait_until; wait on native locators with "
                       "mobile_kit.locate / wait_any / wait_gone and read page_source at most once on a stable screen")
            if isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
                for child in ast.iter_child_nodes(node):
                    walk(child, in_loop=True)
                return
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for child in ast.iter_child_nodes(node):
                    walk(child, in_loop=False)
                return
            for child in ast.iter_child_nodes(node):
                walk(child, in_loop=in_loop)

        walk(tree)


def _check_network_rules(run_dir, rows, problems):
    observe_cases = [r["caseId"] for r in rows if "network-observe" in (r.get("needs") or [])]
    fault_cases = [r["caseId"] for r in rows if "network-fault" in (r.get("needs") or [])]
    if not (observe_cases or fault_cases):
        return
    rules_path = run_dir / "network-rules.json"
    if not rules_path.is_file():
        problems.append(
            "missing network-rules.json required by tests marked @pytest.mark.needs('network-observe'/'network-fault')"
        )
        return
    try:
        rules = netproxy.load_rules(rules_path)
    except (OSError, ValueError) as exc:
        problems.append(f"invalid network-rules.json: {exc}")
        return
    if observe_cases and not rules["observe"]:
        problems.append("network-rules.json: observe must define at least one endpoint for network-observe cases")
    for cid in fault_cases:
        if not any(cid in f["cases"] for f in rules["faults"]):
            problems.append(f"network-rules.json: missing fault rule covering network-fault case {cid}")


def discover(run_dir, python):
    harness = run_dir / "harness"
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "discovered.json"
        result = subprocess.run([python, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider",
                                 "--collect-only", "--discover-out", str(out)],
                                cwd=harness, capture_output=True, text=True)
        if not out.is_file():
            return None, ["pytest collection failed: " + (result.stdout + result.stderr).strip()[-800:]]
        collected = json.loads(out.read_text())
    problems = list(collected["problems"])
    seen = set()
    for row in collected["tests"]:
        if row["caseId"] in seen:
            problems.append("duplicate caseId " + row["caseId"])
        seen.add(row["caseId"])
    if not collected["tests"]:
        problems.append("no tests collected")
    _check_stubs(run_dir, collected["tests"], problems)
    _check_wait_and_source(run_dir, problems)
    _check_network_rules(run_dir, collected["tests"], problems)
    rows = []
    for test in collected["tests"]:
        row = {"caseId": test["caseId"], "automationRef": test["automationRef"]}
        if test.get("requiredChecks"):
            row["requiredChecks"] = test["requiredChecks"]
        rows.append(row)
    return rows, problems


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--python", default=sys.executable)
    args = parser.parse_args()
    run_dir = args.run_dir.resolve()
    rows, problems = discover(run_dir, args.python)
    if problems:
        print(json.dumps({"status": "BLOCKED", "problems": problems}, ensure_ascii=False))
        return 2
    target = run_dir / "cases/discovered.txt"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"status": "WRITTEN", "path": str(target), "count": len(rows)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
