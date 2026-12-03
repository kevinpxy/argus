#!/usr/bin/env python3
"""精简护栏：改动过的 md 在基线版本中出现的具体标识（反引号内容、字段名、文件名），
若在当前仓库的 md/py/json 里都找不到，列出待人工核对。只提示不阻断。

用法：python3 scripts/check_kept_terms.py [仓库根] [基线，默认 HEAD]
"""
import re
import subprocess
import sys
from pathlib import Path

TOKEN = re.compile(r"`([^`\n]{2,80})`|\b([A-Za-z_][A-Za-z0-9_.\-/]*[A-Za-z0-9_](?:\.(?:json|md|py|csv|xlsx|txt|jsonl))?)\b")
STOP = set("the and for with use when from into only that this are not run new".split())


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True).stdout


def missing_terms(root, base="HEAD"):
    files = list(root.glob("*.md")) + list((root / "skills").rglob("*"))
    internal = root / ".agents" / "skills"
    if internal.is_dir():
        files.extend(internal.rglob("*"))
    corpus = "\n".join(p.read_text(encoding="utf-8", errors="ignore")
                       for p in files if p.is_file() and p.suffix in {".md", ".py", ".json"})
    report = {}
    for rel in git(root, "diff", "--name-only", base, "--", "skills", ".agents/skills", "*.md").split():
        if not rel.endswith(".md"):
            continue
        old = git(root, "show", f"{base}:{rel}")
        lost = {a or b for a, b in TOKEN.findall(old)
                if len(a or b) >= 4 and (a or b).lower() not in STOP
                and not (a or b).startswith("http") and (a or b) not in corpus}
        if lost:
            report[rel] = sorted(lost)
    return report


def main():
    root = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent).resolve()
    report = missing_terms(root, sys.argv[2] if len(sys.argv) > 2 else "HEAD")
    for rel, terms in report.items():
        print(f"{rel}: " + ", ".join(terms))
    print(f"{len(report)} 个文件有待核对的标识" if report else "没有丢失的标识")


if __name__ == "__main__":
    main()
