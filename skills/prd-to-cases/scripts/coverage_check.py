#!/usr/bin/env python3
"""用例覆盖自检：AC→场景→用例→断言、PRD 规则→义务→用例、通用形态轴、组合矩阵定论、
量词双向口径，并算出加权覆盖率。历史标题差异按需提示。

在展示门禁之前运行；发现问题退出码 2（BLOCKED）。
"""
import argparse
import hashlib
import json
import re
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'argus' / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from case_contract import defensive_expectation_match, validate_steps
import decision_table

NUMBERED = re.compile(r'^\s*(\d+(?:\.(\d+))*)[.、]\s+(\S.*)$')
REF = re.compile(r'^(.{1,300}?):(\d+)(?:-(\d+))?$')
ACCEPTED = {'covered', 'not_applicable', 'out_of_scope', 'unknown', 'gap'}
SETTLED = {'covered', 'not_applicable', 'out_of_scope'}
RULE_DISPOSITIONS = {'covered_elsewhere', 'duplicate', 'not_applicable', 'out_of_scope'}
HARD_CELLS = 1200
MAX_ACS_PER_SCENARIO = 3
ALLOW_LARGE_FLAG = '--allow-large-matrix'

DEFAULT_THRESHOLDS = {'ruleCoverage': 0.9, 'matrixCoverage': 0.9, 'score': 0.9}
PART_LABELS = {'rule': '规则-义务', 'matrix': '组合矩阵'}


def load(path, label, required=True):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        if required:
            print(f'BLOCKED: 缺少 {label}（{path.name}）')
            raise SystemExit(2)
        return None


def rules(path):
    """抽取编号规则行；跳过无句读的章节标题。"""
    found = []
    for number, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
        match = NUMBERED.match(line)
        if not match:
            continue
        text = match.group(3).strip()
        if len(text) < 20 and not re.search(r'[。；]', text):
            continue
        found.append((number, f'{match.group(1)} {text}'))
    return found


def rule_texts(cases_dir):
    """冻结的需求文本快照：sources/prd*.md、sources/prd*.txt 与 source-collection/*/normalized.txt。"""
    sources = cases_dir / 'sources'
    found = sorted(sources.glob('prd*.md')) + sorted(sources.glob('prd*.txt'))
    found += sorted((cases_dir / 'source-collection').glob('*/normalized.txt'))
    return [path for path in found if path.is_file()]


def text_key(cases_dir, path):
    return path.relative_to(cases_dir).as_posix()


def points_to(ref, cases_dir, path):
    key = text_key(cases_dir, path)
    return ref == path.name or ref.endswith('/' + key) or ref == key or (
        path.parent.name == 'sources' and ref.endswith('/' + path.name))


def refs(unit, cases_dir, path):
    """evidenceRef → 指向该需求文本的 [(start, end)]。"""
    spans = []
    for part in str(unit.get('evidenceRef') or '').split(';'):
        match = REF.match(part.strip())
        if not match or not points_to(match.group(1), cases_dir, path):
            continue
        start = int(match.group(2))
        spans.append((start, int(match.group(3) or start)))
    return spans


_EXPLICIT_AC_RE = re.compile(r'(?:^|\|\s*|\t)\s*(AC-[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)+)\b', re.MULTILINE)


def explicit_prd_acs(run):
    """PRD 冻结文本里显式写出的 AC 编号（如 AC-6.1-01），按出现顺序去重。"""
    found = []
    for path in rule_texts(run / 'cases'):
        for ac_id in _EXPLICIT_AC_RE.findall(path.read_text(encoding='utf-8', errors='ignore')):
            if ac_id not in found:
                found.append(ac_id)
    return found


MAX_MERGED_UNITS = 5
MIN_REASON_CHARS = 8


def merge_reason_gaps(merges, label):
    """merges: [(对象 ID, 合并理由)] → (gaps, 理由不合格的对象 ID)。理由须具体（不少于 8 字）且不得在多处合并间复用同一句。"""
    gaps = []
    bad = set()
    seen = {}
    for owner, reason in merges:
        text = str(reason or '').strip()
        if not text:
            gaps.append(f'{label} {owner} 有合并但缺少 mergeReason')
        elif len(text) < MIN_REASON_CHARS:
            gaps.append(f'{label} {owner} 的 mergeReason 过短（不少于 {MIN_REASON_CHARS} 字），须说明为何无法独立验证')
        elif text in seen:
            gaps.append(f'{label} {owner} 与 {seen[text]} 复用同一句 mergeReason，每处合并须给出各自的依据')
        else:
            seen[text] = owner
            continue
        bad.add(owner)
    return gaps, bad


def collected_unit_gaps(cases_dir, impact_units):
    """来源采集里判为 covered 的单元必须原样进入影响分析，或被某个单元以 mergedUnitIds + mergeReason 显式合并。"""
    kept = {u.get('unitId') for u in impact_units if isinstance(u, dict)}
    merged = {}
    gaps = []
    merging = [u for u in impact_units if isinstance(u, dict) and u.get('mergedUnitIds')]
    reason_gaps, bad = merge_reason_gaps([(u.get('unitId'), u.get('mergeReason')) for u in merging], '来源单元')
    gaps.extend(reason_gaps)
    for unit in merging:
        if len(unit['mergedUnitIds']) > MAX_MERGED_UNITS:
            gaps.append(f'来源单元 {unit.get("unitId")} 合并了 {len(unit["mergedUnitIds"])} 个采集单元，'
                        f'超过 {MAX_MERGED_UNITS} 个；按独立规则和原表行拆回')
        elif unit.get('unitId') not in bad:
            for uid in unit['mergedUnitIds']:
                merged[uid] = unit.get('unitId')
    lost = []
    for path in sorted((cases_dir / 'source-collection').glob('*/units.json')):
        rows = json.loads(path.read_text(encoding='utf-8'))
        rows = rows.get('units', []) if isinstance(rows, dict) else rows
        for row in rows:
            if isinstance(row, dict) and row.get('disposition') == 'covered':
                uid = row.get('unitId')
                if uid not in kept and uid not in merged:
                    lost.append(uid)
    if lost:
        gaps.append(f'来源采集判为 covered 的 {len(lost)} 个单元未进入 impact-analysis.sourceUnits，'
                    f'也未被 mergedUnitIds 显式合并：{lost[:8]}{" …" if len(lost) > 8 else ""}；'
                    '保留原 unitId，或在合并单元写 mergedUnitIds 与 mergeReason')
    return gaps


def explicit_ac_merge_gaps(scenarios, explicit_ids):
    """PRD 显式 AC 默认一个场景一条；同一场景绑定多条显式 AC 时必须写 mergeReason。"""
    explicit = set(explicit_ids)
    gaps = []
    merges = []
    for scenario in scenarios or []:
        if not isinstance(scenario, dict):
            continue
        bound = [a for a in dict.fromkeys(scenario.get('acIds') or []) if a in explicit]
        if len(bound) < 2:
            continue
        if not str(scenario.get('mergeReason') or '').strip():
            gaps.append(f'场景 {scenario.get("scenarioId")} 合并了 {len(bound)} 条 PRD 显式 AC {bound} 但缺少 mergeReason；'
                        '显式 AC 默认一条一个场景，确需合并时写明为何无法独立验证')
        else:
            merges.append((scenario.get('scenarioId'), scenario.get('mergeReason')))
    return gaps + merge_reason_gaps(merges, '场景')[0]


def title_key(text):
    text = re.sub(r'（续）\s*$', '', str(text or ''))
    return re.sub(r'\s+', '', text)


def review_titles(path):
    """历史评审表的用例标题：兼容「用例主表」与「主表」两种表名。"""
    from openpyxl import load_workbook
    book = load_workbook(path, read_only=True)
    try:
        name = next((n for n in ('用例主表', '主表') if n in book.sheetnames), book.sheetnames[0])
        rows = book[name].iter_rows(values_only=True)
        header = next(rows, ())
        column = next((i for i, cell in enumerate(header) if str(cell or '').strip() in ('用例标题', '标题')), 1)
        return [row[column] for row in rows if len(row) > column and row[column]]
    finally:
        book.close()


def expand_cells(data, names):
    """把 coveredBy 紧凑写法展开成 cells：一条用例只需声明它覆盖的取值组合。

    支持 `{"caseIds": ["CASE-X"], "values": {"维度": ["取值A", "取值B"], ...}}`，
    未列出的维度视为取全部取值；多个条目命中同一格时合并 caseIds。
    """
    cells, problems = [], []
    merged = {}
    for group in data.get('coveredBy') or []:
        owners = group.get('caseIds') or []
        values = group.get('values') or {}
        if not owners:
            problems.append('coveredBy 条目缺 caseIds')
            continue
        unknown = [name for name in values if name not in names]
        if unknown:
            problems.append(f'coveredBy 引用了未声明的维度 {unknown}')
            continue
        picks = []
        for name in names:
            picked = values.get(name)
            if picked is None:
                picks.append([d['values'] for d in data['dimensions'] if d['name'] == name][0])
            else:
                picks.append([picked] if isinstance(picked, str) else list(picked))
        for combo in _product(picks):
            merged.setdefault(tuple(combo), []).extend(owners)
    for combo, owners in merged.items():
        cells.append({'values': dict(zip(names, combo)), 'status': 'covered', 'caseIds': sorted(set(owners))})
    cells.extend(data.get('cells') or [])
    return cells, problems


def _feature_key(name):
    text = str(name or '').strip().removesuffix('.xlsx')
    text = re.sub(r'[(（]V[^)）]*[)）]$', '', text)
    text = re.sub(r'用例$', '', text)
    return re.sub(r'\s+', '', text)


def scenario_granularity_gaps(scenarios, cases=None):
    """防止把多条互不依赖的 AC 打包进同一场景或用例，并拦截机械笛卡尔克隆。"""
    gaps = []
    scen_acs = {}
    oversized_scenarios = set()
    scen_by_title = {}
    scen_by_expected = {}
    for scenario in scenarios or []:
        if not isinstance(scenario, dict):
            continue
        sid = scenario.get('scenarioId') or '<no-id>'
        unique_acs = list(dict.fromkeys(scenario.get('acIds') or []))
        scen_acs[sid] = unique_acs
        if len(unique_acs) > MAX_ACS_PER_SCENARIO:
            oversized_scenarios.add(sid)
            gaps.append(
                f'场景 {sid} 打包了 {len(unique_acs)} 条验收标准（上限 {MAX_ACS_PER_SCENARIO}），'
                '请按「一个标题只回答一个结果」拆分为独立场景与用例')
        exp_raw = str(scenario.get('expected') or '').strip()
        if defensive_expectation_match(exp_raw):
            gaps.append(
                f'场景 {sid} 预期包含逃避判定的元表述（「{defensive_expectation_match(exp_raw)}」）：'
                '请按主干规则或基线工作假设给出可判定预期，并将分歧汇总至待确认事项')
        tkey = title_key(scenario.get('title') or '')
        ekey = title_key(exp_raw)
        if tkey:
            scen_by_title.setdefault(tkey, []).append((sid, str(scenario.get('title') or '').strip(), ekey))
        if len(ekey) >= 12:
            scen_by_expected.setdefault(ekey, []).append((sid, exp_raw))
    for tkey, items in sorted(scen_by_title.items()):
        if len(items) < 2:
            continue
        same_exp = len({item[2] for item in items if item[2]}) <= 1
        if len(items) >= 3 or same_exp:
            ids = [item[0] for item in items]
            gaps.append(
                f'场景存在重复标题克隆（「{items[0][1]}」重复 {len(items)} 次：{ids[:4]}）：'
                '请勿将仅在特定条件生效的枚举全局笛卡尔乘成克隆场景，应在决策表声明 activeWhen 并用 sameOutcome 收敛非适用分支')
    for ekey, items in sorted(scen_by_expected.items()):
        if len(items) >= 6:
            ids = [item[0] for item in items]
            gaps.append(
                f'场景存在大量相同预期克隆（{len(items)} 个场景共享一致预期「{items[0][1][:28]}」：{ids[:4]}）：'
                '请收敛无差异正交维度或把共同待决问题合并为单一代表项，禁止批量派生等价伪场景')

    case_by_title = {}
    for case in cases or []:
        if not isinstance(case, dict):
            continue
        cid = case.get('caseId') or '<no-id>'
        sids = list(dict.fromkeys(case.get('scenarioIds') or []))
        if not (len(sids) <= 1 and any(sid in oversized_scenarios for sid in sids)):
            case_acs = list(dict.fromkeys(ac for sid in sids for ac in scen_acs.get(sid, [])))
            if len(case_acs) > MAX_ACS_PER_SCENARIO:
                gaps.append(
                    f'用例 {cid} 合并了 {len(case_acs)} 条验收标准（上限 {MAX_ACS_PER_SCENARIO}），'
                    '请按「一个标题只回答一个结果」拆分为独立用例')
        for idx, item in enumerate(case.get('assertions') or [], 1):
            exp_val = str(item.get('expected') or '') if isinstance(item, dict) else str(item)
            matched = defensive_expectation_match(exp_val)
            if matched:
                gaps.append(
                    f'用例 {cid} assertions[{idx}] 包含逃避判定的元表述（「{matched}」）：'
                    '必须写出明确可判定的业务预期')
        tkey = title_key(case.get('title') or '')
        if tkey:
            exp_text = '|'.join(str(a.get('expected') or '') for a in (case.get('assertions') or []) if isinstance(a, dict))
            case_by_title.setdefault(tkey, []).append((cid, str(case.get('title') or '').strip(), title_key(exp_text)))
    for tkey, items in sorted(case_by_title.items()):
        if len(items) < 2:
            continue
        same_exp = len({item[2] for item in items if item[2]}) <= 1
        if len(items) >= 3 or same_exp:
            cids = [item[0] for item in items]
            gaps.append(
                f'用例存在重复标题克隆（「{items[0][1]}」重复 {len(items)} 次：{cids[:4]}）：'
                '请核对是否由决策表正交轴机械相乘导致，删去重复克隆或明确区分各自测试条件与标题')
    return gaps


def latest_approved_review(run):
    """在同项目内按功能和人工评审时间匹配历史评审表。"""
    if run.parent.name != 'runs':
        return None
    manifest = load(run / 'manifest.json', 'manifest.json', required=False) or {}
    feature = _feature_key((manifest.get('scope') or {}).get('feature'))
    feature_keys = {feature} if feature else {_feature_key(p.name) for p in run.glob('deliverables/*.xlsx')}
    feature_keys.discard('')
    if not feature_keys:
        return None
    candidates = []
    for sibling in run.parent.iterdir():
        if not sibling.is_dir() or sibling.is_symlink() or sibling == run:
            continue
        try:
            history = load(sibling / 'manifest.json', 'manifest.json', required=False) or {}
            review = (history.get('gates') or {}).get('humanCaseReview') or {}
            if review.get('status') != 'PASSED':
                continue
            old_feature = _feature_key((history.get('scope') or {}).get('feature'))
            if old_feature and old_feature not in feature_keys:
                continue
            delivered = [p for p in sibling.glob('deliverables/*.xlsx') if _feature_key(p.name) in feature_keys]
            if not old_feature and not delivered:
                continue
            approved_hash = (review.get('artifactHashes') or {}).get('cases/cases.xlsx')
            files = [sibling / 'cases/cases.xlsx', *delivered] if approved_hash else delivered
            for xlsx in files:
                if not xlsx.is_file() or not xlsx.resolve().is_relative_to(sibling):
                    continue
                if approved_hash and hashlib.sha256(xlsx.read_bytes()).hexdigest() != approved_hash:
                    continue
                reviewed_at = review.get('reviewedAt')
                timestamp = datetime.fromisoformat(reviewed_at).timestamp() if reviewed_at else xlsx.stat().st_mtime
                candidates.append((timestamp, xlsx))
                break
        except (AttributeError, OSError, TypeError, ValueError):
            continue
    return max(candidates)[1] if candidates else None


def history_hints(run, cases, previous, latest_approved, warnings):
    if not previous and not latest_approved:
        return None
    try:
        workbook = Path(previous).resolve() if previous else latest_approved_review(run)
        if workbook is None:
            warnings.append('未找到同范围且人工评审通过的历史表，可指定 --previous')
            return None
        old = {title_key(t) for t in review_titles(workbook)} - {''}
    except Exception as exc:  # 评审参考的读取失败与本轮覆盖校验独立
        warnings.append(f'历史评审表读取失败：{exc}')
        return None
    new = {title_key(case.get('title')) for case in cases} - {''}
    return {'baseline': str(workbook), 'onlyPrevious': sorted(old - new), 'onlyCurrent': sorted(new - old)}


def rule_line_gaps(run, impact, ac_ids, lenient_rules=False):
    """需求文本编号规则行 → 来源单元 → 义务 → AC 的追溯链；只依赖冻结前产物，--draft 与用例门禁共用。"""
    cases_dir = run / 'cases'
    gaps = []
    warnings = []
    rule_notes = (load(cases_dir / 'rule-coverage.json', 'cases/rule-coverage.json', required=False) or {}).get('lines') or {}
    for line, note in rule_notes.items():
        if not re.fullmatch(r'(?:.+:)?\d+', str(line)):
            gaps.append(f'rule-coverage.json 行号非法：{line}')
            continue
        if note.get('disposition') not in RULE_DISPOSITIONS:
            gaps.append(f'rule-coverage.json 处置非法：{line} disposition={note.get("disposition")}')
        elif not (note.get('reason') or '').strip():
            gaps.append(f'rule-coverage.json 缺理由：{line}')

    units = impact.get('sourceUnits') or []
    obligations = {o['obligationId']: o for o in impact.get('obligations') or []}

    texts = rule_texts(cases_dir)
    checked = [path for path in texts if any(refs(u, cases_dir, path) for u in units)]
    if not texts:
        gaps.append('没有可核对规则行的需求文本（cases/sources/prd*.md、prd*.txt 或 source-collection/*/normalized.txt）')
    elif not checked:
        gaps.append('来源单元的 evidenceRef 没有指向任何冻结需求文本：'
                    + '、'.join(text_key(cases_dir, path) for path in texts))
    for index, path in enumerate(checked):
        label = text_key(cases_dir, path)
        for line, text in rules(path):
            if f'{label}:{line}' in rule_notes or (index == 0 and str(line) in rule_notes):
                continue
            sink = warnings if lenient_rules else gaps
            covering = [u for u in units if any(a <= line <= b for a, b in refs(u, cases_dir, path))]
            if not covering:
                sink.append(f'规则行未被来源单元覆盖：{label}:{line} {text[:40]}')
                continue
            if not any(u.get('disposition') in SETTLED for u in covering):
                sink.append(f'规则行未定论（{covering[0].get("disposition")}）：{label}:{line} {text[:40]}')
                continue
            if not any(u.get('disposition') == 'covered' for u in covering):
                continue
            linked = [o for u in covering for o in (u.get('obligationIds') or [])]
            if not linked:
                sink.append(f'规则已覆盖但无义务：{label}:{line} {text[:40]}')
                continue
            for obligation_id in linked:
                obligation = obligations.get(obligation_id)
                if obligation is None:
                    sink.append(f'来源单元引用未知义务 {obligation_id}：{label}:{line}')
                elif not [a for a in obligation.get('acIds') or [] if a in ac_ids]:
                    sink.append(f'{obligation_id} 没有验收标准：{label}:{line} {text[:40]}')
    return gaps, warnings


def check(run, previous=None, matrix=True, lenient_rules=False, allow_large=False, *,
          for_review=False, latest_approved=False):
    cases_dir = run / 'cases'
    acs = load(cases_dir / 'acs.json', 'acs.json')
    scenarios = load(cases_dir / 'scenarios.json', 'scenarios.json')
    merged = load(cases_dir / 'cases.json', 'cases.json')
    cases = merged['cases'] if isinstance(merged, dict) else merged
    impact = load(cases_dir / 'impact-analysis.json', 'impact-analysis.json')
    gaps = []
    warnings = []

    ac_ids = [a['acId'] for a in acs]
    scenario_ids = [s['scenarioId'] for s in scenarios]
    case_ids = [c['caseId'] for c in cases]

    for ac in acs:
        if not any(ac['acId'] in (s.get('acIds') or []) for s in scenarios):
            gaps.append(f'验收标准没有场景：{ac["acId"]}')
    for scenario in scenarios:
        if not any(scenario['scenarioId'] in (c.get('scenarioIds') or []) for c in cases):
            gaps.append(f'场景没有用例：{scenario["scenarioId"]}')
    for case in cases:
        try:
            validate_steps(case.get('steps'), case.get('assertions'))
        except ValueError as exc:
            gaps.append(f'{case["caseId"]} 步骤/断言不完整：{exc}')
        for sid in case.get('scenarioIds') or []:
            if sid not in scenario_ids:
                gaps.append(f'{case["caseId"]} 引用未知场景：{sid}')
    gaps.extend(scenario_granularity_gaps(scenarios, cases))

    units = impact['sourceUnits']
    obligations = {o['obligationId']: o for o in impact['obligations']}
    rule_gaps, rule_warnings = rule_line_gaps(run, impact, ac_ids, lenient_rules)
    gaps.extend(rule_gaps)
    warnings.extend(rule_warnings)
    gaps.extend(collected_unit_gaps(cases_dir, units))
    gaps.extend(explicit_ac_merge_gaps(scenarios, explicit_prd_acs(run)))

    if matrix:
        stats = matrix_report(cases_dir, cases, gaps, warnings, allow_large)
    else:
        stats = None

    rule_ratio, rule_holes = rule_coverage(obligations.values(), scenarios, cases)
    gaps.extend(f'规则-义务未落到带断言的用例：{hole}' for hole in rule_holes)

    limits = thresholds(run)
    coverage = coverage_report(rule_ratio, stats, limits)
    rate_gaps = coverage.pop('gaps')
    if rate_gaps and for_review and stats:
        table = decision_table.load(run, decision_table.TABLE, required=False)
        pending_cells = sum(map(decision_table.requires_review, decision_table.cells_of(table)[0])) if table else 0
        if pending_cells and not coverage_report(rule_ratio, dict(stats, covered=stats['covered'] + pending_cells),
                                                 limits)['gaps']:
            warnings.extend(gap + '（组合预期确认后复核）' for gap in rate_gaps)
            rate_gaps = []
    gaps.extend(rate_gaps)

    history = history_hints(run, cases, previous, latest_approved, warnings)
    return {
        'acs': len(acs), 'scenarios': len(scenarios), 'cases': len(cases),
        'sourceUnits': len(units), 'obligations': len(obligations),
        'gaps': gaps, 'warnings': warnings, 'historyDiff': history, 'coverage': coverage,
    }


def thresholds(run):
    """覆盖率阈值来自 argus-model.json；未配置时用 DEFAULT_THRESHOLDS（均为 0.9）。"""
    try:
        model = json.loads((run / 'argus-model.json').read_text(encoding='utf-8'))
    except (FileNotFoundError, ValueError):
        model = {}
    configured = (model.get('coverage') or {}) if isinstance(model, dict) else {}
    limits = dict(DEFAULT_THRESHOLDS)
    for key in limits:
        value = configured.get(key)
        if isinstance(value, (int, float)) and 0 < value <= 1:
            limits[key] = float(value)
    return limits


def rule_coverage(obligations, scenarios, cases):
    """义务 → AC → 场景 → 用例（带断言）：任一段断掉就算该义务未覆盖。"""
    realized = {ac for case in cases if case.get('assertions')
                for sid in case.get('scenarioIds') or []
                for ac in next((s.get('acIds') or [] for s in scenarios if s['scenarioId'] == sid), [])}
    obligations = list(obligations)
    if not obligations:
        return 1.0, []
    holes = []
    for obligation in obligations:
        acs = [a for a in obligation.get('acIds') or [] if a]
        if not acs:
            holes.append(f'{obligation["obligationId"]} 没有验收标准')
            continue
        missing = [a for a in acs if a not in realized]
        if missing:
            holes.append(f'{obligation["obligationId"]} 的验收标准没有落到带断言的用例：{missing}')
    return (len(obligations) - len(holes)) / len(obligations), holes


def coverage_report(rule_ratio, stats, limits):
    """规则-义务和组合矩阵按原有 5:3 比例计算综合覆盖率。"""
    matrix_ratio = None
    if stats:
        # 分母只扣真正不适用的单元：越界与待确认都属于「该验而未验」，仍算未覆盖，
        # 否则把格子推给 out_of_scope 或 unknown 就能抬高覆盖率。
        denominator = stats['total'] - stats['notApplicable']
        matrix_ratio = 1.0 if denominator <= 0 else stats['covered'] / denominator
    parts = [('rule', rule_ratio, 0.5, limits['ruleCoverage'])]
    if matrix_ratio is not None:
        parts.append(('matrix', matrix_ratio, 0.3, limits['matrixCoverage']))
    weight = sum(part[2] for part in parts)
    score = sum(ratio * share for _, ratio, share, _ in parts) / weight if weight else 0.0
    gaps = []
    # 浮点加权会把 0.9/0.9 算成 0.8999…；比较前取整，避免临界值误判。
    short = [f'{PART_LABELS[key]} {ratio:.0%}（要求 {limit:.0%}）'
             for key, ratio, _, limit in parts if round(ratio, 6) < limit]
    # 加权平均不低于最小分项：综合阈值不高于各分项阈值时它不新增判断，只在显式更严格时生效。
    if limits['score'] > min(part[3] for part in parts) and round(score, 6) < limits['score']:
        short.append(f'综合 {score:.0%}（要求 {limits["score"]:.0%}）')
    if short:
        gaps.append('覆盖率未达阈值：' + ' / '.join(short))
    report = {f'{key}Ratio': round(ratio, 3) for key, ratio, _, _ in parts}
    report['score'] = round(score, 3)
    report['thresholds'] = limits
    report['gaps'] = gaps
    if stats:
        report.update(stats)
    return report


def axis_gaps(data, dimensions):
    """核对已提供的维度引用；形态族声明可选。"""
    declared = {}
    for dim in dimensions:
        if dim.get('family'):
            declared.setdefault(str(dim['family']), []).append(dim.get('name'))
    axes = data.get('axes') or {}
    problems = []
    if not isinstance(axes, dict):
        return ['组合矩阵 axes 必须是对象：{形态族: {dimension|waiver}}']
    for family, spec in axes.items():
        if not isinstance(spec, dict):
            problems.append(f'组合矩阵 axes.{family} 必须是对象')
            continue
        dimension = spec.get('dimension')
        waiver = str(spec.get('waiver') or '').strip()
        if dimension:
            declared.setdefault(family, []).append(dimension)
            if dimension not in {d.get('name') for d in dimensions}:
                problems.append(f'组合矩阵 axes.{family} 指向未声明的维度：{dimension}')
        elif not waiver:
            problems.append(f'组合矩阵 axes.{family} 缺豁免理由')
        else:
            declared.setdefault(family, ['豁免'])
    return problems


def matrix_report(cases_dir, cases, gaps, warnings, allow_large):
    """组合矩阵：单元结论、out_of_scope 签名、二维组合定论、取值有用例、P0 必入矩阵。"""
    data = load(cases_dir / 'coverage-matrix.json', 'cases/coverage-matrix.json（组合矩阵）')
    case_ids = [case['caseId'] for case in cases]
    table = decision_table.load(cases_dir.parent, 'cases/decision-table.json', required=False)
    dimensions = data.get('dimensions') or []
    names = [d.get('name') for d in dimensions]
    if not dimensions or any(not n or not d.get('values') for n, d in zip(names, dimensions)):
        gaps.append('组合矩阵缺少维度或维度取值')
        return None
    # 决策表已登记的 unknown 仍计入覆盖率分母，其评审状态由待确认事项门禁核对。
    decided_unknown = decision_table.unknown_combos(table, names) if table else set()
    gaps.extend(axis_gaps(data, dimensions))
    expected = {tuple(combo) for combo in _product([d['values'] for d in dimensions])}
    stats = {'total': len(expected), 'covered': 0, 'notApplicable': 0, 'outOfScope': 0, 'unknown': 0}
    if len(expected) > HARD_CELLS and not allow_large:
        gaps.append(f'组合矩阵单元数 {len(expected)} 超过硬上限 {HARD_CELLS}：先用等价类收敛取值，'
                    f'或显式 {ALLOW_LARGE_FLAG} 并说明依据')
        return stats
    for group in data.get('coveredBy') or []:
        if isinstance(group, dict):
            omitted = [n for n in names if n not in (group.get('values') or {})]
            if len(omitted) >= 2:
                warnings.append(f'组合矩阵 coveredBy 一条声明覆盖多格：{group.get("caseIds")} 未写明 {omitted}')
    expanded, problems = expand_cells(data, names)
    gaps.extend(problems)
    seen, settled, statuses = set(), set(), {}
    unsigned = []
    for cell in expanded:
        combo = tuple((cell.get('values') or {}).get(name) for name in names)
        label = dict(zip(names, combo))
        if combo in seen:
            gaps.append(f'组合矩阵重复单元：{label}')
            continue
        seen.add(combo)
        if combo not in expected:
            gaps.append(f'组合矩阵存在未知取值组合：{label}')
            continue
        status = cell.get('status')
        reason = str(cell.get('reason') or '').strip()
        if status not in ACCEPTED:
            gaps.append(f'组合矩阵状态非法：{label} status={status}')
            continue
        statuses[combo] = status
        if status == 'covered':
            stats['covered'] += 1
            owners = cell.get('caseIds') or []
            if not owners:
                gaps.append(f'组合矩阵标 covered 但无用例：{label}')
            for case_id in owners:
                if case_id not in case_ids:
                    gaps.append(f'组合矩阵引用未知用例 {case_id}')
            settled.add(combo)
        elif status in ('unknown', 'gap'):
            stats['unknown'] += 1
            if status == 'unknown' and combo in decided_unknown:
                settled.add(combo)
                continue
            gaps.append(f'组合矩阵单元{"未定论" if status == "unknown" else "缺口"}：'
                        f'{label} {reason or "缺理由"}')
        elif status == 'not_applicable':
            stats['notApplicable'] += 1
            if not reason:
                gaps.append(f'组合矩阵 not_applicable 缺理由：{label}')
            else:
                settled.add(combo)
        else:
            stats['outOfScope'] += 1
            missing = [key for key in ('reason', 'reviewer', 'approvalRef')
                       if not str(cell.get(key) or '').strip()]
            if missing:
                unsigned.append((label, missing))
            else:
                settled.add(combo)
    for label, missing in unsigned[:4]:
        gaps.append(f'组合矩阵 out_of_scope 未经签署（缺 {missing}）：{label}；'
                    f'越界结论必须有理由、评审人与批准引用')
    if len(unsigned) > 4:
        gaps.append(f'组合矩阵 out_of_scope 未经签署：…另有 {len(unsigned) - 4} 个越界单元缺签署')
    missing_cells = sorted(expected - seen)
    for combo in missing_cells[:6]:
        gaps.append(f'组合矩阵缺单元：{dict(zip(names, combo))}')
    if len(missing_cells) > 6:
        gaps.append(f'组合矩阵缺单元：…另有 {len(missing_cells) - 6} 个取值组合没有任何结论')
    owned = {combo for combo in seen if combo and statuses.get(combo) in ('covered', 'not_applicable')}
    owned |= decided_unknown & seen
    for index, name in enumerate(names):
        for value in dimensions[index]['values']:
            if not any(combo[index] == value for combo in owned):
                owners = {statuses.get(combo) for combo in seen if combo and combo[index] == value}
                gaps.append(f'组合矩阵取值没有任何用例或不适用说明：{name}={value}'
                            f'（现有结论 {sorted(o for o in owners if o)}）')
    mapped = {case_id for cell in expanded for case_id in cell.get('caseIds') or []}
    stray = sorted({case['caseId'] for case in cases if case.get('priority') == 'P0'} - mapped)
    if stray:
        gaps.append(f'P0 用例没有落在组合矩阵任何单元：{stray}；P0 不参与等价类抽样')
    for left, right in _pairs(range(len(names))):
        need = {(a, b) for a in dimensions[left]['values'] for b in dimensions[right]['values']}
        have = {(combo[left], combo[right]) for combo in settled if combo in seen}
        missing = sorted(need - have)
        for value_left, value_right in missing[:5]:
            gaps.append(f'组合矩阵二维组合未定论：{names[left]}={value_left} × {names[right]}={value_right}')
        if len(missing) > 5:
            gaps.append(f'组合矩阵二维组合未定论：…另有 {len(missing) - 5} 个组合缺少定论单元')
    gaps.extend(decision_gaps(cases_dir, cases_dir.parent, data, names, expanded, warnings))
    return stats


def decision_gaps(cases_dir, run, data, names, expanded, warnings=None):
    """决策表存在时，矩阵必须就是它的展开：防止两张表变成两份事实源。"""
    table = decision_table.load(Path(run), 'cases/decision-table.json', required=False)
    if not table:
        if warnings is not None and expanded:
            warnings.append('未写决策表 cases/decision-table.json：组合口径要等用例出来才补，'
                            '未规定的组合容易顺手写成 out_of_scope')
        return []
    gaps = [f'决策表：{error}' for error in decision_table.blocking(table, run)]
    axes = decision_table.axes_of(table)
    if [axis.get('values') for axis in axes] != [d.get('values') for d in data.get('dimensions') or []]:
        gaps.append('决策表与组合矩阵的维度或取值不一致：矩阵必须是决策表的展开，不能两份各写一套')
    table_names = [axis['name'] for axis in axes]
    declared = {(cell['status'], tuple(cell['values'].get(n) for n in table_names))
                for cell in decision_table.cells_of(table)[0]}
    for cell in expanded:
        combo = tuple((cell.get('values') or {}).get(n) for n in table_names)
        if (cell.get('status'), combo) not in declared:
            gaps.append(f'决策表没有登记该格：{dict(zip(table_names, combo))} status={cell.get("status")}')
    return gaps


def _pairs(indexes):
    indexes = list(indexes)
    return [(indexes[i], indexes[j]) for i in range(len(indexes)) for j in range(i + 1, len(indexes))]


def _product(values):
    combos = [[]]
    for group in values:
        combos = [combo + [value] for combo in combos for value in group]
    return combos


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run_dir', type=Path)
    history = parser.add_mutually_exclusive_group()
    history.add_argument('--previous', help='指定历史评审表 .xlsx，输出评审提示')
    history.add_argument('--latest-approved', action='store_true', help='对比同范围最近一份人工评审通过的表')
    parser.add_argument('--no-matrix', action='store_true', help='跳过组合矩阵检查（仅限已记录理由的旧 run）')
    parser.add_argument('--lenient-rules', action='store_true', help='编号规则链未闭合只提示（默认阻断）')
    parser.add_argument('--allow-large-matrix', action='store_true',
                        help=f'允许组合矩阵超过 {HARD_CELLS} 格（需在矩阵 note 里说明收敛依据）')
    args = parser.parse_args()
    run = args.run_dir.resolve()
    result = check(run, args.previous, not args.no_matrix, args.lenient_rules,
                   args.allow_large_matrix, latest_approved=args.latest_approved)
    summary = {k: v for k, v in result.items() if k not in ('gaps', 'warnings') and v is not None}
    summary['warnings'] = len(result['warnings'])
    print('[coverage] ' + ('PASSED' if not result['gaps'] else 'BLOCKED') + ' ' + json.dumps(summary, ensure_ascii=False))
    coverage = result.get('coverage') or {}
    if coverage:
        print('  覆盖率：综合 ' + f'{coverage.get("score", 0):.0%}' + ''.join(
            f' / {PART_LABELS[key]} ' + f'{coverage[f"{key}Ratio"]:.0%}'
            for key in PART_LABELS if f'{key}Ratio' in coverage))
    if result['historyDiff']:
        print('  历史差集（标题集合）：仅历史 ' + str(len(result['historyDiff']['onlyPrevious']))
              + ' 条 / 仅当前 ' + str(len(result['historyDiff']['onlyCurrent']))
              + ' 条（评审提示）')
    for gap in result['gaps']:
        print('  - ' + gap)
    for warning in result['warnings']:
        print('  ~ 提示：' + warning)
    return 0 if not result['gaps'] else 2


if __name__ == '__main__':
    sys.exit(main())
