#!/usr/bin/env python3
"""按 lessons.md 与 agentskills.io 规范检查 Skill 文档与插件清单：
链接与锚点、SKILL.md 目录层级与 name 规范、description 触发句、开头强制先读、插件清单一致性；否定句只统计。

用法：python3 scripts/check_skill_docs.py [仓库根]
退出码：0 = 通过，1 = 有错误。
"""
import difflib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

NEGATION = re.compile(r"不得|禁止|不能|不要|不可(?!用|执行)|不许")
TRIGGER = re.compile(r"Use (only )?when|Use for|用于|时，?使用")
SKILL_NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
MD_LINK = re.compile(r"\]\(([^)\s]+)\)")
HTML_LINK = re.compile(r"""(?:href|src)=["']([^"'\s]+)["']""")
PY_ANCHOR = re.compile(r"skills/([\w\-/]+\.md)#([^\"'\s)]+)")
FENCED_CODE = re.compile(r"```.*?```", re.S)
BACKTICK_TERM = re.compile(r"`([A-Za-z_][A-Za-z0-9_.\-\[\]()]{2,})`")
PROSE_DELTA_THRESHOLD = 100
GENERIC_TERMS = {
    "HEAD", "PASS", "FAIL", "PASSED", "BLOCKED", "READY", "JSON", "json", "md", "py", "ts",
    "web", "mobile", "ui", "api", "sql", "none", "data", "state", "passed", "failed", "blocked",
    "error", "flaky", "skipped", "runDir", "caseId", "cases.json", "manifest.json", "results.json",
}


def slug(heading):
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


def anchors(path, cache={}):
    if path not in cache:
        cache[path] = ({slug(h) for h in re.findall(r"^#+\s+(.*)$", path.read_text(encoding="utf-8"), re.M)}
                       if path.is_file() else None)
    return cache[path]


def _skill_roots(root):
    roots = [root / "skills"]
    internal = root / ".agents" / "skills"
    if internal.is_dir():
        roots.append(internal)
    return [r.resolve() for r in roots if r.is_dir()]


def _check_manifests(root, errors):
    root_manifest = root / "plugin.json"
    claude_manifest = root / ".claude-plugin" / "plugin.json"
    claude_market = root / ".claude-plugin" / "marketplace.json"
    manifests = {}
    for label, path in (("plugin.json", root_manifest),
                        (".claude-plugin/plugin.json", claude_manifest),
                        (".claude-plugin/marketplace.json", claude_market)):
        if not path.is_file():
            continue
        try:
            manifests[label] = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            errors.append(f"{label}: JSON 解析失败 ({exc})")
    if "plugin.json" in manifests and ".claude-plugin/plugin.json" in manifests:
        base, claude = manifests["plugin.json"], manifests[".claude-plugin/plugin.json"]
        for field in ("name", "version", "description", "author"):
            if base.get(field) != claude.get(field):
                errors.append(f".claude-plugin/plugin.json: {field} 与 plugin.json 不一致")
    if ".claude-plugin/marketplace.json" in manifests:
        market = manifests[".claude-plugin/marketplace.json"]
        ref = manifests.get("plugin.json") or manifests.get(".claude-plugin/plugin.json") or {}
        if ref and "owner" in market and "author" in ref and market.get("owner") != ref.get("author"):
            errors.append(".claude-plugin/marketplace.json: owner 与 plugin.json 的 author 不一致")
        plugins = market.get("plugins") or []
        if not plugins:
            errors.append(".claude-plugin/marketplace.json: plugins 列表为空")
        for entry in plugins:
            src = entry.get("source")
            if isinstance(src, str) and not (root / src).exists():
                errors.append(f".claude-plugin/marketplace.json: source 路径不存在 {src}")
            if ref and entry.get("name") == ref.get("name"):
                for field in ("version", "description"):
                    if field in entry and entry.get(field) != ref.get(field):
                        errors.append(f".claude-plugin/marketplace.json: {field} 与 plugin.json 不一致")


def check(root):
    root = root.resolve()
    errors, negations = [], []
    skill_roots = _skill_roots(root)
    docs = sorted(root.glob("*.md"))
    for sr in skill_roots:
        docs.extend(sorted(sr.rglob("*.md")))
    for doc in docs:
        text = doc.read_text(encoding="utf-8")
        rel = doc.relative_to(root)
        for target in MD_LINK.findall(text) + HTML_LINK.findall(text):
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            path, _, anchor = target.partition("#")
            dest = (doc.parent / path).resolve() if path else doc
            if dest.suffix != ".md":
                if not dest.exists():
                    errors.append(f"{rel}: 链接目标不存在 {target}")
            elif anchors(dest) is None or (anchor and anchor not in anchors(dest)):
                errors.append(f"{rel}: 链接或锚点失效 {target}")
        count = len(NEGATION.findall(text))
        if count:
            negations.append((count, str(rel)))
        if doc.name == "SKILL.md":
            if doc.parent.parent.resolve() not in skill_roots:
                errors.append(f"{rel}: SKILL.md 须直接位于 <skills-root>/<name>/SKILL.md，不可嵌套在另一技能内")
            fm = re.match(r"^---\n(.*?)\n---", text, re.S)
            fm_text = fm.group(1) if fm else ""
            name_m = re.search(r"^name:\s*[\"']?([^\"'\n]+)[\"']?$", fm_text, re.M)
            name = name_m.group(1).strip() if name_m else ""
            if not name or len(name) > 64 or not SKILL_NAME.match(name):
                errors.append(f"{rel}: name 非法（须为 <=64 字符的小写字母数字与短横线）")
            elif name != doc.parent.name:
                errors.append(f"{rel}: name ({name}) 与目录名 ({doc.parent.name}) 不一致")
            desc = re.search(r"^description:\s*(.*)$", fm_text, re.M)
            if not desc or not TRIGGER.search(desc.group(1)):
                errors.append(f"{rel}: description 缺少触发句（Use when …／用于 …）")
            body = text.split("\n## ", 1)[0]
            if "先读" in body:
                errors.append(f"{rel}: 第一个步骤前出现强制「先读」，改为按需链接")
    for sr in skill_roots:
        for script in sorted(sr.rglob("*.py")):
            for path, anchor in PY_ANCHOR.findall(script.read_text(encoding="utf-8")):
                found = anchors(root / "skills" / path)
                if found is None or anchor not in found:
                    errors.append(f"{script.relative_to(root)}: 锚点失效 skills/{path}#{anchor}")
    _check_manifests(root, errors)
    return errors, sorted(negations, reverse=True)


def _git(root, *args):
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null"}
    return subprocess.run(
        ["git", "-C", str(root), "-c", "core.quotepath=false", *args],
        capture_output=True, text=True, env=env,
    )


def _strip_code_blocks(text):
    return FENCED_CODE.sub("", text)


def _is_skill_doc(rel):
    return rel.startswith(("skills/", ".agents/skills/"))


def _added_terms(before, after):
    """提取在非代码块的新增行中新引入的反引号符号（排除旧行已有与通用词）。"""
    old_lines = _strip_code_blocks(before).splitlines()
    new_lines = _strip_code_blocks(after).splitlines()
    old_terms, new_terms = set(), set()
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old_lines, new_lines).get_opcodes():
        if tag in ("insert", "replace"):
            for line in old_lines[i1:i2]:
                old_terms.update(BACKTICK_TERM.findall(line))
            for line in new_lines[j1:j2]:
                new_terms.update(BACKTICK_TERM.findall(line))
    return sorted(t for t in (new_terms - old_terms) if t not in GENERIC_TERMS)


def diff_metrics(root, base="HEAD"):
    """统计相对 base 改动过的 Markdown 文档字符数、正文净增、否定句数及新增符号。"""
    probe = _git(root, "rev-parse", "--verify", base)
    if probe.returncode != 0:
        return []
    changed = _git(root, "diff", "--name-only", base, "--", "*.md", "skills/**/*.md", ".agents/skills/**/*.md")
    untracked = _git(root, "ls-files", "--others", "--exclude-standard", "--", "*.md", "skills/**/*.md", ".agents/skills/**/*.md")
    rels = sorted({line.strip() for line in (changed.stdout + "\n" + untracked.stdout).splitlines() if line.strip()})
    rows = []
    for rel in rels:
        path = root / rel
        if not path.is_file():
            continue
        after = path.read_text(encoding="utf-8")
        old = _git(root, "show", f"{base}:{rel}")
        before = old.stdout if old.returncode == 0 else ""
        before_neg = len(NEGATION.findall(before))
        after_neg = len(NEGATION.findall(after))
        added_neg = []
        if after_neg > before_neg:
            old_lines, new_lines = before.splitlines(), after.splitlines()
            matcher = difflib.SequenceMatcher(None, old_lines, new_lines)
            for tag, i1, i2, j1, j2 in matcher.get_opcodes():
                if tag not in ("insert", "replace"):
                    continue
                if tag == "replace":
                    old_cnt = sum(len(NEGATION.findall(line)) for line in old_lines[i1:i2])
                    new_cnt = sum(len(NEGATION.findall(line)) for line in new_lines[j1:j2])
                    if new_cnt <= old_cnt:
                        continue
                for offset, line in enumerate(new_lines[j1:j2]):
                    new_hits = len(NEGATION.findall(line))
                    old_hits = (len(NEGATION.findall(old_lines[i1 + offset]))
                                if tag == "replace" and i1 + offset < i2 else 0)
                    if new_hits > old_hits:
                        added_neg.append((j1 + offset + 1, line.strip()))
        prose_delta = len(_strip_code_blocks(after)) - len(_strip_code_blocks(before))
        rows.append({
            "path": rel,
            "beforeChars": len(before),
            "afterChars": len(after),
            "proseDelta": prose_delta,
            "beforeNeg": before_neg,
            "afterNeg": after_neg,
            "addedNegLines": added_neg,
            "addedTerms": _added_terms(before, after) if _is_skill_doc(rel) else [],
        })
    return rows


def review_signals(metrics, prose_threshold=PROSE_DELTA_THRESHOLD):
    """输出需要独立原则审查重点核对的信号：正文净增超阈值、跨文档新增重复符号、新增否定句。"""
    signals = []
    term_files = {}
    for row in metrics:
        rel = row["path"]
        if _is_skill_doc(rel) and row.get("proseDelta", 0) > prose_threshold:
            signals.append(
                f"[净增审查] {rel}: 正文净增 +{row['proseDelta']} 字符（不含代码块），核对原则 7/8 是否复述脚本规则或可压缩"
            )
        for lineno, text in row.get("addedNegLines") or []:
            signals.append(f"[新增否定句] {rel}:L{lineno}: {text}")
        for term in row.get("addedTerms") or []:
            term_files.setdefault(term, []).append(rel)
    for term, files in sorted(term_files.items()):
        if len(files) >= 2:
            signals.append(
                f"[跨文件重复] `{term}` 同时新增于：{'、'.join(files)}（核对原则 6/9 单一事实来源，其余处改留链接）"
            )
    return signals


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description="检查 Skill 文档、链接锚点与变更审查信号。")
    parser.add_argument("root", nargs="?", default=None)
    parser.add_argument("--base", default="HEAD")
    args = parser.parse_args(argv)
    root = Path(args.root if args.root else Path(__file__).resolve().parent.parent).resolve()
    errors, negations = check(root)
    for count, rel in negations[:10]:
        print(f"否定句 {count:3d}  {rel}")
    metrics = diff_metrics(root, args.base)
    if metrics:
        print(f"变更度量（相对 {args.base}）：")
        for row in metrics:
            delta = row["afterChars"] - row["beforeChars"]
            sign = "+" if delta > 0 else ""
            print(f"  {row['path']}  字符 {row['beforeChars']} -> {row['afterChars']} ({sign}{delta})"
                  f"  否定句 {row['beforeNeg']} -> {row['afterNeg']}")
            for lineno, text in row["addedNegLines"]:
                print(f"    [新增否定句] L{lineno}: {text}")
        signals = review_signals(metrics)
        if signals:
            print("REVIEW_NEEDED（交独立子 Agent 按 lessons.md 逐条核对）：")
            for item in signals:
                print(f"  {item}")
    for error in errors:
        print("错误：" + error)
    print("PASSED" if not errors else f"BLOCKED：{len(errors)} 个错误")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
