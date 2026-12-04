#!/usr/bin/env python3
"""prd-to-cases 的唯一脚本：结构检查（lint）与评审表渲染（render）。

用法：
  python3 cases_tool.py lint   <cases.json>
  python3 cases_tool.py render <cases.json> [--out <目录>] [--format xlsx|xmind|csv]
  （render 会同步重渲染出表目录里该功能已有的每种格式；不传 --format 时只沿用已有格式，都没有才用 xlsx）
  python3 cases_tool.py import <cases.json> --review <评审交回.xmind|xlsx|csv>

lint 做结构检查，并用 git 核对源码摸底引用的文件确实存在于基线；不判断业务对错，
业务质量由评审子 Agent 与人工评审负责。render 通过后打印交付摘要，交付消息以它为准。
import 按用例编号读回评审交回的 XMind/Excel/CSV，输出与 cases.json 的身份和文字差异（JSON），不改写 cases.json。
"""
import argparse
import csv
import hashlib
import json
import math
import re
import subprocess
import sys
import unicodedata
import uuid
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

RESULT_OPTIONS = ['未测试', '通过', '失败', '错误', '阻塞', '跳过', '不稳定', '取消']
PRIORITIES = {'P0', 'P1', 'P2', 'P3'}
SUITES = {'ui', 'api', 'performance', 'security'}
EVASIVE = re.compile(r'待确认|待定|TBD|确认前|以实际为准|视情况')
CASE_FIELDS = ('id', 'group', 'title', 'priority', 'rules', 'preconditions', 'steps', 'expected')
# 评审读者是产品与测试：类名、方法、枚举、文件、分支、权限码与联调话术属于开发阶段
DEV_TERMS = re.compile(
    r'\b[A-Z][a-z]+(?:[A-Z][a-z0-9]+){2,}\b'                      # BrandServiceImpl
    r'|\b[A-Z]\w*(?:Controller|Service|Impl|Enum|Mapper|Dao|DTO|VO)\b'
    r'|\b[a-z]{2,}(?:[A-Z][a-z0-9]*)+\b'                           # checkBrand
    r'|\b[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]+\b'                     # LEAD_STATUSES / lead_main
    r'|\b\w+\.(?:java|kt|ts|tsx|js|vue|py|go|xml|sql)\b'
    r'|\borigin/|\b[a-z]+(?::[a-z-]+){2,}\b|\b[A-Za-z]+=\d'
    r'|源码|联调|后端|枚举|请求参数')
# 引用外部标准或笼统判断词时评审员无法直判，须写出具体核对对象与通过条件
VAGUE = re.compile(r'符合.{0,10}(?:稿|规范|规则|设计|要求|标准)|按.{0,12}(?:规则|规范|稿)(?:展示|显示|处理)'
                   r'|(?:显示|展示|结果|数据|功能)(?:正确|正常)|与.{0,8}(?:响应|接口|后端)(?:一致|相符)')
QUOTED = re.compile(r'「[^」]*」|“[^”]*”|"[^"]*"')
LIMITS = {'question': 60, 'assumption': 40, 'title': 24, 'expected': 40}


def _dev_term(texts):
    for text in texts:
        hit = DEV_TERMS.search(str(text))
        if hit:
            return hit.group(0)


def _too_long(text, field):
    return len(re.sub(r'「[^」]*」', '「」', str(text))) > LIMITS[field]  # 引用的界面文案需逐字核对，不计长度


def _norm(text):
    return re.sub(r'[\s，。、,.;；：:「」“”"\'（）()]', '', str(text))


def _strings(value):
    return isinstance(value, list) and value and all(isinstance(v, str) and v.strip() for v in value)


def actor_errors(case, where):
    """actors 声明用例需要的每个登录身份：同角色多人各列一项，别名须出现在前置、步骤或预期里。"""
    actors = case.get('actors')
    if actors is None:
        return []
    if not (isinstance(actors, list) and len(actors) >= 2):
        return [f'{where}: actors 只在需要两个及以上登录身份时填写，每个身份一项']
    text = ''.join(str(t) for f in ('preconditions', 'steps', 'expected') for t in case.get(f) or [])
    errors, aliases = [], set()
    for j, actor in enumerate(actors):
        alias = actor.get('alias') if isinstance(actor, dict) else None
        if not (isinstance(actor, dict) and set(actor) <= {'alias', 'role', 'tenant'}
                and all(isinstance(actor.get(k), str) and actor[k].strip() for k in ('alias', 'role'))
                and isinstance(actor.get('tenant', ''), str)):
            errors.append(f'{where}: actors[{j}] 须写 alias 与账号角色 role（可选 tenant）')
        elif alias in aliases:
            errors.append(f'{where}: actors 别名「{alias}」重复，同角色多人用不同别名')
        elif alias not in text:
            errors.append(f'{where}: actors 别名「{alias}」未出现在前置、步骤或预期中')
        aliases.add(alias)
    return errors


def vague_expected(data):
    """编写与评审修订时的措辞门禁；已审批 run 的下游读取不重跑，避免新规则回溯阻断。"""
    errors = []
    for i, case in enumerate(data.get('cases') or []):
        for text in (case.get('expected') or []) if isinstance(case, dict) else []:
            hit = VAGUE.search(QUOTED.sub('', text)) if isinstance(text, str) else None
            if hit:
                errors.append(f"cases[{i}]({case.get('id')}): 预期「{text}」中「{hit.group(0)}」无法直判；"
                              '写出具体核对对象与通过条件')
    return errors


def lint(data):
    """返回 (errors, warnings)。errors 非空即不可出表。"""
    errors, warnings = [], []
    if not str(data.get('feature') or '').strip():
        errors.append('feature: 功能名称不能为空')

    rules = data.get('rules') or []
    if not rules:
        errors.append('rules: 需列出 PRD 中需要验证的规则条款')
    rule_ids = set()
    for i, rule in enumerate(rules):
        rid = rule.get('id')
        if not rid or not str(rule.get('text') or '').strip() or not str(rule.get('ref') or '').strip():
            errors.append(f'rules[{i}]: id、ref（PRD 章节）、text 均不能为空')
        if rid in rule_ids:
            errors.append(f'rules[{i}]: 规则编号 {rid} 重复')
        rule_ids.add(rid)

    cases = data.get('cases') or []
    if not cases:
        errors.append('cases: 没有用例')
    case_ids, titles, group_names, covered = set(), {}, {}, set()
    verbose = {}
    for i, case in enumerate(cases):
        where = f"cases[{i}]({case.get('id', '?')})"
        for field in CASE_FIELDS:
            if field not in case:
                errors.append(f'{where}: 缺少字段 {field}')
        cid = case.get('id')
        if cid in case_ids:
            errors.append(f'{where}: 用例编号重复')
        case_ids.add(cid)
        if case.get('priority') not in PRIORITIES:
            errors.append(f'{where}: priority 只能是 P0~P3')
        if case.get('suite', 'ui') not in SUITES:
            errors.append(f'{where}: suite 只能是 ui、api、performance、security')
        for field in ('group', 'title'):
            if not str(case.get(field) or '').strip():
                errors.append(f'{where}: {field} 不能为空')
        group = str(case.get('group') or '').strip()
        gkey = _norm(group)
        if gkey:
            if gkey in group_names and group_names[gkey] != group:
                errors.append(f'{where}: 场景「{group}」与「{group_names[gkey]}」仅差空白或标点，请统一名称')
            group_names.setdefault(gkey, group)
        for field in ('steps', 'expected'):
            if not _strings(case.get(field)):
                errors.append(f'{where}: {field} 必须是非空字符串列表')
        if not isinstance(case.get('preconditions'), list):
            errors.append(f'{where}: preconditions 必须是列表（可为空）')
        errors.extend(actor_errors(case, where))
        for text in case.get('expected') or []:
            if isinstance(text, str) and EVASIVE.search(text):
                errors.append(f'{where}: 预期「{text}」含回避判定的措辞；按工作假设写明确结果，分歧写进 questions')
        if case.get('suite', 'ui') == 'ui':
            term = _dev_term([case.get('title', '')] + list(case.get('steps') or []) + list(case.get('expected') or []))
            if term:
                errors.append(f'{where}: 「{term}」属于开发阶段表述；ui 用例写测试人员可观察的结果，接口断言放 suite=api')
        if _too_long(case.get('title') or '', 'title'):
            verbose.setdefault(f"标题超过 {LIMITS['title']} 字", []).append(cid)
        if any(_too_long(t, 'expected') for t in case.get('expected') or []):
            verbose.setdefault(f"单条预期超过 {LIMITS['expected']} 字", []).append(cid)
        refs = case.get('rules') or []
        if not refs:
            errors.append(f'{where}: rules 至少关联一条规则')
        for ref in refs:
            if ref not in rule_ids:
                errors.append(f'{where}: 关联了不存在的规则 {ref}')
            covered.add(ref)
        key = _norm(case.get('title', ''))
        if key and key in titles:
            errors.append(f'{where}: 标题与 {titles[key]} 相同，合并或写出差异')
        titles.setdefault(key, cid)

    excluded = {}
    for i, item in enumerate(data.get('outOfScope') or []):
        if item.get('rule') not in rule_ids or not str(item.get('reason') or '').strip():
            errors.append(f'outOfScope[{i}]: 需引用已有规则并写明不测原因')
        excluded[item.get('rule')] = item
    for rid in sorted(rule_ids - covered - set(excluded), key=str):
        errors.append(f'规则 {rid} 没有用例覆盖，也没有写进 outOfScope')
    for rid in sorted(covered & set(excluded), key=str):
        warnings.append(f'规则 {rid} 同时有用例和 outOfScope，确认是否部分不测')

    question_topics = set()
    for i, q in enumerate(data.get('questions') or []):
        for field in ('topic', 'question', 'assumption'):
            if not str(q.get(field) or '').strip():
                errors.append(f'questions[{i}]: {field} 不能为空')
        if str(q.get('topic') or '').strip():
            question_topics.add(q['topic'])
        term = _dev_term([q.get(f, '') for f in ('topic', 'question', 'assumption')])
        if term:
            errors.append(f'questions[{i}]: 「{term}」属于开发阶段问题；待确认只问改变测试预期的业务决策，用产品话术写')
        if re.search(r'[（(]\s*2\s*[）)]', str(q.get('question') or '')):
            verbose.setdefault('含多个子问题，一条只问一个决策', []).append(q.get('topic') or str(i))
        for field in ('question', 'assumption'):
            if _too_long(q.get(field) or '', field):
                verbose.setdefault(f"{field} 超过 {LIMITS[field]} 字", []).append(q.get('topic') or str(i))
        for cid in q.get('cases') or []:
            if cid not in case_ids:
                errors.append(f'questions[{i}]: 引用了不存在的用例 {cid}')
    for issue, owners in verbose.items():
        warnings.append(f"可读性（一句话写清结论）：{issue}：{'、'.join(map(str, owners))}")

    survey = data.get('codeSurvey') or {}
    if not str(survey.get('skipped') or '').strip():
        findings = survey.get('findings')
        valid_findings = (
            isinstance(findings, list) and bool(findings)
            and all(isinstance(f, dict)
                    and str(f.get('file') or '').strip()
                    and str(f.get('symbol') or '').strip()
                    and str(f.get('text') or '').strip()
                    and str(f.get('repo') or survey.get('repo') or '').strip()
                    and str(f.get('baseline') or survey.get('baseline') or '').strip()
                    for f in findings)
        )
        if not valid_findings:
            errors.append('codeSurvey: 写明源码摸底的 repo、baseline 与 findings（每条含 file、symbol、text 及关联的 cases 或 question），'
                          '或用 skipped 写明不摸底的原因')
        else:
            for i, f in enumerate(findings):
                fcases = f.get('cases') or []
                fquestion = str(f.get('question') or '').strip()
                if not isinstance(fcases, list) or (not fcases and not fquestion):
                    errors.append(f'codeSurvey.findings[{i}]: 需关联至少一条 cases 或 question（对应 questions[].topic）')
                    continue
                for cid in fcases:
                    if cid not in case_ids:
                        errors.append(f'codeSurvey.findings[{i}]: 引用了不存在的用例 {cid}')
                if fquestion and fquestion not in question_topics:
                    errors.append(f'codeSurvey.findings[{i}]: 引用了不存在的待确认主题 {fquestion}')
            distinct_files = {(str(f.get('repo') or survey.get('repo')), f['file']) for f in findings}
            if len(distinct_files) < 2:
                warnings.append('codeSurvey: 仅引用 1 个文件，请确认已顺调用链检查入口校验、核心流转、上下游副作用与存量兼容')
    return errors, warnings


def verify_survey(data, *, check_remote_main=True):
    """用 git 核对 codeSurvey 引用的基线、文件及符号真实存在，且不落后于 origin/main；只在生成和设计门禁时调用。"""
    survey = data.get('codeSurvey') or {}
    if str(survey.get('skipped') or '').strip():
        return []
    errors, commits, remote_heads, blobs = [], {}, {}, {}

    def resolve_commit(repo, rev):
        key = (repo, rev)
        if key not in commits:
            res = subprocess.run(
                ['git', '-C', repo, 'rev-parse', '--verify', '--quiet', rev + '^{commit}'],
                capture_output=True, text=True,
            )
            commits[key] = res.stdout.strip() if res.returncode == 0 else None
        return commits[key]

    def remote_main(repo):
        if repo not in remote_heads:
            found = None
            for ref in ('origin/main', 'origin/master'):
                res = subprocess.run(
                    ['git', '-C', repo, 'rev-parse', '--verify', '--quiet', f'refs/remotes/{ref}'],
                    capture_output=True, text=True,
                )
                if res.returncode == 0 and res.stdout.strip():
                    found = (ref, res.stdout.strip())
                    break
            remote_heads[repo] = found
        return remote_heads[repo]

    def read_blob(repo, rev, rel):
        key = (repo, rev, rel)
        if key not in blobs:
            res = subprocess.run(['git', '-C', repo, 'show', f'{rev}:{rel}'], capture_output=True)
            blobs[key] = res.stdout.decode('utf-8', errors='replace') if res.returncode == 0 else None
        return blobs[key]

    for f in survey['findings']:
        repo = str(f.get('repo') or survey.get('repo') or '').strip()
        baseline = str(f.get('baseline') or survey.get('baseline') or '').strip()
        rev = baseline.rsplit('@', 1)[-1]
        rev_sha = resolve_commit(repo, rev)
        if not rev_sha:
            msg = f'codeSurvey: 在 {repo} 找不到基线提交 {baseline}'
            if msg not in errors:
                errors.append(msg)
            continue
        remote = remote_main(repo) if check_remote_main else None
        if remote and rev_sha != remote[1]:
            stale = subprocess.run(
                ['git', '-C', repo, 'merge-base', '--is-ancestor', rev_sha, remote[1]],
                capture_output=True,
            ).returncode == 0
            if stale:
                msg = f'codeSurvey: 基线 {baseline} 落后于 {remote[0]}@{remote[1][:7]}，请基于最新生产基线（{remote[0]}）重查源码'
                if msg not in errors:
                    errors.append(msg)
        content = read_blob(repo, rev, f['file'])
        if content is None:
            errors.append(f"codeSurvey: 基线 {baseline} 中不存在文件 {f['file']}（file 写仓库内相对路径）")
        elif f['symbol'] not in content:
            errors.append(f"codeSurvey: 基线 {baseline} 的 {f['file']} 中找不到符号 {f['symbol']}（填写实际读到的类、方法、函数或常量名）")
    return errors


def _grouped_cases(data):
    """按场景首次出现顺序归类，同场景内保持原顺序，确保表格、CSV、导图与摘要口径一致。"""
    groups = {}
    for case in data['cases']:
        groups.setdefault(str(case['group']).strip(), []).append(case)
    return list(groups.items())


def summary(data, files):
    """交付摘要全部由 cases.json 与实际文件计算，交付消息照此转述。"""
    groups = [(g, len(items)) for g, items in _grouped_cases(data)]
    survey = data.get('codeSurvey') or {}
    findings = survey.get('findings') or []
    n_files = len({(str(f.get('repo') or survey.get('repo') or ''), f['file']) for f in findings})
    baseline = survey.get('baseline') or (findings[0].get('baseline') if findings else '')
    lines = [f"用例 {len(data['cases'])} 条，覆盖规则 {len(data['rules'])} 条",
             '分组：' + '、'.join(f'{g} {n}' for g, n in groups),
             (f"源码摸底：{baseline}，查证 {n_files} 个文件，发现 {len(findings)} 条" if findings
              else f"源码摸底：未做（{survey.get('skipped')}）"),
             f"待确认 {len(data.get('questions') or [])} 条，本轮不测 {len(data.get('outOfScope') or [])} 条"]
    return '\n'.join(['交付摘要：', *[f'- {line}' for line in lines], *[f'- 文件：{f}' for f in files]])


def _numbered(items):
    if len(items) == 1:
        return str(items[0])
    return '\n'.join(f'{n}. {text}' for n, text in enumerate(items, 1))


def deliverable_name(data, ext='xlsx'):
    version = str(data.get('version') or '').strip()
    return f"{data['feature']}用例({version}).{ext}" if version else f"{data['feature']}用例.{ext}"


def existing_deliverables(out, data):
    """出表目录里本功能已渲染的评审文件（任意版本），返回 [(格式, 路径)]；另存的交回文件名不匹配，不会被覆盖。"""
    pattern = re.compile(re.escape(str(data['feature'])) + r'用例(\([^()]*\))?\.(xlsx|xmind|csv)$')
    return sorted((m.group(2), p) for p in out.iterdir() if p.is_file() and (m := pattern.fullmatch(p.name)))


def source_digest(data):
    """当前 cases.json 语义内容的稳定摘要，写入评审文件元数据以检验是否过期。"""
    payload = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(payload).hexdigest()


def _display_width(text):
    return sum(2.2 if unicodedata.east_asian_width(ch) in 'WFA' else 1.0 for ch in str(text or ''))


def _wrapped_lines(text, width):
    usable = max(width - 3, 6)
    return sum(max(1, math.ceil(_display_width(seg) / usable)) for seg in str(text or '').split('\n'))


def _row_height(row, widths, skip_cols=()):
    lines = max((_wrapped_lines(v, w) for idx, (v, w) in enumerate(zip(row, widths), 1) if idx not in skip_cols),
                default=1)
    return min(409, max(24, lines * 18 + 8))


MAIN_HEADERS = ['场景', '用例编号', '用例标题', '前置条件', '操作步骤', '预期结果', '需求条款', '测试结果']


def _main_rows(data):
    rule_ref = {r['id']: r['ref'] for r in data['rules']}
    return [[group, c['id'], c['title'], _numbered(c['preconditions']),
             _numbered(c['steps']), _numbered(c['expected']),
             '、'.join(rule_ref.get(r, r) for r in c['rules']), '未测试']
            for group, items in _grouped_cases(data) for c in items]


def render_csv(data, path):
    """与 Excel 用例主表同列；utf-8-sig 让 Excel 直接打开中文不乱码。"""
    with open(path, 'w', encoding='utf-8-sig', newline='') as f:
        csv.writer(f).writerows([MAIN_HEADERS, *_main_rows(data)])


def render_xlsx(data, path):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.worksheet.datavalidation import DataValidation

    thin = Side(style='thin', color='BFBFBF')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    head_fill = PatternFill('solid', fgColor='DDEBF7')
    wrap = Alignment(wrap_text=True, vertical='top')

    def sheet(ws, headers, widths, rows, skip_cols=()):
        ws.append(headers)
        ws.row_dimensions[1].height = max(26, _row_height(headers, widths, skip_cols))
        for col, width in enumerate(widths, 1):
            ws.column_dimensions[ws.cell(1, col).column_letter].width = width
            cell = ws.cell(1, col)
            cell.font, cell.fill, cell.border = Font(bold=True), head_fill, border
            cell.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
        for row in rows:
            ws.append(row)
            r = ws.max_row
            ws.row_dimensions[r].height = _row_height(row, widths, skip_cols)
            for col in range(1, len(headers) + 1):
                ws.cell(r, col).alignment, ws.cell(r, col).border = wrap, border
        ws.freeze_panes = 'A2'

    wb = Workbook()
    ws = wb.active
    ws.title = '用例主表'
    main_widths = [14, 10, 32, 34, 42, 46, 14, 10]
    sheet(ws, MAIN_HEADERS, main_widths, _main_rows(data), skip_cols=(1, 2, 7))
    ws.column_dimensions['B'].hidden = ws.column_dimensions['G'].hidden = True  # 编号供回表比对，评审人不看
    start = 2
    for r in range(3, ws.max_row + 2):
        if r > ws.max_row or ws.cell(r, 1).value != ws.cell(start, 1).value:
            end = r - 1
            if end > start:
                ws.merge_cells(start_row=start, start_column=1, end_row=end, end_column=1)
            needed = _row_height([ws.cell(start, 1).value], [main_widths[0]])
            actual = sum(ws.row_dimensions[i].height or 0 for i in range(start, end + 1))
            if actual < needed:
                extra = (needed - actual) / (end - start + 1)
                for i in range(start, end + 1):
                    ws.row_dimensions[i].height = min(409, (ws.row_dimensions[i].height or 0) + extra)
            start = r
    if ws.max_row > 1:
        dv = DataValidation(type='list', formula1='"' + ','.join(RESULT_OPTIONS) + '"', allow_blank=False)
        ws.add_data_validation(dv)
        dv.add(f'H2:H{ws.max_row}')

    if data.get('questions'):
        title = {c['id']: c['title'] for c in data['cases']}
        qs = wb.create_sheet('待确认事项')
        sheet(qs, ['主题', '问题', '当前按此编写', '影响用例'], [16, 50, 46, 32],
              [[q['topic'], q['question'], q['assumption'], '\n'.join(title.get(i, i) for i in q.get('cases') or [])]
               for q in data['questions']])
    if data.get('outOfScope'):
        rules = {r['id']: r for r in data['rules']}
        oos = wb.create_sheet('本轮不测')
        sheet(oos, ['需求条款', '不测内容', '不测原因'], [16, 50, 50],
              [[rules[o['rule']]['ref'], rules[o['rule']]['text'], o['reason']] for o in data['outOfScope']])
    wb.properties.keywords = f'argus-cases-sha256:{source_digest(data)}'
    wb.save(path)


def render_xmind(data, path):
    """XMind 思维导图：功能 → 场景 → 用例（编号与条款作标签）→ 前置/步骤/预期。"""
    rules = {r['id']: r for r in data['rules']}

    def topic(title, children=(), **extra):
        node = {'id': uuid.uuid4().hex, 'title': title, **extra}
        if children:
            node['children'] = {'attached': list(children)}
        return node

    def section(name, items):
        return topic(name, [topic(_numbered(items))] if items else ())

    branches = []
    for group, items in _grouped_cases(data):
        children = []
        for c in items:
            parts = [section('前置条件', c['preconditions'])] if c['preconditions'] else []
            parts += [section('操作步骤', c['steps']), section('预期结果', c['expected'])]
            children.append(topic(
                c['title'], parts,
                labels=[label for label in (c['id'], '、'.join(rules[r]['ref'] for r in c['rules'])) if label]))
        branches.append(topic(group, children))
    if data.get('questions'):
        branches.append(topic('待确认事项', [topic(q['question'], [topic(f"当前按此编写：{q['assumption']}")])
                                         for q in data['questions']]))
    if data.get('outOfScope'):
        branches.append(topic('本轮不测', [
            topic(f"{rules[o['rule']]['ref']} {rules[o['rule']]['text']}", [topic(f"不测原因：{o['reason']}")])
            for o in data['outOfScope']]))
    root = topic(Path(path).stem, branches, structureClass='org.xmind.ui.logic.right')
    content = [{'id': uuid.uuid4().hex, 'class': 'sheet', 'title': '用例', 'rootTopic': root}]
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('content.json', json.dumps(content, ensure_ascii=False))
        z.writestr('metadata.json', json.dumps({'creator': {'name': 'argus'}, 'sourceHash': source_digest(data)}))
        z.writestr('manifest.json', json.dumps({'file-entries': {'content.json': {}, 'metadata.json': {}}}))


def review_matches(path, data, fmt):
    """核对已渲染的评审文件存在且与当前 cases.json 一致，仅用标准库。"""
    target = Path(path)
    if not target.is_file():
        return False
    expected = source_digest(data)
    try:
        if fmt == 'csv':
            with open(target, encoding='utf-8-sig', newline='') as f:
                return list(csv.reader(f)) == [MAIN_HEADERS, *_main_rows(data)]
        if fmt == 'xmind':
            with zipfile.ZipFile(target) as z:
                return json.loads(z.read('metadata.json')).get('sourceHash') == expected
        if fmt == 'xlsx':
            with zipfile.ZipFile(target) as z:
                root = ET.fromstring(z.read('docProps/core.xml'))
            return any(el.tag.endswith('keywords') and (el.text or '').strip() == f'argus-cases-sha256:{expected}'
                       for el in root)
    except (OSError, zipfile.BadZipFile, KeyError, json.JSONDecodeError, ET.ParseError, UnicodeDecodeError):
        return False
    return False


RENDERERS = {'xlsx': render_xlsx, 'xmind': render_xmind, 'csv': render_csv}
CASE_ID = re.compile(r'^[A-Z]+-\d+$')
SECTIONS = {'前置条件': 'preconditions', '操作步骤': 'steps', '预期结果': 'expected'}


def _children(node):
    return (node.get('children') or {}).get('attached') or []


def _items(section):
    """render 的逆操作：一个节点里的「1. a\\n2. b」或多个子节点都还原为列表。"""
    lines = [line for child in _children(section) for line in str(child.get('title', '')).split('\n')]
    return [re.sub(r'^\d+[.、]\s*', '', line).strip() for line in lines if line.strip()]


def _subtree(nodes):
    return [[n.get('title', ''), [c.get('title', '') for c in _children(n)]] for n in nodes]


def _expected_branches(data):
    rules = {r['id']: r for r in data['rules']}
    return {
        'xmind': {
            '待确认事项': [[q['question'], [f"当前按此编写：{q['assumption']}"]] for q in data.get('questions') or []],
            '本轮不测': [[f"{rules[o['rule']]['ref']} {rules[o['rule']]['text']}", [f"不测原因：{o['reason']}"]]
                     for o in data.get('outOfScope') or []]},
        'xlsx': {
            '待确认事项': [[q['topic'], q['question'], q['assumption'],
                       '\n'.join({c['id']: c['title'] for c in data['cases']}.get(i, i) for i in q.get('cases') or [])]
                      for q in data.get('questions') or []],
            '本轮不测': [[rules[o['rule']]['ref'], rules[o['rule']]['text'], o['reason']]
                     for o in data.get('outOfScope') or []]}}


def _read_xmind(path, data):
    with zipfile.ZipFile(path) as z:
        root = json.loads(z.read('content.json'))[0]['rootTopic']
    expected = _expected_branches(data)['xmind']
    branches, cases = {}, []
    for group in _children(root):
        if group.get('title') in expected:
            branches[group['title']] = _subtree(_children(group))
            continue
        for node in _children(group):
            parts = {SECTIONS[s['title']]: _items(s) for s in _children(node) if s.get('title') in SECTIONS}
            case = {'group': group.get('title', ''), 'title': node.get('title', ''),
                    **{field: parts.get(field, []) for field in SECTIONS.values()}}
            cases.append((next((label for label in node.get('labels') or [] if CASE_ID.match(label)), None), case))
    return cases, {name: branches.get(name, []) != rows for name, rows in expected.items()}


def _cell(value):
    return '' if value is None else str(value).strip()


def _table_cases(rows):
    """主表的逆操作：按表头取列，场景留空时沿用上一行（合并单元格），编号为空的有效行是新增。"""
    header = [_cell(v) for v in rows[0]] if rows else []
    missing = [name for name in ('场景', '用例编号', '用例标题', *SECTIONS) if name not in header]
    if missing:
        raise ValueError(f"评审表缺少列：{'、'.join(missing)}")
    col = {name: header.index(name) for name in header}
    cases, group = [], ''
    for row in rows[1:]:
        cells = [_cell(v) for v in row] + [''] * len(header)
        if not any(cells[col[name]] for name in ('用例编号', '用例标题', *SECTIONS)):
            continue
        group = cells[col['场景']] or group
        case = {'group': group, 'title': cells[col['用例标题']],
                **{field: _items({'children': {'attached': [{'title': cells[col[name]]}]}})
                   for name, field in SECTIONS.items()}}
        case_id = cells[col['用例编号']]
        cases.append((case_id if CASE_ID.match(case_id) else None, case))
    return cases


def _read_xlsx(path, data):
    from openpyxl import load_workbook
    wb = load_workbook(path, read_only=True, data_only=True)
    cases = _table_cases(list(wb['用例主表'].iter_rows(values_only=True)))
    changed = {}
    for name, expected in _expected_branches(data)['xlsx'].items():
        rows = []
        if name in wb.sheetnames:
            rows = [[_cell(v) for v in row] for row in list(wb[name].iter_rows(values_only=True))[1:]]
            rows = [row for row in rows if any(row)]
        changed[name] = rows != [[_cell(v) for v in row] for row in expected]
    return cases, changed


def _read_csv(path, data):
    with open(path, encoding='utf-8-sig', newline='') as f:
        return _table_cases(list(csv.reader(f))), {'待确认事项': None, '本轮不测': None}  # CSV 只含主表


READERS = {'.xmind': _read_xmind, '.xlsx': _read_xlsx, '.csv': _read_csv}


def import_review(path, data):
    """读回评审交回文件，按用例编号与 cases.json 比对，只报告差异，取舍由评审流程决定。"""
    reader = READERS.get(Path(path).suffix.lower())
    if reader is None:
        raise ValueError(f"不支持的评审文件格式，可用：{'、'.join(READERS)}")
    cases, changed = reader(path, data)
    reviewed, added, duplicates = {}, [], []
    for case_id, case in cases:
        if case_id is None:
            added.append(case)
        elif case_id in reviewed:
            duplicates.append(case_id)
        else:
            reviewed[case_id] = case
    original = {c['id']: c for c in data['cases']}
    modified = {}
    for case_id, case in reviewed.items():
        if case_id not in original:
            continue
        diff = {field: {'before': original[case_id][field], 'after': value}
                for field, value in case.items() if original[case_id][field] != value}
        if diff:
            modified[case_id] = diff
    return {'source': str(path), 'sourceHash': hashlib.sha256(Path(path).read_bytes()).hexdigest(),
            'added': added, 'removed': sorted(set(original) - set(reviewed)),
            'unknown': sorted(set(reviewed) - set(original)), 'duplicates': sorted(set(duplicates)),
            'modified': modified,
            'questions': {'changed': changed['待确认事项']}, 'outOfScope': {'changed': changed['本轮不测']}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=['lint', 'render', 'import'])
    parser.add_argument('cases')
    parser.add_argument('--review', help='import 读回的评审交回文件（xmind/xlsx/csv）')
    parser.add_argument('--out', help='render 输出目录，默认与 cases.json 同目录')
    parser.add_argument('--format', choices=list(RENDERERS),
                        help='评审文件格式；省略时沿用出表目录已有格式，都没有用 xmind')
    args = parser.parse_args(argv)

    cases_path = Path(args.cases)
    if not cases_path.is_file():
        print(f'ERROR 文件不存在：{cases_path}')
        return 1
    try:
        data = json.loads(cases_path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError) as exc:
        print(f'ERROR 无法读取 {cases_path}：{exc}')
        return 1
    errors, warnings = lint(data)
    errors = errors or verify_survey(data)
    if args.command == 'lint':
        errors += vague_expected(data)
    for w in warnings:
        print(f'WARN  {w}')
    for e in errors:
        print(f'ERROR {e}')
    if errors:
        print(f'FAILED：{len(errors)} 个问题，修改 cases.json 后重跑')
        return 1
    if args.command == 'lint':
        print(f"OK：{len(data['cases'])} 条用例覆盖 {len(data['rules'])} 条规则")
        return 0
    if args.command == 'import':
        try:
            report = import_review(args.review, data)
        except (TypeError, ValueError, OSError, KeyError, IndexError, zipfile.BadZipFile,
                json.JSONDecodeError, UnicodeDecodeError) as exc:
            print(f'ERROR 无法读取评审文件 {args.review}：{exc}')
            return 1
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    out = Path(args.out) if args.out else Path(args.cases).parent
    out.mkdir(parents=True, exist_ok=True)
    existing = existing_deliverables(out, data)
    formats = [fmt for fmt in RENDERERS if fmt == args.format or any(fmt == f for f, _ in existing)] or ['xmind']
    reviews = [out / deliverable_name(data, fmt) for fmt in formats]
    for fmt, review in zip(formats, reviews):
        RENDERERS[fmt](data, review)
    for _, old in existing:
        if old not in reviews:
            print(f'WARN  旧版本评审文件已由本次渲染取代，交付时说明以新文件为准：{old}')
    print(summary(data, [*reviews, Path(args.cases)]))
    return 0


if __name__ == '__main__':
    sys.exit(main())
