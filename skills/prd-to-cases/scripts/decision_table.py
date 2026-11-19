#!/usr/bin/env python3
"""决策表：先定组合分母，再冻结场景。

  decision_table.py check  RUN    # 场景冻结前的分母门禁（不写文件）
  decision_table.py expand RUN    # 决策表 → cases/coverage-matrix.json

决策轴来自当前业务的条件变量，dimensions 中的取值做完整笛卡尔积。
rows 与 defaults 共同按具体程度匹配；未命中或同级歧义均阻断。
来源未规定的组合保持 unknown，不能事后悄悄变成 out_of_scope。

行里 status=unknown 表示适用来源未能确定规则。risk 用于排优先级。
有依据确认不影响本轮验收时，写 affectsAcceptance=false 和 assumption；
其余 unknown 进入待确认事项。

行长什么样：
  {"values": {"文件格式": "CSV", "输入内容": "字段完整"},
   "status": "covered|not_applicable|out_of_scope|unknown",
   "scenarios": ["SCN-1"],              # status=covered 必填，一条以上
   "expected": "可观察、可核验的业务结果",  # status=covered 必填
   "sideEffects": [], "notExpectedToChange": [], "illegalTransitions": [],
   "reason": "为什么 Not applicable / out_of_scope / unknown",
   "risk": "high|medium|low",
   "affectsAcceptance": true, "assumption": "不影响验收时采用的口径"}

expansions 按实际来源选填 surface、subtype、both-arms、identity。
不适用的类别可以省略。

非覆盖行可以只写部分轴，少写就是「管这一片」：{"输入内容": "缺必填字段"}。
covered 场景不能替代同轴不同取值；格子的数量由轴相乘得出，不靠人手写。
一格同时命中多条时，限定的轴越多的越具体、优先；两条同级口径同时命中
就是没裁定，阻断而不是按书写顺序取一条。
"""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "argus/scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from case_contract import defensive_expectation_match  # noqa: E402
from merge_impact_candidates import explained  # noqa: E402
from subtype_probe import SPLIT_DIFFERS, verify_subtypes  # noqa: E402

DIMENSIONS = "dimensions"
TABLE = "cases/decision-table.json"
SUBTYPES_FILES = ("cases/exploration/subtypes.json", "cases/exploration/subtype-findings.json")
MATRIX = "cases/coverage-matrix.json"
ASSUMPTIONS = "cases/assumptions.md"
STATUSES = ("covered", "not_applicable", "out_of_scope", "unknown")
MAX_CELLS = 1200
RISKS = ("high", "medium", "low")
# 组合级字段：covered 行必须能独立判定，负面含义的字段允许留空。
JUDGEMENT = ("sideEffects", "notExpectedToChange", "illegalTransitions")
EXPANSIONS = ("surface", "subtype", "both-arms", "identity")


def load(run, name, required=True):
    path = Path(run) / name
    if not path.is_file():
        if required:
            raise ValueError(f"缺少 {name}")
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def names_of(table):
    dimensions = table.get(DIMENSIONS) or []
    return [row.get("name") for row in dimensions]


def axes_of(table):
    """决策表的维度定义，顺序即组合里的键顺序。"""
    return [{"name": axis.get("name"), "values": list(axis.get("values") or [])}
            for axis in (table.get(DIMENSIONS) or [])]


def product(dimensions):
    combos = [{}]
    for axis in dimensions:
        combos = [dict(combo, **{axis["name"]: value})
                  for combo in combos for value in axis["values"]]
    return combos


def axis_errors(table):
    dimensions = table.get(DIMENSIONS) or []
    if not dimensions:
        return ["决策表没有维度"]
    errors = []
    seen = set()
    for axis in dimensions:
        name = axis.get("name")
        values = axis.get("values") or []
        if not name:
            errors.append("决策表维度缺 name")
            continue
        if name in seen:
            errors.append(f"决策表维度重名：{name}")
        seen.add(name)
        if len(values) < 2:
            errors.append(f"决策表维度 {name} 少于两个取值：单值维度不该作为轴")
        if len(set(values)) != len(values):
            errors.append(f"决策表维度 {name} 取值重复")
    cells = 1
    for axis in dimensions:
        cells *= max(1, len(axis.get("values") or []))
    if cells > MAX_CELLS:
        errors.append(f"决策表组合数 {cells} 超过硬上限 {MAX_CELLS}：先用等价类收敛取值，或拆表")
    return errors


def unknown_errors(row, label):
    if row.get("status") != "unknown":
        return []
    errors = []
    if row.get("risk") not in RISKS:
        errors.append(f"{label} unknown 必须写 risk ∈ {list(RISKS)}")
    if "affectsAcceptance" in row and type(row["affectsAcceptance"]) is not bool:
        errors.append(f"{label} affectsAcceptance 必须是布尔值")
    assumption = row.get("assumption")
    if row.get("affectsAcceptance") is False and (not isinstance(assumption, str) or not assumption.strip()):
        errors.append(f"{label} affectsAcceptance=false 必须写 assumption")
    return errors


def row_errors(row, names, index):
    label = f"决策表第 {index + 1} 行"
    errors = []
    values = row.get("values") or {}
    if not values:
        errors.append(f"{label} 没有 values：至少限定一个轴取值，否则与 defaults 无异")
    unknown = [name for name in values if name not in names]
    if unknown:
        errors.append(f"{label} 引用了未声明的轴：{unknown}")
    status = row.get("status")
    if status not in STATUSES:
        errors.append(f"{label} status 非法：{status}")
        return errors
    if "coveredBy" in row:
        errors.append(f"{label} 没有 coveredBy 字段，覆盖关系写 scenarios（场景 ID）")
    if status == "covered":
        if not (row.get("scenarios") or []):
            errors.append(f"{label} 标 covered 但没有场景")
        if not (row.get("expected") or "").strip():
            errors.append(f"{label} 标 covered 但没有 expected：组合的判定结果必须可观察")
        if "sameOutcome" in row:
            so = row.get("sameOutcome")
            if isinstance(so, dict):
                bad = [k for k, v in so.items() if not explained(v)]
                if not so or bad:
                    errors.append(f"{label} sameOutcome 字典中缺少充分理由：{bad or '空对象'}")
            elif not explained(so):
                errors.append(f"{label} sameOutcome 理由不足（写清为什么省略的无关轴不影响该分支结果）")
    elif not explained(row.get("reason")):
        errors.append(f"{label} {status} 理由不足（写清为什么该组合不受影响）")
    errors.extend(unknown_errors(row, label))
    for field in JUDGEMENT:
        value = row.get(field)
        if value in (None, "", []):
            continue
        if not isinstance(value, list):
            errors.append(f"{label} {field} 必须是数组")
    return errors


def default_errors(default, names, index):
    values = default.get("values") or {}
    errors = []
    if not values:
        errors.append(f"默认口径第 {index + 1} 条没有 values：至少限定一个轴取值")
    if [name for name in values if name not in names]:
        errors.append(f"默认口径第 {index + 1} 条引用了未声明的轴："
                      f"{[name for name in values if name not in names]}")
    if default.get("status") not in STATUSES:
        errors.append(f"默认口径第 {index + 1} 条 status 非法：{default.get('status')}")
    elif not explained(default.get("reason")):
        errors.append(f"默认口径第 {index + 1} 条理由不足")
    return errors + unknown_errors(default, f"默认口径第 {index + 1} 条")


def discovered_subtypes(run):
    if not run:
        return []
    run_path = Path(run)
    for rel in SUBTYPES_FILES:
        data = load(run_path, rel, required=False)
        if not isinstance(data, dict):
            continue
        rows = data.get("subtypes") if isinstance(data.get("subtypes"), list) else data.get("findings")
        if isinstance(rows, list):
            return [row for row in rows if isinstance(row, dict) and str(row.get("parent") or "").strip()]
    return []


def _raw_code(val):
    if isinstance(val, dict):
        return str(val.get("code") or val.get("label") or val.get("value") or "").strip()
    return str(val or "").strip()


def _subtype_mapped_values(entry, fallback_values=None):
    """解析 expansions[kind=subtype] 中的子类型取值及到决策表维度值的映射。"""
    raw_list = list((entry or {}).get("values") or fallback_values or [])
    raw_codes = [_raw_code(v) for v in raw_list if _raw_code(v)]
    value_map = (entry or {}).get("valueMap") if isinstance((entry or {}).get("valueMap"), dict) else {}
    equiv = (entry or {}).get("equivalenceClasses")
    if isinstance(equiv, list) and equiv:
        target_by_code = {}
        mapped_targets = []
        for cls in equiv:
            if not isinstance(cls, dict):
                continue
            label = str(cls.get("label") or cls.get("dimensionValue") or "").strip()
            codes = [_raw_code(c) for c in (cls.get("codes") or []) if _raw_code(c)]
            if label:
                mapped_targets.append(label)
                for code in codes:
                    target_by_code[code] = label
        if not raw_codes:
            raw_codes = list(target_by_code.keys())
        return raw_codes, mapped_targets, target_by_code, True

    target_by_code = {}
    mapped_targets = []
    for item in raw_list:
        if isinstance(item, dict):
            code = _raw_code(item)
            raw_target = item.get("dimensionValue") or value_map.get(code) or item.get("label") or code
        else:
            code = _raw_code(item)
            raw_target = value_map.get(code) or code
        targets = (
            [str(t).strip() for t in raw_target if str(t).strip()]
            if isinstance(raw_target, list)
            else ([str(raw_target).strip()] if str(raw_target).strip() else [])
        )
        if code and targets:
            target_by_code[code] = targets[0] if len(targets) == 1 else tuple(targets)
            mapped_targets.extend(targets)
    return raw_codes, mapped_targets, target_by_code, False


def _match_subtype_entry(item, declared):
    parent = str(item.get("parent") or "").strip()
    concept_key = str(item.get("conceptKey") or "").strip()
    aliases = {str(a).strip() for a in (item.get("aliases") or []) if str(a).strip()}
    candidates = [k for k in (parent, concept_key, *sorted(aliases)) if k]
    return next((declared[k] for k in candidates if k in declared), None)


def subtype_reconcile_errors(table, subtypes):
    if not subtypes:
        return []
    entries = table.get("expansions") or []
    declared = {}
    for entry in entries:
        if isinstance(entry, dict) and entry.get("kind") == "subtype":
            parent = str(entry.get("parent") or "").strip()
            if parent:
                declared[parent] = entry
    homes = value_homes(table)
    explicit_row_vals = {
        val
        for row in list(table.get("rows") or []) + list(table.get("defaults") or [])
        for val in (row.get("values") or {}).values()
    }
    covered_or_unknown_vals = {
        val
        for row in (table.get("rows") or [])
        if row.get("status") in ("covered", "unknown")
        for val in (row.get("values") or {}).values()
    }
    errors = []
    for item in subtypes:
        parent = str(item.get("parent") or "").strip()
        matched = _match_subtype_entry(item, declared)
        if matched is None:
            errors.append(
                f"探索发现的存量概念「{parent}」未在 decision-table.json 的 expansions[kind=subtype] 登记处理"
            )
            continue
        differs = str(item.get("differsIn") or "").strip().lower()
        must_split = bool(item.get("requiresSplit")) or differs in SPLIT_DIFFERS
        if differs == "out_of_scope":
            if explained(matched.get("sameOutcome")) or explained(matched.get("waiver")):
                errors.append(
                    f"存量概念「{parent}」标为 out_of_scope，禁止在 decision-table.json 的 subtype 中用 sameOutcome/waiver 掩盖，"
                    "必须保留真实 outOfScopeRef 并经人工确认/签署"
                )
            elif not str(matched.get("outOfScopeRef") or "").strip():
                errors.append(
                    f"存量概念「{parent}」标为 out_of_scope，decision-table.json 对应 subtype 记录必须写明与探索一致的 outOfScopeRef"
                )
            continue
        if must_split:
            if explained(matched.get("waiver")):
                errors.append(
                    f"存量概念「{parent}」在探索阶段已标为影响链路/状态（differsIn={item.get('differsIn') or 'flow_or_state'}），"
                    "禁止在 subtype 中用 waiver 跳过，必须把子类型写入决策表维度展开"
                )
                continue
            if explained(matched.get("sameOutcome")):
                errors.append(
                    f"存量概念「{parent}」在探索阶段已标为影响链路/状态（differsIn={item.get('differsIn') or 'flow_or_state'}），"
                    "禁止在 subtype 中用 sameOutcome 隐藏，必须把子类型写入决策表维度展开"
                )
                continue
            raw_codes, mapped_targets, target_by_code, uses_equiv = _subtype_mapped_values(
                matched, item.get("values")
            )
            item_codes = [_raw_code(v) for v in (item.get("values") or []) if _raw_code(v)]
            uncovered_codes = [c for c in item_codes if c not in target_by_code and c not in homes]
            if uncovered_codes:
                errors.append(
                    f"存量概念「{parent}」子类型尚未全部映射处理（未映射取值：{uncovered_codes}）"
                )
                continue
            unique_targets = list(dict.fromkeys(mapped_targets))
            missing = [v for v in unique_targets if v not in homes]
            if len(unique_targets) < 2 or missing:
                errors.append(
                    f"存量概念「{parent}」子类型尚未完整展开到决策表轴（missing={missing or 'mapped_values<2'}）"
                )
                continue
            distinct_mapped = {target_by_code[c] for c in raw_codes if c in target_by_code}
            if not uses_equiv and len(set(raw_codes)) >= 2 and (
                len(unique_targets) < len(set(raw_codes)) or len(distinct_mapped) < len(set(raw_codes))
            ):
                errors.append(
                    f"存量概念「{parent}」禁止把多个代码子类型多对一折叠为较少维度值"
                    f"（codes={raw_codes} -> dimensions={unique_targets}）；若确实同行为等价类，请用 equivalenceClasses 且保留不少于 2 类"
                )
                continue
            unjudged = [v for v in unique_targets if v not in explicit_row_vals]
            if unjudged:
                errors.append(
                    f"存量概念「{parent}」映射取值 {unjudged} 在决策表 rows/defaults 中没有任何显式裁定行"
                )
            elif len([v for v in unique_targets if v in covered_or_unknown_vals]) < 2 and len(unique_targets) >= 2:
                # 至少应有 >=2 个子类型取值进入 covered/unknown，避免仅保留 1 个取值而把其余全塞进 not_applicable
                non_na = [
                    v for v in unique_targets
                    if any(
                        r.get("status") != "not_applicable" and v in (r.get("values") or {}).values()
                        for r in (table.get("rows") or []) + (table.get("defaults") or [])
                    )
                ]
                if len(non_na) < 2:
                    errors.append(
                        f"存量概念「{parent}」已标为 flow_or_state，但实际超过 1 个有效子类型均未进入 covered/unknown 场景（{unique_targets}）"
                    )
    return errors


def table_errors(table, cases=None, require_subtype=False, subtypes=None):
    errors = axis_errors(table)
    names = names_of(table)
    if errors:
        return errors
    rows = table.get("rows") or []
    defaults = table.get("defaults") or []
    if not rows and not defaults:
        errors.append("决策表既没有行也没有默认口径")
    for index, row in enumerate(rows):
        errors.extend(row_errors(row, names, index))
    for index, default in enumerate(defaults):
        errors.extend(default_errors(default, names, index))
    combos = product(axes_of(table))
    valid = {axis["name"]: axis["values"] for axis in table.get(DIMENSIONS) or []}
    candidates = rows + defaults
    seen = {}
    for index, row in enumerate(rows):
        key = tuple(sorted((row.get("values") or {}).items()))
        if key in seen:
            errors.append(f"决策表行重复：{dict(key)}（第 {seen[key] + 1} 行与第 {index + 1} 行）")
        seen[key] = index
        for name, value in (row.get("values") or {}).items():
            if name in valid and value not in valid[name]:
                errors.append(f"决策表第 {index + 1} 行取值不在轴上：{name}={value}")
    for combo in combos:
        if pick(combo, candidates) is not None:
            continue
        tied = rivals(combo, candidates)
        if tied:
            errors.append(f"决策表组合有多个同级口径：{combo} → "
                          f"{[item.get('values') for item in tied]}；补一条更具体的行")
        else:
            errors.append(f"决策表组合未裁定：{combo}；写一行，或用 defaults 给维度级口径")
    errors.extend(expansion_errors(table, cases, require_subtype=require_subtype, subtypes=subtypes))
    errors.extend(subtype_reconcile_errors(table, subtypes))
    errors.extend(borrowed_coverage(table, subtypes))
    dim_tokens = sorted(
        {
            str(v).strip()
            for ax in (table.get(DIMENSIONS) or [])
            if isinstance(ax, dict)
            for v in (ax.get("values") or [])
            if len(str(v).strip()) >= 2
        },
        key=len,
        reverse=True,
    )
    by_expected = {}
    by_skeleton = {}
    guard_rows = 0
    defensive_rows = []
    for idx, row in enumerate(rows, 1):
        if row.get("status") != "covered":
            continue
        if row.get("guardBranch"):
            guard_rows += 1
        raw_exp = re.sub(r"\s+", " ", str(row.get("expected") or "").strip())
        if defensive_expectation_match(raw_exp):
            defensive_rows.append((idx, raw_exp))
        if raw_exp:
            by_expected[raw_exp] = by_expected.get(raw_exp, 0) + 1
            skel = raw_exp
            for tok in dim_tokens:
                skel = skel.replace(tok, "<V>")
            by_skeleton.setdefault(skel, []).append(raw_exp)
    if defensive_rows:
        errors.append(
            f"决策表有 {len(defensive_rows)} 行 covered 的 expected 包含逃避判定的元表述（如第 {defensive_rows[0][0]} 行「{defensive_rows[0][1][:30]}...」）："
            "covered 组合必须给出明确可验证的工作假设预期，不得把「确认前不采用唯一预期/待确认」写进正文预期；如无法定论请将代表组合标为 status=unknown 并汇总进待确认事项"
        )
    clones = [(cnt, exp) for exp, cnt in by_expected.items() if cnt >= 6] if len(rows) > 16 else []
    skel_clones = [(len(exps), exps[0]) for exps in by_skeleton.values() if len(exps) >= 6] if len(rows) > 16 else []
    clone_reasons = []
    if clones:
        cnt, sample = max(clones)
        clone_reasons.append(f"{cnt} 行 covered 的 expected 完全相同（「{sample[:36]}...」）")
    if skel_clones:
        cnt, sample = max(skel_clones)
        clone_reasons.append(f"{cnt} 行 covered 的 expected 模板骨架相同（「{sample[:36]}...」）")
    if guard_rows >= 8:
        clone_reasons.append(f"{guard_rows} 行 covered 标了 guardBranch=true（前置守卫分支不得按其余维度展开克隆）")
    if clone_reasons:
        errors.append(
            f"决策表存在疑似机械笛卡尔克隆（{'；'.join(clone_reasons)}）："
            "仅在特定前置条件才生效的条件轴或子类型请在维度上声明 activeWhen，"
            "并在非适用分支使用 sameOutcome 合并为单行"
        )
    covered = scenarios_of(table)
    if cases is not None:
        for scenario_id in sorted(covered):
            if not [row for row in cases if scenario_id in (row.get("scenarioIds")
                                                            or ([row["scenarioId"]] if row.get("scenarioId") else []))]:
                errors.append(f"决策表标 covered 的场景没有用例：{scenario_id}")
    return errors


def matches(combo, item):
    values = item.get("values") or {}
    return bool(values) and all(combo.get(name) == value for name, value in values.items())


def pick(combo, items):
    """少写轴就是管这一片：命中多条时更具体的优先，同级命中视为歧义。"""
    picked, best, ties = None, 0, 0
    for item in items:
        if not matches(combo, item):
            continue
        size = len(item.get("values") or {})
        if size > best:
            picked, best, ties = item, size, 1
        elif size == best:
            ties += 1
    return picked if ties == 1 else None


def rivals(combo, items):
    """命中最具体的那几条，用来解释「为什么这一格没裁定」。"""
    hit = [item for item in items if matches(combo, item)]
    if not hit:
        return []
    best = max(len(item.get("values") or {}) for item in hit)
    return [item for item in hit if len(item.get("values") or {}) == best]


def cells_of(table):
    """展开成完整笛卡尔积：最具体的行优先，未登记的格子由 defaults 兜底。"""
    candidates = list(table.get("rows") or []) + list(table.get("defaults") or [])
    cells, uncovered = [], []
    for combo in product(axes_of(table)):
        source = pick(combo, candidates)
        if source is None:
            uncovered.append(combo)
            continue
        cell = {"values": combo, "status": source.get("status")}
        if source.get("reason"):
            cell["reason"] = source["reason"]
        if source.get("risk"):
            cell["risk"] = source["risk"]
        if "affectsAcceptance" in source:
            cell["affectsAcceptance"] = source["affectsAcceptance"]
        if source.get("assumption"):
            cell["assumption"] = source["assumption"]
        cells.append(cell)
    return cells, uncovered


def unknown_combos(table, names):
    """决策表已登记的未定论组合，保留在矩阵分母中。"""
    cells, _ = cells_of(table)
    return {tuple(cell["values"].get(name) for name in names)
            for cell in cells if cell["status"] == "unknown"}


def requires_review(cell):
    return cell["status"] == "unknown" and cell.get("affectsAcceptance") is not False


def pending_review(table, cells=None):
    if cells is None:
        cells, _ = cells_of(table)
    sources = [(f"{TABLE}#/{key}/{index}", item)
               for key in ("rows", "defaults") for index, item in enumerate(table.get(key) or [])]
    refs = {id(item): ref for ref, item in sources}
    candidates = [item for _, item in sources]
    pending = {}
    for cell in cells:
        if requires_review(cell):
            source = pick(cell["values"], candidates)
            ref = refs[id(source)]
            pending[ref] = {"values": source["values"], "reason": source.get("reason"),
                            "risk": source.get("risk"), "sourceRef": ref}
    return list(pending.values())


def value_homes(table):
    """取值出现在哪些轴上。展开项点名的取值必须在轴上，才会进入分母。"""
    homes = {}
    for axis in table.get(DIMENSIONS) or []:
        for value in axis.get("values") or []:
            homes.setdefault(value, set()).add(axis.get("name"))
    return homes


def expansion_errors(table, cases=None, require_subtype=False, subtypes=None):
    """检查实际声明的展开项；启用代码探索时强制要求至少一条 subtype 核查记录。"""
    entries = table.get("expansions")
    if entries is None:
        if require_subtype:
            return ["已启用代码探索（存在 cases/exploration.md），decision-table.json 的 expansions 必须包含 subtype 记录（核查存量对象/操作/状态在源码中的枚举或实现子类型）"]
        return []
    if not isinstance(entries, list):
        return ["expansions 必须是数组"]
    seen_keys, valid_entries, errors = set(), [], []
    has_subtype = False
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            errors.append(f"展开项第 {index + 1} 条不是对象")
            continue
        kind = entry.get("kind")
        if kind not in EXPANSIONS:
            errors.append(f"展开项第 {index + 1} 条 kind 非法：{kind}（可用：{'、'.join(EXPANSIONS)}）")
            continue
        if kind == "subtype":
            has_subtype = True
        subject = (entry.get("parent") or entry.get("object") or entry.get("target")
                   or f"{entry.get('choice')}:{entry.get('cause')}" if not entry.get("waiver") else "")
        dedup_key = (kind, str(subject).strip())
        if dedup_key in seen_keys:
            errors.append(f"展开项重复：{kind}" + (f"（{dedup_key[1]}）" if dedup_key[1] else ""))
            continue
        seen_keys.add(dedup_key)
        valid_entries.append((kind, entry))
    if require_subtype and not has_subtype:
        errors.append("已启用代码探索（存在 cases/exploration.md），decision-table.json 的 expansions 必须包含 subtype 记录（核查存量对象/操作/状态在源码中的枚举或实现子类型）")
    homes = value_homes(table)
    known = scenario_ids(cases) if cases is not None else None
    out_of_scope_parents = set()
    for item in subtypes or []:
        if isinstance(item, dict) and str(item.get("differsIn") or "").strip().lower() == "out_of_scope":
            for key in (item.get("parent"), item.get("conceptKey"), *(item.get("aliases") or [])):
                k = str(key or "").strip()
                if k:
                    out_of_scope_parents.add(k)
    checkers = {"surface": lambda entry: surface_errors(entry, known),
                "subtype": lambda entry: subtype_errors(entry, homes, out_of_scope_parents=out_of_scope_parents),
                "both-arms": lambda entry: both_arms_errors(entry, table),
                "identity": lambda entry: identity_errors(entry, homes)}
    for kind, entry in valid_entries:
        waiver = entry.get("waiver")
        if explained(waiver):
            continue
        if str(waiver or "").strip():
            errors.append(f"展开项 {kind}：豁免未说明依据，写清查过什么；"
                          f"要展开就删掉 waiver，改成这一类的取值")
            continue
        errors.extend(checkers[kind](entry))
    return errors


def scenario_ids(cases):
    found = set()
    for row in cases or []:
        found.update(row.get("scenarioIds") or ([row["scenarioId"]] if row.get("scenarioId") else []))
    return found


def surface_errors(entry, known):
    """可见项各占一个场景，不乘进笛卡尔积。"""
    label = str(entry.get("object") or "").strip()
    items = entry.get("items")
    if not label:
        return ["展开项 surface：写 object，点名这个页面、弹窗或表单"]
    if not isinstance(items, list) or not items:
        return [f"展开项 surface：{label} 的每条文案、说明、可填字段、字数和按钮各写 {{name, scenario}}"]
    errors, seen = [], {}
    for index, item in enumerate(items):
        name = str(item.get("name") or "").strip() if isinstance(item, dict) else ""
        scenario = str(item.get("scenario") or "").strip() if isinstance(item, dict) else ""
        if not name or not scenario:
            errors.append(f"展开项 surface：{label} 第 {index + 1} 项要写 name 和 scenario")
            continue
        seen.setdefault(scenario, []).append(name)
        if known is not None and scenario not in known:
            errors.append(f"展开项 surface：场景 {scenario} 没有用例（{name}）")
    for scenario, names in sorted(seen.items()):
        if len(names) > 1:
            errors.append(f"展开项 surface：场景 {scenario} 同时负责 {'、'.join(names)}；每一项单独一个场景")
    return errors


def subtype_errors(entry, homes, out_of_scope_parents=None):
    parent = str(entry.get("parent") or "").strip()
    evidence = str(entry.get("evidence") or "").strip()
    raw_codes, mapped_targets, _, _ = _subtype_mapped_values(entry)
    who = parent or "未命名"
    if not parent:
        return ["展开项 subtype：写 parent，点名被拆开的那个对象"]
    if not evidence:
        return [f"展开项 subtype：{who} 写 evidence，文件:行号，或用「检索无命中」开头并写检索范围"]
    if evidence.startswith("检索无命中"):
        present = list(dict.fromkeys(mapped_targets)) or [parent]
        return [f"展开项 subtype：取值不在任何维度上：{value}；把它留在轴上"
                for value in present if value not in homes]
    if not _file_ref(evidence):
        return [f"展开项 subtype：{who} 的 evidence 要写 文件:行号，或用「检索无命中」开头"]
    unique_targets = list(dict.fromkeys(mapped_targets))
    if len(raw_codes) < 2 and len(unique_targets) < 2:
        return [f"展开项 subtype：{who} 已给出代码定位（{evidence}），必须至少列出 2 个子类型 values 并写入轴；若代码拆了但本需求下路径/前置/记录完全一致，仍须先列出 values 再写 sameOutcome"]
    if (
        str(entry.get("outOfScopeRef") or "").strip()
        and out_of_scope_parents
        and parent in out_of_scope_parents
        and explained(entry.get("note") or entry.get("sameFlowReason") or entry.get("reason"))
    ):
        return []
    if explained(entry.get("sameOutcome")):
        return []
    return [f"展开项 subtype：取值不在任何维度上：{value}；加进轴，每个取值单独写场景"
            for value in unique_targets if value not in homes]


def _file_ref(evidence):
    path, _, line = evidence.rpartition(":")
    return bool(path.strip()) and line.strip().isdigit()


def both_arms_errors(entry, table):
    valid = {axis.get("name"): set(axis.get("values") or []) for axis in table.get(DIMENSIONS) or []}
    choice = entry.get("choice")
    cause = entry.get("cause")
    arms = list(entry.get("arms") or [])
    if choice not in valid:
        return [f"展开项 both-arms：choice 要是一条轴的名字：{choice}"]
    missing = [arm for arm in arms if arm not in valid[choice]]
    errors = []
    if len(arms) < 2 or missing:
        errors.append(f"展开项 both-arms：arms 要是轴「{choice}」上至少两个取值"
                      + (f"，缺：{'、'.join(missing)}" if missing else ""))
    cause_axes = [name for name, values in valid.items() if cause in values and name != choice]
    if not cause_axes:
        errors.append(f"展开项 both-arms：cause「{cause}」要写在与「{choice}」不同的轴上，"
                      f"选择和原因才会交叉出格子")
    return errors


def identity_errors(entry, homes):
    target = str(entry.get("target") or "").strip()
    values = list(entry.get("values") or [])
    who = target or "未命名"
    errors = []
    if not target:
        errors.append("展开项 identity：写 target，点名被找回的原对象")
    if len(values) < 2:
        errors.append(f"展开项 identity：{who} 的 values 至少两个，按来源定义会改变结果的定位状态")
    errors.extend(f"展开项 identity：取值不在任何维度上：{value}；加进轴，每个取值单独写场景"
                  for value in values if value not in homes)
    return errors


def _same_outcome_covers(same_outcome, omitted_axes):
    if not omitted_axes:
        return True, []
    if isinstance(same_outcome, dict):
        missing = [ax for ax in sorted(omitted_axes) if not explained(same_outcome.get(ax))]
        return not missing, missing
    if explained(same_outcome):
        text = str(same_outcome)
        missing = [ax for ax in sorted(omitted_axes) if ax not in text]
        return not missing, missing
    return False, sorted(omitted_axes)


def _normalize_active_when(spec):
    if isinstance(spec, dict) and spec:
        return [spec]
    if isinstance(spec, list):
        return [item for item in spec if isinstance(item, dict) and item]
    return []


def _axis_active_when(table):
    """收集每个维度上声明的 activeWhen 条件（来自维度自身或对应 expansions[kind=subtype]）。"""
    homes = value_homes(table)
    out = {}
    for axis in table.get(DIMENSIONS) or []:
        if not isinstance(axis, dict) or not axis.get("name"):
            continue
        conds = _normalize_active_when(axis.get("activeWhen"))
        if conds:
            out.setdefault(axis["name"], []).extend(conds)
    for entry in table.get("expansions") or []:
        if not isinstance(entry, dict) or entry.get("kind") != "subtype":
            continue
        conds = _normalize_active_when(entry.get("activeWhen"))
        if not conds:
            continue
        _, mapped_targets, _, _ = _subtype_mapped_values(entry)
        for val in mapped_targets:
            for ax in homes.get(val, ()):
                out.setdefault(ax, []).extend(conds)
    return out


def _row_could_be_active(row_values, cond_list):
    """当 row_values 与任一 activeWhen 条件不冲突时返回 True；全部条件被显式取值否定时返回 False。"""
    if not cond_list:
        return True
    row_values = row_values or {}
    for cond in cond_list:
        compatible = True
        for key, wanted in cond.items():
            if key not in row_values:
                continue
            allowed = wanted if isinstance(wanted, list) else [wanted]
            if row_values[key] not in allowed:
                compatible = False
                break
        if compatible:
            return True
    return False


def _strict_subject_axes(table):
    return {
        axis.get("name")
        for axis in (table.get(DIMENSIONS) or [])
        if isinstance(axis, dict) and (axis.get("collapsible") is False or axis.get("family") == "subject")
    }


def non_collapsible_axes(table, subtypes=None):
    """操作主体轴（family=subject / collapsible=false）或对应流转/状态差异子类型的轴，在非前置阻断分支上不可折叠。"""
    locked = _strict_subject_axes(table)
    if subtypes:
        homes = value_homes(table)
        declared = {
            str(entry.get("parent") or "").strip(): entry
            for entry in (table.get("expansions") or [])
            if isinstance(entry, dict) and entry.get("kind") == "subtype" and str(entry.get("parent") or "").strip()
        }
        split_values = set()
        for item in subtypes:
            differs = str(item.get("differsIn") or "").strip().lower()
            if bool(item.get("requiresSplit")) or differs in SPLIT_DIFFERS:
                matched = _match_subtype_entry(item, declared)
                _, mapped_targets, _, _ = _subtype_mapped_values(matched, item.get("values"))
                split_values.update(mapped_targets)
                for v in item.get("values") or []:
                    code = _raw_code(v)
                    if code:
                        split_values.add(code)
        for val in split_values:
            locked.update(homes.get(val, set()))
    return locked


def _locked_for_source(source, locked_axes, strict_axes, active_when_map):
    if source.get("guardBranch"):
        return set()
    row_vals = source.get("values") or {}
    active = set()
    for ax in locked_axes:
        if ax in strict_axes:
            active.add(ax)
            continue
        conds = active_when_map.get(ax)
        if not conds or _row_could_be_active(row_vals, conds):
            active.add(ax)
    return active


def borrowed_coverage(table, subtypes=None):
    """一个场景不能无依据同时顶替同轴的互斥取值；使用 sameOutcome 收敛无关轴时，必须逐轴显式说明。"""
    cells, _ = cells_of(table)
    candidates = list(table.get("rows") or []) + list(table.get("defaults") or [])
    locked_axes = non_collapsible_axes(table, subtypes)
    strict_axes = _strict_subject_axes(table)
    active_when_map = _axis_active_when(table)
    by_scenario = {}
    exempt_axes = {}
    errors = []
    seen_row_errors = set()
    for cell in cells:
        if cell.get("status") != "covered":
            continue
        source = pick(cell["values"], candidates) or {}
        omitted = sorted(set(names_of(table)) - set((source.get("values") or {}).keys()))
        if omitted and "sameOutcome" in source:
            row_locked = _locked_for_source(source, locked_axes, strict_axes, active_when_map)
            blocked_locked = sorted(set(omitted) & row_locked)
            if blocked_locked:
                row_key = ("locked", tuple(sorted((source.get("values") or {}).items())), tuple(blocked_locked))
                if row_key not in seen_row_errors:
                    seen_row_errors.add(row_key)
                    errors.append(
                        f"决策表行 {source.get('values')} 不得在非前置拦截分支（未标 guardBranch=true 且未在对应轴声明 activeWhen）用 sameOutcome 省略主体/流转子类型轴：{blocked_locked}（若该轴仅在特定前置条件触发，请声明 activeWhen）"
                    )
                continue
            ok, missing = _same_outcome_covers(source.get("sameOutcome"), omitted)
            if not ok:
                row_key = (tuple(sorted((source.get("values") or {}).items())), tuple(missing))
                if row_key not in seen_row_errors:
                    seen_row_errors.add(row_key)
                    errors.append(
                        f"决策表行 {source.get('values')} 省略了轴 {omitted}，sameOutcome 必须逐轴点名并说明不受影响：{missing}")
                continue
        allow_omitted = bool(omitted and "sameOutcome" in source)
        for scenario_id in source.get("scenarios") or []:
            by_scenario.setdefault(scenario_id, []).append(cell["values"])
            if allow_omitted:
                exempt_axes.setdefault(scenario_id, set()).update(omitted)
    for scenario_id, combos in sorted(by_scenario.items()):
        allowed = exempt_axes.get(scenario_id, set())
        for name in names_of(table):
            if name in allowed:
                continue
            present = sorted({combo.get(name) for combo in combos if combo.get(name) is not None})
            if len(present) <= 1:
                continue
            errors.append(
                f"场景 {scenario_id} 同时覆盖互斥取值 {name}={'、'.join(present)}；"
                f"每个取值单独写场景，或在该行声明 sameOutcome 逐轴说明为什么「{name}」不影响该分支结果")
            break
    return errors


def scenarios_of(table):
    found = set()
    for row in table.get("rows") or []:
        found.update(row.get("scenarios") or [])
    return found


def case_map(run):
    path = Path(run) / "cases/cases.json"
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    cases = data.get("cases") if isinstance(data, dict) else data
    mapping = {}
    for case in cases or []:
        listed = case.get("scenarioIds") or ([case["scenarioId"]] if case.get("scenarioId") else [])
        for scenario_id in listed:
            mapping.setdefault(scenario_id, []).append(case["caseId"])
    return mapping


def matrix(table, mapping):
    """把裁定的结果投影成矩阵；covered 格附上真正引用这些场景的用例。"""
    cells, uncovered = cells_of(table)
    candidates = list(table.get("rows") or []) + list(table.get("defaults") or [])
    for cell in cells:
        if cell["status"] != "covered":
            continue
        source = pick(cell["values"], candidates) or {}
        cell["caseIds"] = sorted({case_id
                                  for scenario_id in source.get("scenarios") or []
                                  for case_id in (mapping or {}).get(scenario_id, [])})
    fingerprint = hashlib.sha256(json.dumps(table, sort_keys=True, ensure_ascii=False,
                                            separators=(",", ":")).encode("utf-8")).hexdigest()
    # 形态族声明随投影走：矩阵是决策表的影子，family/axes 只能从表上读。
    dimensions = []
    for axis in table.get(DIMENSIONS) or []:
        item = {"name": axis["name"], "values": axis["values"]}
        if axis.get("family"):
            item["family"] = axis["family"]
        dimensions.append(item)
    return {
        "schemaVersion": 1,
        "dimensions": dimensions,
        "axes": table.get("axes") or {},
        "note": f"由 {TABLE} 展开，sha256={fingerprint[:16]}；不要手改，改决策表后重新 expand",
        "cells": cells,
    }, uncovered


def blocking(table, run=None, *, include_cases=True):
    cases = None
    require_subtype = False
    subtypes = []
    baseline_errors = []
    if run:
        run_path = Path(run)
        path = run_path / "cases/cases.json"
        if include_cases and path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            cases = data.get("cases") if isinstance(data, dict) else data
        manifest = load(run_path, "manifest.json", required=False) or {}
        if (run_path / "cases/exploration.md").is_file() and manifest.get("explorationMode") != "none":
            require_subtype = True
        subtypes = discovered_subtypes(run_path)
        if manifest.get("explorationMode") != "none":
            baseline_errors = verify_subtypes(run_path, subtypes)
    return table_errors(table, cases, require_subtype=require_subtype, subtypes=subtypes) + baseline_errors


def command_check(run):
    table = load(run, TABLE)
    errors = blocking(table, run)
    cells, uncovered = cells_of(table)
    counts = {status: len([cell for cell in cells if cell["status"] == status]) for status in STATUSES}
    unknowns = [cell for cell in cells if cell["status"] == "unknown"]
    report = {
        "status": "BLOCKED" if errors else "PASSED",
        "cells": len(cells) + len(uncovered),
        "counts": counts,
        "unregistered": uncovered,
        "pendingReview": pending_review(table, cells),
        "folded": [{"values": cell["values"], "assumption": cell.get("assumption"),
                    "reason": cell.get("reason")}
                   for cell in unknowns if cell.get("affectsAcceptance") is False],
        "errors": errors,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if not errors else 2


def assumptions_note(cells):
    """记录已确认不影响验收的组合及临时口径。"""
    folded = [cell for cell in cells
              if cell["status"] == "unknown" and cell.get("affectsAcceptance") is False]
    lines = ["# 合并口径", "",
             f"由 `{TABLE}` 生成。这些临时口径仅用于不影响本轮验收判定的组合。", ""]
    if not folded:
        return lines + ["本轮没有需要合并口径的未规定组合。", ""]
    lines += ["| 组合 | 采用口径 | 来源未规定的原因 |", "| --- | --- | --- |"]
    for cell in folded:
        combo = " × ".join(str(value) for value in cell["values"].values())
        lines.append(f"| {combo} | {cell['assumption']} | {cell.get('reason') or ''} |")
    return lines + [""]


def write_assumptions(run, cells):
    path = Path(run) / ASSUMPTIONS
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(assumptions_note(cells)), encoding="utf-8")
    return path


def command_expand(run):
    table = load(run, TABLE)
    errors = blocking(table, run)
    mapping = case_map(run)
    if mapping is None:
        errors.append("缺少 cases/cases.json：先按决策表生成用例，再展开覆盖矩阵")
    if errors:
        print(json.dumps({"status": "BLOCKED", "errors": errors}, ensure_ascii=False, indent=2))
        return 2
    produced, _ = matrix(table, mapping)
    empty = [cell["values"] for cell in produced["cells"]
             if cell["status"] == "covered" and not cell.get("caseIds")]
    if empty:
        print(json.dumps({"status": "BLOCKED",
                          "errors": [f"covered 组合没有用例：{values}" for values in empty]},
                         ensure_ascii=False, indent=2))
        return 2
    path = Path(run) / MATRIX
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(produced, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    note = write_assumptions(run, produced["cells"])
    print(json.dumps({"status": "PASSED", "matrix": str(path), "cells": len(produced["cells"]),
                      "assumptions": str(note)}, ensure_ascii=False))
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("check", "expand"))
    parser.add_argument("run_dir", type=Path)
    args = parser.parse_args()
    run = args.run_dir.resolve()
    try:
        if args.command == "check":
            return command_check(run)
        return command_expand(run)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(json.dumps({"status": "BLOCKED", "errors": [str(exc)]}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
