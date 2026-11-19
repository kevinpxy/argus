#!/usr/bin/env python3
"""存量枚举/子类型基线代码分支探针与反作弊校验。

  subtype_probe.py RUN --scan [--files FILE...]   # 扫描 exploration.md 引用文件及周边分支
  subtype_probe.py RUN --verify                     # 按 <runDir>/baseline 校验 subtypes.json

用于在 light / deep 代码探索阶段把“源码是否有控制流/状态分支”转化为客观事实：
1. 枚举若在非定义逻辑文件中按取值触发控制流/状态/赋值分支，禁止自标 same_flow 或 display_only 跳过。
2. 声明 same_flow 或 display_only 时，若基线存在调用方，必须给出非定义的 usageSites。
3. exploration.md 中点名的存量枚举或所引用代码窗口内出现多分支枚举，不能在 subtypes.json 静默漏报。
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

SOURCE_EXTS = {
    ".java", ".kt", ".kts", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs",
    ".py", ".go", ".rs", ".cs", ".php", ".vue",
}
SKIP_DIRS = {".git", "node_modules", "target", "dist", "build", "__pycache__", ".venv", ".idea"}
IF_OR_SWITCH_RE = re.compile(r"\b(?:if|else\s+if|elif|switch|case|when|match)\b", re.IGNORECASE)
EQUAL_CMP_RE = re.compile(
    r"(?:\.equals\(|Objects\.equals\(|ObjectUtil\.\w*equal|ObjUtil\.\w*equal|StrUtil\.\w*equal|===|!==|==|!=)"
)
SYMBOL_RE = re.compile(
    r"\b([A-Z][A-Za-z0-9_]*(?:Enum|Type|Mode|Status|Method|Strategy|Kind|Handler))\b"
)
FILE_WIN_RE = re.compile(
    r"([A-Za-z0-9_./-]+\.(?:java|kt|ts|tsx|js|jsx|py|go|rs|cs|php|vue)):(\d+)(?:-(\d+))?"
)
DISPLAY_RETURN_RE = re.compile(r'^\s*(?:return\s+["\']|[a-zA-Z_][\w.]*\s*=\s*["\'])')
ENUM_CONST_DECL_RE = re.compile(r'^\s*([A-Z][A-Z0-9_]{1,})\s*(?:\(|,|;|=|:)')

SPLIT_DIFFERS = {"flow_or_state", "flow", "state", "records"}
EXEMPT_DIFFERS = {"same_flow", "display_only", "out_of_scope"}
LOGIC_FILE_SKIP_PARTS = ("/test/", "/tests/", "/__tests__/", "/mock/", "/locales/", "/i18n/")
DEFINITION_STEM_SUFFIXES = (
    "Enum", "EnumImpl", "Constants", "Consts", "Const", "Test", "Tests", "Spec",
    "VO", "DTO", "DO", "Entity", "ReqVO", "RespVO", "POJO",
)
DISPLAY_STEM_HINTS = ("Convert", "Converter", "Formatter", "Label", "I18n", "Message")


def _norm(path_str: str) -> str:
    return str(path_str or "").replace("\\", "/").strip()


def _evidence_path(evidence: str) -> str:
    raw = _norm(evidence)
    if ":" in raw:
        head, _, tail = raw.rpartition(":")
        if tail.strip().isdigit() or re.fullmatch(r"\d+(?:-\d+)?", tail.strip()):
            return head.strip()
    return raw


def _is_definition_or_data_file(rel: str, evidence_file: str = "") -> bool:
    norm = _norm(rel)
    if not norm:
        return True
    if evidence_file and norm == _norm(evidence_file):
        return True
    if any(part in norm for part in LOGIC_FILE_SKIP_PARTS):
        return True
    if norm.endswith(".d.ts") or norm.endswith("Mapper.xml"):
        return True
    p = Path(norm)
    if p.suffix not in SOURCE_EXTS:
        return True
    stem = p.stem
    if stem.endswith(DEFINITION_STEM_SUFFIXES) or ".spec" in p.name or ".test" in p.name:
        return True
    return False


def _is_display_helper_file(rel: str) -> bool:
    stem = Path(_norm(rel)).stem
    return any(hint in stem for hint in DISPLAY_STEM_HINTS)


def _baseline_grep_files(baseline: Path, token: str) -> list[str]:
    """返回 baseline 中包含 token 的相对源码路径列表。"""
    if not baseline.is_dir() or not token:
        return []
    if (baseline / ".git").exists():
        proc = subprocess.run(
            ["git", "-C", str(baseline), "grep", "-l", "-w", "-F", "--", token],
            capture_output=True, text=True, check=False,
        )
        if proc.returncode in (0, 1):
            files = []
            for line in proc.stdout.splitlines():
                rel = line.strip()
                if rel and Path(rel).suffix in SOURCE_EXTS:
                    files.append(rel)
            return files
    pat = re.compile(rf"\b{re.escape(token)}\b")
    matched = []
    for path in sorted(baseline.rglob("*")):
        if not path.is_file() or path.suffix not in SOURCE_EXTS:
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if pat.search(text):
            matched.append(path.relative_to(baseline).as_posix())
    return matched


def _value_patterns(values: list[str]) -> list[tuple[str, re.Pattern[str]]]:
    patterns = []
    for raw in values or []:
        code = raw.get("code") or raw.get("value") or raw.get("label") if isinstance(raw, dict) else raw
        code = str(code or "").strip()
        if len(code) < 2:
            continue
        patterns.append((code, re.compile(rf"\b{re.escape(code)}\b")))
    return patterns


def _is_display_only_site(lines: list[str], idx: int, rel: str, expr_text: str) -> bool:
    """判断条件分支是否只是纯展示文案/注释类型映射。"""
    if _is_display_helper_file(rel):
        return True
    if ".addComment(" in expr_text or "formatComment(" in expr_text:
        return True
    window = lines[idx: min(len(lines), idx + 3)]
    body = [ln.strip() for ln in window[1:] if ln.strip() and ln.strip() not in ("{", "}")]
    if body and DISPLAY_RETURN_RE.match(body[0]):
        return len(body) == 1 or body[0].endswith(";")
    return False


def _conditional_expression_text(lines: list[str], idx: int) -> str | None:
    """仅抽取当前语句作为条件判断的部分（if/switch/case 头或三元 ? 左侧），避免把返回值误当分支。"""
    line = lines[idx]
    stripped = line.strip()
    if not stripped or stripped.startswith(("import ", "//", "/*", "*")):
        return None
    if stripped.startswith(("return ", "throw ")):
        if "?" in stripped:
            return stripped.split("?", 1)[0]
        return None
    if IF_OR_SWITCH_RE.search(stripped):
        # 拼接未闭合的续行条件（最多 2 行）
        chunk = [stripped]
        for off in (1, 2):
            if "{" in chunk[-1] or ":" in chunk[-1] or ";" in chunk[-1]:
                break
            if idx + off < len(lines):
                chunk.append(lines[idx + off].strip())
        return " ".join(chunk)
    if EQUAL_CMP_RE.search(stripped) and not stripped.endswith(","):
        # 例如赋值给 boolean 条件标志 `boolean beforeSign = BpmTaskSignTypeEnum.BEFORE...`
        return stripped
    return None


def analyze_symbol_in_baseline(
    baseline: Path,
    parent: str,
    values: list[str],
    evidence: str = "",
) -> dict:
    """扫描 baseline 中 parent 及其 values 的非定义逻辑分支位置。"""
    evidence_file = _evidence_path(evidence)
    files = _baseline_grep_files(baseline, parent)
    val_pats = _value_patterns(values)
    logic_files = [f for f in files if not _is_definition_or_data_file(f, evidence_file)]
    logic_sites = []
    display_sites = []
    branched_values: set[str] = set()
    display_values: set[str] = set()
    parent_pat = re.compile(rf"\b{re.escape(parent)}\b")

    for rel in logic_files:
        full = baseline / rel
        try:
            lines = full.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue
        for idx, _line in enumerate(lines):
            expr = _conditional_expression_text(lines, idx)
            if not expr or not parent_pat.search(expr):
                continue
            matched_vals = [code for code, pat in val_pats if pat.search(expr)]
            if not matched_vals:
                continue
            has_qualified = any(
                f"{parent}.{v}" in expr or f"{parent}::{v}" in expr for v in matched_vals
            )
            if not has_qualified:
                continue
            site = {"file": rel, "line": idx + 1, "values": matched_vals, "text": expr[:140]}
            if _is_display_only_site(lines, idx, rel, expr):
                display_sites.append(site)
                display_values.update(matched_vals)
            else:
                logic_sites.append(site)
                branched_values.update(matched_vals)

    has_multi_logic_branch = len(branched_values) >= 2 or (len(val_pats) == 2 and len(branched_values) >= 1)
    return {
        "parent": parent,
        "allMatchedFiles": files,
        "logicFiles": logic_files,
        "logicBranchSites": logic_sites,
        "displaySites": display_sites,
        "branchedValues": sorted(branched_values),
        "displayValues": sorted(display_values),
        "hasMultiLogicBranch": has_multi_logic_branch,
    }


def _extract_enum_constants_from_file(path: Path, symbol: str) -> list[str]:
    try:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return []
    decl_pat = re.compile(rf"\b(?:enum|class|interface|type|const)\s+{re.escape(symbol)}\b")
    found_decl = False
    constants = []
    for line in lines:
        stripped = line.strip()
        if not found_decl:
            if decl_pat.search(stripped):
                found_decl = True
            continue
        if stripped.startswith(("private ", "public ", "protected ", "def ", "function ", "class ", "}")):
            if constants:
                break
        if stripped.startswith(("//", "/*", "*", "@", ")")):
            continue
        m = ENUM_CONST_DECL_RE.match(stripped)
        if m:
            name = m.group(1)
            if name not in constants and name not in {"ARRAYS", "VALUES", "INSTANCE"}:
                constants.append(name)
        if ";" in stripped and constants:
            break
    return constants


def _core_exploration_text(exploration_text: str) -> str:
    """跳过跨模块 handoffs / 跨模块同步章节，聚焦核心模块探索与窗口引用的枚举。"""
    if not exploration_text:
        return ""
    lines = []
    skip_section = False
    for line in exploration_text.splitlines():
        if line.lstrip().startswith("## "):
            heading = line.strip().lower()
            skip_section = (
                "handoff" in heading
                or "跨模块" in heading
                or "证据索引" in heading
            )
            if skip_section:
                continue
        elif line.lstrip().startswith("### ") and any(tag in line.lower() for tag in ("跨模块", "handoff")):
            skip_section = True
            continue
        if not skip_section:
            lines.append(line)
    cleaned = "\n".join(lines).strip()
    return cleaned if cleaned else exploration_text


GENERIC_ENUM_STOPWORDS = {
    "流程", "任务", "节点", "类型", "枚举", "状态", "方式", "操作", "处理", "规则",
    "名称", "名字", "编号", "原因", "创建", "更新", "删除", "查询", "列表", "记录",
    "成功", "失败", "默认", "开始", "结束", "当前", "历史", "数据", "信息", "功能",
}
OUT_OF_SCOPE_STOPWORDS = GENERIC_ENUM_STOPWORDS | {
    "审批", "通过", "拒绝", "取消", "驳回", "提交", "发起", "启用", "禁用", "开启",
    "关闭", "未知", "其他", "全部", "正常", "异常", "新增", "修改", "确认", "实例",
    "继续", "重新", "选择", "展示", "可见", "说明", "字段", "人员", "配置", "结果",
    "为空", "自己", "自身", "指定", "用户", "成员", "申请",
}
GENERIC_CODE_STOPWORDS = {
    "NONE", "USER", "SKIP", "WAIT", "EDIT", "DELETE", "CREATE", "SUBMIT",
    "APPROVE", "REJECT", "CANCEL", "RETURN", "RUNNING", "APPROVAL", "NOT_START",
    "DRAFT", "APPROVED", "REJECTED",
}
EXCLUSION_CUES = (
    "不做", "不涉及", "不支持", "不调整", "不改变", "非目标", "范围外", "暂不",
    "不提供", "排除", "out of scope",
)
CONDITIONAL_SCOPE_CUES = (
    "开关关闭", "关闭的", "未开启", "开启前", "未启用", "已发起", "仅当",
    "只有当", "历史实例", "旧实例",
)
HEADING_LINE_RE = re.compile(r"^\s*(?:#{1,6}\s+|\d+(?:\.\d+)+\s+)")
COMMENT_TEXT_RE = re.compile(r"//\s*([^\n]+)")
IMPORT_HEAD_RE = re.compile(r'^(?:import\s+|from\s+|use\s+|const\s+\{)')
QUOTED_LABEL_RE = re.compile(r'["\']([^"\'\n]{2,20})["\']')


def _extract_domain_terms_from_decl(path: Path) -> set[str]:
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return set()
    terms: set[str] = set()
    for raw in QUOTED_LABEL_RE.findall(text):
        for seg in re.findall(r"[\u4e00-\u9fff]{2,6}", raw):
            # 取 2 字子词并过滤通用技术/流程高频停用词
            if len(seg) <= 3 and seg not in GENERIC_ENUM_STOPWORDS:
                terms.add(seg)
            for i in range(len(seg) - 1):
                bi = seg[i:i + 2]
                if bi not in GENERIC_ENUM_STOPWORDS:
                    terms.add(bi)
    return terms


def _extract_concept_terms(baseline: Path, parent: str, values: list[str], evidence: str = "") -> set[str]:
    """提取用于核验 out_of_scope 文本相关性与 AC 冲突的枚举专属领域词（去除跨词噪音与通用动词）。"""
    ev_rel = _evidence_path(evidence)
    decl_candidates = [ev_rel] if ev_rel and (baseline / ev_rel).is_file() else []
    if not decl_candidates:
        files = _baseline_grep_files(baseline, parent)
        decl_candidates = [
            f for f in files
            if Path(f).stem == parent or Path(f).stem.endswith(("Enum", "Constants", "Consts"))
        ]
    terms: set[str] = set()
    for rel in decl_candidates[:1]:
        try:
            text = (baseline / rel).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        raw_texts = QUOTED_LABEL_RE.findall(text) + COMMENT_TEXT_RE.findall(text)
        for raw in raw_texts:
            for seg in re.findall(r"[\u4e00-\u9fff]{2,8}", raw):
                cleaned = seg
                for sw in sorted(OUT_OF_SCOPE_STOPWORDS, key=len, reverse=True):
                    cleaned = cleaned.replace(sw, " ")
                for part in cleaned.split():
                    if 2 <= len(part) <= 3 and part not in OUT_OF_SCOPE_STOPWORDS:
                        terms.add(part)
                    for i in range(len(part) - 1):
                        bi = part[i:i + 2]
                        if bi not in OUT_OF_SCOPE_STOPWORDS:
                            terms.add(bi)
    for val in values or []:
        code = str(val or "").strip()
        if len(code) >= 4 and code not in GENERIC_CODE_STOPWORDS:
            terms.add(code)
    return terms


def _acs_entries(run_dir: Path | None) -> list[dict]:
    if not run_dir:
        return []
    p = run_dir / "cases/acs.json"
    if not p.is_file():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [row for row in (data if isinstance(data, list) else []) if isinstance(row, dict)]


def _acs_corpus(run_dir: Path | None) -> str:
    if not run_dir:
        return ""
    p = run_dir / "cases/acs.json"
    if not p.is_file():
        return ""
    try:
        return p.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def _resolve_out_of_scope_refs(run_dir: Path, raw_ref: str) -> tuple[list[dict], list[str]]:
    """解析 outOfScopeRef（run://文件:行号、handoffId 或 notes.json）并返回真实内容摘要。"""
    resolved: list[dict] = []
    errors: list[str] = []
    impact_path = run_dir / "cases/impact-analysis.json"
    handoffs: dict[str, dict] = {}
    if impact_path.is_file():
        try:
            impact = json.loads(impact_path.read_text(encoding="utf-8"))
            for row in (impact.get("handoffs") if isinstance(impact, dict) else []) or []:
                if isinstance(row, dict) and str(row.get("handoffId") or "").strip():
                    handoffs[str(row["handoffId"]).strip()] = row
        except (OSError, ValueError):
            pass

    for part in [p.strip() for p in str(raw_ref or "").split(";") if p.strip()]:
        cleaned = part[len("run://"):] if part.startswith("run://") else part
        # 1. handoff 引用: impact-analysis.json:<id> / handoff:<id> / <id>
        hid = ""
        if cleaned.startswith(("impact-analysis.json:", "cases/impact-analysis.json:", "handoff:")):
            hid = cleaned.split(":", 1)[1].strip()
        elif cleaned in handoffs:
            hid = cleaned
        if hid:
            row = handoffs.get(hid)
            if not row:
                errors.append(f"outOfScopeRef 引用的交接项不存在于 cases/impact-analysis.json：{part}")
                continue
            resolved.append({
                "kind": "handoff",
                "ref": part,
                "handoffId": hid,
                "text": f"{row.get('path') or ''} {row.get('question') or ''}",
            })
            continue

        # 2. notes.json 引用
        if cleaned == "notes.json" or cleaned.startswith(("notes.json:", "notes.json#", "cases/notes.json")):
            notes_path = run_dir / "cases/notes.json"
            if not notes_path.is_file():
                errors.append(f"outOfScopeRef 指向的 {part} 不存在")
                continue
            resolved.append({"kind": "notes", "ref": part, "text": ""})
            continue

        # 3. 文件:行号 引用
        m = re.match(r"^(.+?):(\d+)(?:-(\d+))?$", cleaned)
        if not m:
            errors.append(
                f"outOfScopeRef 格式无法解析：{part}（需为 run://<相对路径>:<行号> 或 impact-analysis.json:<handoffId>）"
            )
            continue
        rel_path, start_s, end_s = m.group(1).strip(), m.group(2), m.group(3)
        target = run_dir / rel_path
        if not target.is_file():
            errors.append(f"outOfScopeRef 指向的文件不存在：{part}")
            continue
        try:
            raw_text = target.read_text(encoding="utf-8", errors="ignore")
        except OSError as exc:
            errors.append(f"outOfScopeRef 无法读取 {part}：{exc}")
            continue
        lines_lf = raw_text.split("\n")
        lines_all = raw_text.splitlines()
        start = int(start_s)
        end = int(end_s or start_s)
        max_len = max(len(lines_lf), len(lines_all))
        if start < 1 or end < start or start > max_len:
            errors.append(f"outOfScopeRef 行号越界：{part}（文件共 {max_len} 行）")
            continue
        seg_lf = lines_lf[start - 1: min(len(lines_lf), end)]
        seg_all = lines_all[start - 1: min(len(lines_all), end)]
        cited_lines = list(dict.fromkeys(seg_lf + seg_all))
        heading = ""
        for idx in range(min(start - 1, len(lines_lf) - 1), max(-1, start - 35), -1):
            cand = lines_lf[idx].strip()
            if HEADING_LINE_RE.match(cand):
                heading = cand
                break
        resolved.append({
            "kind": "source",
            "ref": part,
            "heading": heading,
            "text": "\n".join(cited_lines),
        })
    return resolved, errors


def _term_hits(terms: set[str], text: str) -> list[str]:
    hits = []
    for term in sorted(terms):
        if term.isascii():
            if re.search(rf"\b{re.escape(term)}\b", text):
                hits.append(term)
        elif term in text:
            hits.append(term)
    return hits


def _discover_cited_symbols(baseline: Path, exploration_text: str, acs_text: str = "") -> list[dict]:
    """从 exploration.md 核心段点名的枚举名、引用窗口及同文件导入的核心业务枚举里发现基线分支枚举。"""
    core_text = _core_exploration_text(exploration_text)
    if not baseline.is_dir() or not core_text:
        return []
    candidates: dict[str, set[str]] = {}
    for sym in set(SYMBOL_RE.findall(core_text)):
        candidates.setdefault(sym, set()).add("exploration.md")
    window_text_by_sym: dict[str, list[str]] = {}
    cited_logic_files: set[str] = set()
    imported_from_cited: dict[str, set[str]] = {}
    for rel, start_s, end_s in FILE_WIN_RE.findall(core_text):
        cited_logic_files.add(rel)
        full = baseline / rel
        if not full.is_file():
            continue
        try:
            lines = full.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue
        start = max(1, int(start_s) - 2)
        end = min(len(lines), int(end_s or start_s) + 2)
        snippet = "\n".join(lines[start - 1: end])
        for sym in SYMBOL_RE.findall(snippet):
            candidates.setdefault(sym, set()).add(f"{rel}:{start}-{end}")
            window_text_by_sym.setdefault(sym, []).append(snippet)
        for head_ln in lines[:80]:
            if IMPORT_HEAD_RE.match(head_ln.strip()):
                for sym in SYMBOL_RE.findall(head_ln):
                    imported_from_cited.setdefault(sym, set()).add(rel)

    all_syms = set(candidates) | set(imported_from_cited)
    discovered = []
    seen_decl_files: set[str] = set()
    domain_corpus = (acs_text or "") + "\n" + core_text
    for sym in sorted(all_syms):
        refs = candidates.get(sym, set())
        import_files = imported_from_cited.get(sym, set())
        files = _baseline_grep_files(baseline, sym)
        decl_files = [f for f in files if Path(f).stem == sym or Path(f).stem.endswith(("Enum", "Constants", "Consts"))]
        constants: list[str] = []
        ev_file = ""
        for f in decl_files:
            if f in seen_decl_files:
                continue
            constants = _extract_enum_constants_from_file(baseline / f, sym)
            if len(constants) >= 2:
                ev_file = f
                seen_decl_files.add(f)
                break
        if len(constants) < 2:
            continue
        explicitly_named = "exploration.md" in refs
        in_window = bool(refs - {"exploration.md"})
        imported_match = False
        if not explicitly_named and import_files and domain_corpus.strip():
            # 仅在被引用文件的 import 头中出现、且枚举常量文案精准命中 AC/探索关键词，并在被引用文件有分支时才纳入
            terms = _extract_domain_terms_from_decl(baseline / ev_file)
            if any(term in domain_corpus for term in terms):
                imported_match = True
        if not explicitly_named and not imported_match:
            if not in_window:
                continue
            snippets = "\n".join(window_text_by_sym.get(sym, []))
            hit_consts = [c for c in constants if re.search(rf"\b{re.escape(c)}\b", snippets)]
            if len(hit_consts) < 2 and not IF_OR_SWITCH_RE.search(snippets):
                continue
        probe = analyze_symbol_in_baseline(baseline, sym, constants, ev_file)
        if probe["hasMultiLogicBranch"]:
            if not explicitly_named and not in_window and imported_match:
                if not any(s["file"] in import_files for s in probe["logicBranchSites"]):
                    continue
            if explicitly_named:
                hit_in_prose = [c for c in constants if re.search(rf"\b{re.escape(c)}\b", core_text)]
                if len(hit_in_prose) == 1 and re.search(rf"\b{re.escape(sym)}\.{re.escape(hit_in_prose[0])}\b", core_text):
                    continue
            discovered.append({
                "parent": sym,
                "values": constants,
                "evidence": f"{ev_file}:1" if ev_file else "",
                "citedFrom": sorted(refs | {f"import:{f}" for f in import_files}),
                "probe": probe,
            })
    return discovered


def scan_run(run_dir: Path, extra_files: list[str] | None = None) -> dict:
    """为 explore worker 生成基线存量枚举及分支扫描建议。"""
    baseline = run_dir / "baseline"
    if not baseline.is_dir():
        return {"status": "NO_BASELINE", "candidates": []}
    text = ""
    exp = run_dir / "cases/exploration.md"
    if exp.is_file():
        text = exp.read_text(encoding="utf-8", errors="ignore")
    if extra_files:
        text = text + "\n" + "\n".join(f"{f}:1-9999" for f in extra_files)
    items = _discover_cited_symbols(baseline, text, acs_text=_acs_corpus(run_dir))
    out = []
    for item in items:
        p = item["probe"]
        out.append({
            "parent": item["parent"],
            "values": item["values"],
            "evidence": item["evidence"],
            "citedFrom": item["citedFrom"],
            "suggestedDiffersIn": "flow_or_state" if p["hasMultiLogicBranch"] else "same_flow",
            "branchedValues": p["branchedValues"],
            "usageSites": [f"{s['file']}:{s['line']}" for s in p["logicBranchSites"][:8]],
        })
    return {"status": "SCANNED", "baseline": str(baseline), "candidates": out}


def _non_definition_usage_refs(item: dict, baseline: Path | None) -> list[str]:
    ev_file = _evidence_path(item.get("evidence") or "")
    sites = item.get("usageSites") or item.get("branchSites") or []
    valid = []
    for s in sites:
        if isinstance(s, dict):
            ref = _norm(s.get("ref") or s.get("file") or "")
        else:
            ref = _norm(str(s))
        if not ref:
            continue
        path_only = _evidence_path(ref)
        if _is_definition_or_data_file(path_only, ev_file):
            continue
        if baseline is not None and not (baseline / path_only).is_file():
            continue
        valid.append(ref)
    return valid


def _validate_out_of_scope_item(
    run_dir: Path,
    baseline: Path,
    item: dict,
    parent: str,
    vals: list[str],
    probe: dict,
) -> list[str]:
    errors: list[str] = []
    oos_ref = str(item.get("outOfScopeRef") or "").strip()
    if not oos_ref:
        return [
            f"存量概念「{parent}」标为 out_of_scope 时必须提供 outOfScopeRef"
            "（引用 run://... PRD 明确不做条款或 impact-analysis.json:<handoffId>）"
        ]
    resolved, ref_errors = _resolve_out_of_scope_refs(run_dir, oos_ref)
    if ref_errors:
        errors.extend(f"存量概念「{parent}」{err}" for err in ref_errors)
        return errors

    signed = bool(str(item.get("reviewer") or "").strip() and str(item.get("approvalRef") or "").strip())
    if signed or not probe["hasMultiLogicBranch"]:
        return errors

    terms = _extract_concept_terms(baseline, parent, vals, item.get("evidence") or "")
    ac_text = "\n".join(str(row.get("text") or "") for row in _acs_entries(run_dir))
    ac_hits = _term_hits(terms, ac_text) if terms and ac_text else []
    if ac_hits:
        errors.append(
            f"存量概念「{parent}」在基线源码存在控制流/状态分支（命中取值：{probe['branchedValues']}），"
            f"且领域概念命中本轮验收标准（{ac_hits[:4]}），禁止标为 out_of_scope 跳过；"
            "「本期不修改既有机制」不等于不测其在本轮联动下的前置/流转差异，请改为 differsIn=flow_or_state 并在决策表展开"
        )
        return errors

    has_handoff = any(r["kind"] == "handoff" for r in resolved)
    if has_handoff:
        return errors

    source_refs = [r for r in resolved if r["kind"] == "source"]
    if not source_refs:
        errors.append(
            f"存量概念「{parent}」在基线存在控制流/状态分支，标为 out_of_scope 时 outOfScopeRef 必须指向 PRD 明确不做条款、未闭环 handoffId，或附人工签署 reviewer+approvalRef"
        )
        return errors

    for src in source_refs:
        cited = src["text"]
        heading = src.get("heading") or ""
        if not any(cue in cited or cue in heading for cue in EXCLUSION_CUES):
            errors.append(
                f"存量概念「{parent}」引用的 outOfScopeRef（{src['ref']}）原文未体现「明确不做/范围外」排除口径，禁止借用无关规则跳过分支枚举"
            )
            continue
        cond_hit = next((cue for cue in CONDITIONAL_SCOPE_CUES if cue in cited), None)
        if cond_hit:
            errors.append(
                f"存量概念「{parent}」引用的 outOfScopeRef（{src['ref']}）属于带前置条件的局部保留口径（「{cond_hit}」），"
                "不是全局范围外排除；请改为 differsIn=flow_or_state 并在决策表通过 activeWhen 限定触发分支"
            )
            continue
        if terms and not _term_hits(terms, f"{cited}\n{heading}"):
            errors.append(
                f"存量概念「{parent}」引用的 outOfScopeRef（{src['ref']}）未提及该枚举对应的业务概念，"
                "禁止用同一条通用不做条款批量把基线分支枚举设为 out_of_scope"
            )
    return errors


def verify_subtypes(run_dir: Path, subtypes: list[dict] | None, exploration_text: str | None = None) -> list[str]:
    """在 <runDir>/baseline 存在时校验 subtypes.json 的真实分支证据与完整性。"""
    baseline = run_dir / "baseline"
    if not baseline.is_dir():
        return []
    subtypes = [row for row in (subtypes or []) if isinstance(row, dict) and str(row.get("parent") or "").strip()]
    errors: list[str] = []

    if exploration_text is None:
        exp_path = run_dir / "cases/exploration.md"
        exploration_text = exp_path.read_text(encoding="utf-8", errors="ignore") if exp_path.is_file() else ""

    declared_keys: set[str] = set()
    for item in subtypes:
        for key in (item.get("parent"), item.get("conceptKey"), *(item.get("aliases") or [])):
            k = str(key or "").strip()
            if k:
                declared_keys.add(k)

    # 1. 检查 exploration.md 中已发现/点名的多分支存量枚举是否被静默漏报出 subtypes.json
    for disc in _discover_cited_symbols(baseline, exploration_text, acs_text=_acs_corpus(run_dir)):
        if disc["parent"] not in declared_keys:
            sites = ", ".join(f"{s['file']}:{s['line']}" for s in disc["probe"]["logicBranchSites"][:3])
            errors.append(
                f"cases/exploration.md 引用范围内发现存量分支枚举「{disc['parent']}」"
                f"（值={disc['probe']['branchedValues']}，分支={sites}），"
                "但未写入 cases/exploration/subtypes.json"
            )

    # 2. 对每条未标 flow_or_state 的记录，对照基线源码核验是否存在控制流/状态分支与合法范围排除依据
    for item in subtypes:
        parent = str(item.get("parent") or "").strip()
        differs = str(item.get("differsIn") or "").strip().lower()
        is_split = bool(item.get("requiresSplit")) or differs in SPLIT_DIFFERS
        if is_split:
            continue
        if differs and differs not in EXEMPT_DIFFERS:
            errors.append(
                f"存量概念「{parent}」的 differsIn={differs!r} 非法，只能为 flow_or_state / same_flow / display_only / out_of_scope"
            )
            continue

        reason = str(item.get("sameFlowReason") or item.get("note") or "").strip()
        if len(reason) < 8:
            errors.append(
                f"存量概念「{parent}」未拆分为 flow_or_state（differsIn={differs or '未填'}），"
                "必须写明 sameFlowReason/note 说明具体的共享处理链路、纯文案映射或范围外依据（不少于 8 字）"
            )

        raw_vals = [
            v.get("code") or v.get("label") if isinstance(v, dict) else v
            for v in (item.get("values") or [])
        ]
        vals = [str(v).strip() for v in raw_vals if str(v).strip()]
        probe = analyze_symbol_in_baseline(baseline, parent, vals, item.get("evidence") or "")

        if probe["logicFiles"] and not _non_definition_usage_refs(item, baseline):
            errors.append(
                f"存量概念「{parent}」标为 {differs or 'same_flow'}，"
                "但未在 usageSites 中给出任何基线逻辑文件:行号（仅引用 Enum 定义行不算查过调用链；"
                f"例如基线存在 {probe['logicFiles'][0]}）"
            )

        if differs == "out_of_scope":
            errors.extend(_validate_out_of_scope_item(run_dir, baseline, item, parent, vals, probe))
            continue

        if probe["hasMultiLogicBranch"]:
            sites = ", ".join(f"{s['file']}:{s['line']}" for s in probe["logicBranchSites"][:4])
            errors.append(
                f"存量概念「{parent}」在基线源码存在控制流/状态分支（{sites}，"
                f"命中取值：{probe['branchedValues']}），禁止标为 {differs or 'same_flow'} 跳过；"
                "请改为 differsIn=flow_or_state 并展开到决策表维度（如仅在特定前置条件下触发可配合 activeWhen 收敛，或用 valueMap/equivalenceClasses 映射）"
            )

    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("run_dir", type=Path)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--scan", action="store_true", help="扫描 baseline 中与 exploration.md 相关的存量枚举分支")
    group.add_argument("--verify", action="store_true", help="对照 baseline 核验 cases/exploration/subtypes.json")
    parser.add_argument("--files", nargs="*", default=[], help="额外扫描的相对源码文件路径")
    args = parser.parse_args()

    run = args.run_dir.resolve()
    if args.scan:
        result = scan_run(run, extra_files=args.files)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    subtypes_data = None
    for rel in ("cases/exploration/subtypes.json", "cases/exploration/subtype-findings.json"):
        p = run / rel
        if p.is_file():
            subtypes_data = json.loads(p.read_text(encoding="utf-8"))
            break
    rows = (subtypes_data.get("subtypes") if isinstance(subtypes_data, dict) else None) or []
    errors = verify_subtypes(run, rows)
    report = {"status": "BLOCKED" if errors else "PASSED", "errors": errors}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 2 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
