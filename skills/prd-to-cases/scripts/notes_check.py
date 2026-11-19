#!/usr/bin/env python3
"""待确认事项内容检查：保留业务疑问、已查证据及对用例的影响。

读 cases/notes.json；没有该文件时退回本轮展示 content.json 的 notes 并按旧契约提示。
用法：python3 notes_check.py <runDir> [--baseline <基线工作树>]
"""
from __future__ import annotations

import argparse
from difflib import SequenceMatcher
import json
import re
import sys
from pathlib import Path

from decision_table import TABLE, load, pending_review


UNRESOLVED_DISPOSITIONS = ('needs_confirmation', 'unknown')
PENDING_DISPOSITIONS = ('decision', *UNRESOLVED_DISPOSITIONS)
_QUESTION_NOISE_RE = re.compile(r'[\s，。、；：？！「」『』【】（）()\[\],.;:?!"\'-]+')


def duplicate_pending_note_gaps(notes) -> list[str]:
    """Detect duplicate or near-duplicate pending questions so notes merge by business topic."""
    pending = []
    for index, note in enumerate(notes or [], 1):
        if not isinstance(note, dict):
            continue
        disp = note.get('disposition') or 'decision'
        if disp not in PENDING_DISPOSITIONS:
            continue
        raw_q = str(note.get('question') or note.get('conclusion') or '').strip()
        norm_q = _QUESTION_NOISE_RE.sub('', raw_q)
        if norm_q:
            pending.append((index, raw_q, norm_q))

    gaps: list[str] = []
    reported: set[int] = set()
    for pos, (idx_a, raw_a, norm_a) in enumerate(pending):
        if idx_a in reported:
            continue
        for idx_b, raw_b, norm_b in pending[pos + 1:]:
            if idx_b in reported:
                continue
            same_exact = len(norm_a) >= 12 and norm_a == norm_b
            near_dup = (
                len(norm_a) >= 16
                and len(norm_b) >= 16
                and SequenceMatcher(None, norm_a, norm_b).ratio() >= 0.80
            )
            if same_exact or near_dup:
                reported.add(idx_b)
                gaps.append(
                    f'待确认事项存在重复或高度雷同条目（#{idx_a}「{raw_a[:28]}」与 #{idx_b}「{raw_b[:28]}」）：'
                    '请按同一业务决策主题合并为一条，并将所有来源引用（如多个问题ID或决策表行号）放入 sourceRefs，禁止逐条重复拆行'
                )
    return gaps


def read_json(path: Path):
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except ValueError:
        return None


def locate(run_dir: Path) -> tuple:
    """返回 (notes, 来源标签, 是否结构化)；优先结构化 notes.json。"""
    structured = read_json(run_dir / 'cases' / 'notes.json')
    if isinstance(structured, dict) and isinstance(structured.get('notes'), list):
        return structured['notes'], 'cases/notes.json', True
    manifest = read_json(run_dir / 'manifest.json') or {}
    round_id = str((manifest.get('presentation') or {}).get('round', '1'))
    content = read_json(run_dir / 'cases' / 'presentation' / round_id / 'content.json') or {}
    return content.get('notes') or [], f'cases/presentation/{round_id}/content.json（旧契约）', False


def has_text(value):
    if isinstance(value, str):
        return bool(value.strip())
    return isinstance(value, list) and any(isinstance(item, str) and item.strip() for item in value)


def formal_blocked(manifest):
    formal = ((manifest or {}).get('gates') or {}).get('formalVerification') or {}
    return formal.get('status') == 'BLOCKED'


def is_formal_pending(note):
    if not isinstance(note, dict) or note.get('disposition') not in UNRESOLVED_DISPOSITIONS:
        return False
    refs = note.get('sourceRefs') or []
    if isinstance(refs, str):
        refs = [refs]
    return '形式化' in str(note.get('category', '')) or (
        isinstance(refs, list) and any(
            isinstance(ref, str) and (
                'formal-routing' in ref
                or 'formal/results.json' in ref
                or 'cases/formal/findings.json' in ref
            )
            for ref in refs
        )
    )


def formal_note_visible(mapping):
    return any(is_formal_pending(row) and row.get('sheet') == '待确认事项'
               and type(row.get('row')) is int and row['row'] >= 2
               for row in mapping.get('notes') or [])


def pending_combinations(run_dir):
    table = load(run_dir, TABLE, required=False)
    return pending_review(table) if table else []


def _note_refs(notes, dispositions=PENDING_DISPOSITIONS):
    refs = set()
    for note in notes:
        if not isinstance(note, dict):
            continue
        if dispositions is not None and (note.get('disposition') or 'decision') not in dispositions:
            continue
        source_refs = note.get('sourceRefs')
        if isinstance(source_refs, list):
            refs.update(ref for ref in source_refs if isinstance(ref, str))
    return refs


def missing_combination_refs(run_dir, notes):
    refs = _note_refs(notes)
    return [item['sourceRef'] for item in pending_combinations(run_dir) if item['sourceRef'] not in refs]


def open_handoffs(run_dir):
    impact = read_json(run_dir / 'cases' / 'impact-analysis.json')
    if not isinstance(impact, dict):
        return []
    exp_plan = read_json(run_dir / 'cases' / 'exploration' / 'plan.json') or {}
    task_ids = {
        str(t.get('taskId') or '').strip()
        for t in (exp_plan.get('tasks') or [])
        if isinstance(t, dict) and str(t.get('taskId') or '').strip()
    }
    found = []
    for row in impact.get('handoffs') or []:
        if not isinstance(row, dict):
            continue
        hid = str(row.get('handoffId') or '').strip()
        receiver = str(row.get('receiver') or '').strip()
        status = str(row.get('status') or '').strip().lower()
        question = str(row.get('question') or '').strip()
        if not (hid and question):
            continue
        if status in ('closed', 'resolved'):
            continue
        if receiver and receiver in task_ids:
            continue
        found.append({'handoffId': hid, 'question': question, 'receiver': receiver})
    return found


def missing_handoff_refs(run_dir, notes):
    refs = _note_refs(notes)
    missing = []
    for item in open_handoffs(run_dir):
        hid = item['handoffId']
        accepted = {hid, f'impact-analysis.json:{hid}', f'cases/impact-analysis.json:{hid}'}
        if not (refs & accepted):
            missing.append(item)
    return missing


def source_questions(run_dir):
    collection = run_dir / 'cases' / 'source-collection'
    if not collection.is_dir():
        return []
    found = []
    for path in sorted(collection.glob('*/questions.json')):
        data = read_json(path)
        if not isinstance(data, dict):
            continue
        src_id = str(data.get('sourceId') or path.parent.name).strip()
        for row in data.get('questions') or []:
            if not isinstance(row, dict):
                continue
            qid = str(row.get('questionId') or '').strip()
            question = str(row.get('question') or '').strip()
            evs = [str(e).strip() for e in (row.get('evidenceRefs') or []) if isinstance(e, str) and e.strip()]
            if qid and question:
                found.append({'sourceId': src_id, 'questionId': qid, 'question': question, 'evidenceRefs': evs})
    return found


def missing_source_question_refs(run_dir, notes):
    refs = _note_refs(notes, dispositions=None)
    missing = []
    for item in source_questions(run_dir):
        qid = item['questionId']
        src_id = item['sourceId']
        accepted = {
            qid,
            f'questions.json:{qid}',
            f'{src_id}/questions.json:{qid}',
            f'cases/source-collection/{src_id}/questions.json:{qid}',
            *item['evidenceRefs'],
        }
        if not (refs & accepted):
            missing.append(item)
    return missing


def open_out_of_scope_subtypes(run_dir: Path) -> list[dict]:
    """返回 subtypes.json 中未获 reviewer+approvalRef 签署的 out_of_scope 存量枚举。"""
    for rel in ('cases/exploration/subtypes.json', 'cases/exploration/subtype-findings.json'):
        data = read_json(run_dir / rel)
        if not isinstance(data, dict):
            continue
        rows = data.get('subtypes') if isinstance(data.get('subtypes'), list) else data.get('findings')
        if not isinstance(rows, list):
            continue
        found = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            parent = str(row.get('parent') or '').strip()
            if not parent or str(row.get('differsIn') or '').strip().lower() != 'out_of_scope':
                continue
            if str(row.get('reviewer') or '').strip() and str(row.get('approvalRef') or '').strip():
                continue
            found.append({
                'parent': parent,
                'outOfScopeRef': str(row.get('outOfScopeRef') or '').strip(),
                'reason': str(row.get('sameFlowReason') or row.get('note') or '').strip(),
            })
        return found
    return []


def missing_out_of_scope_subtype_refs(run_dir: Path, notes) -> list[dict]:
    refs = _note_refs(notes)
    missing = []
    for item in open_out_of_scope_subtypes(run_dir):
        parent = item['parent']
        accepted = {
            parent,
            f'subtypes.json:{parent}',
            f'cases/exploration/subtypes.json:{parent}',
        }
        oos_ref = item['outOfScopeRef']
        for part in [p.strip() for p in oos_ref.split(';') if p.strip()]:
            accepted.add(part)
            cleaned = part[len('run://'):] if part.startswith('run://') else part
            if cleaned.startswith(('impact-analysis.json:', 'cases/impact-analysis.json:', 'handoff:')):
                hid = cleaned.split(':', 1)[1].strip()
                if hid:
                    accepted.update({hid, f'impact-analysis.json:{hid}', f'cases/impact-analysis.json:{hid}'})
        if not (refs & accepted):
            missing.append(item)
    return missing


def check(run_dir: Path, baseline=None, strict=None) -> dict:
    run_dir = Path(run_dir)
    notes, label, structured = locate(run_dir)
    strict = structured if strict is None else strict
    result = {'source': label, 'structured': structured, 'strict': strict,
              'notes': len(notes), 'counts': {}, 'gaps': [], 'warnings': []}
    active_notes = notes if structured else []
    result['gaps'].extend(f'组合未知项必须写进待确认事项：{ref}'
                          for ref in missing_combination_refs(run_dir, active_notes))
    result['gaps'].extend(
        f'未闭合跨模块探索交接项必须写进待确认事项：{item["handoffId"]}（{item["question"]}）'
        for item in missing_handoff_refs(run_dir, active_notes)
    )
    result['gaps'].extend(
        f'来源提取疑问必须写进待确认事项或记录处置：{item["questionId"]}（{item["question"]}）'
        for item in missing_source_question_refs(run_dir, active_notes)
    )
    result['gaps'].extend(
        f'未获人工签署的 out_of_scope 存量枚举必须写进待确认事项：{item["parent"]}（{item["outOfScopeRef"] or "缺依据"}）'
        for item in missing_out_of_scope_subtype_refs(run_dir, active_notes)
    )
    manifest = read_json(run_dir / 'manifest.json')
    if formal_blocked(manifest) and (
            not structured or not any(is_formal_pending(note) for note in notes)):
        result['gaps'].append('形式化路由 BLOCKED 未进入待确认事项')
    missing_inputs = ((manifest or {}).get('inputs') or {}).get('missing') or []
    has_missing_inputs = isinstance(missing_inputs, list) and bool(missing_inputs)
    if not notes:
        if has_missing_inputs:
            result['gaps'].append('manifest.inputs.missing 存在缺失来源但待确认事项为空')
        has_design_flow = ((run_dir / 'cases' / 'generation' / 'plan.json').is_file()
                           or (run_dir / 'cases' / 'presentation').is_dir())
        if not structured and has_design_flow:
            result['gaps'].append('缺少 cases/notes.json（即使无待确认事项也必须显式写入 {"notes": []}）')
        else:
            # 缺材料不算收口失败：新 run 仍应在生成阶段写 cases/notes.json（哪怕 notes: []），
            # 这里只提示，避免把尚未装配的 run 判成 BLOCKED。
            result['warnings'].append('没有找到待确认材料：新 run 需写 cases/notes.json（没有事项也写 notes: []）')
        return result
    cases = read_json(run_dir / 'cases' / 'cases.json') or []
    if isinstance(cases, dict):
        cases = cases.get('cases') or []
    case_ids = {case.get('caseId') for case in cases if isinstance(case, dict)}
    pending_count = 0
    for index, note in enumerate(notes, 1):
        if not isinstance(note, dict):
            result['gaps'].append(f'notes[{index}]: 不是对象')
            continue
        label_text = str(note.get('category') or f'#{index}')
        disposition = note.get('disposition') or 'decision'
        result['counts'][disposition] = result['counts'].get(disposition, 0) + 1
        if disposition in PENDING_DISPOSITIONS:
            pending_count += 1
        if disposition == 'assumption' and (note.get('affectsAcceptance') is True or note.get('blocking') is True):
            result['gaps'].append(
                f'{label_text}: 会影响验收或阻塞的事项不能标为 assumption（不进待确认表），请改为 needs_confirmation 或 decision')
        if not str(note.get('question') or note.get('conclusion') or '').strip():
            result['gaps'].append(f'{label_text}: 缺少业务疑问 question')
        evidence = (note.get('evidence') or note.get('evidenceRef') or
                    note.get('searchedRefs') or note.get('sourceRefs'))
        impact = (note.get('impact') or note.get('conclusion') or note.get('basis') or
                  note.get('action') or note.get('impactCaseIds'))
        if not has_text(evidence):
            result['gaps'].append(f'{label_text}: 请说明已查证据或检索结果')
        if not has_text(impact):
            result['gaps'].append(f'{label_text}: 请说明结论如何影响用例')
        impacted = note.get('impactCaseIds')
        if impacted is not None:
            if not isinstance(impacted, list):
                result['gaps'].append(f'{label_text}: impactCaseIds 应为数组')
            else:
                unknown = [cid for cid in impacted if cid not in case_ids]
                if unknown:
                    result['gaps'].append(f'{label_text}: impactCaseIds 引用未知用例 {unknown}')
    result['gaps'].extend(duplicate_pending_note_gaps(notes))
    if has_missing_inputs and pending_count == 0:
        result['gaps'].append(
            'manifest.inputs.missing 存在缺失来源但待确认事项工作表为空（请将对应条目改为 needs_confirmation 或 decision）')
    elif pending_count == 0:
        result['warnings'].append(
            f'全部 {len(notes)} 条记录均标为 assumption/resolved_by_code，Excel「待确认事项」工作表将为空；'
            '若需业务确认请改为 needs_confirmation 或 decision')
    elif pending_count > 10:
        result['warnings'].append(
            f'待确认事项工作表共 {pending_count} 条待决项：请确认是否已按核心业务决策主题合并同类疑问，'
            '非阻断验收的工程细节建议归入 assumption/resolved_by_code'
        )
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run_dir', type=Path)
    parser.add_argument('--baseline', help='兼容旧调用；证据内容由来源复核确认')
    parser.add_argument('--no-baseline', action='store_true', help='兼容旧调用')
    parser.add_argument('--strict', action='store_true', help='兼容参数；所有输入使用相同内容检查')
    args = parser.parse_args()
    result = check(args.run_dir, None if args.no_baseline else args.baseline,
                   True if args.strict else None)
    summary = {'source': result['source'], 'notes': result['notes'], 'counts': result['counts'],
               'strict': result['strict'], 'warnings': len(result['warnings'])}
    print('[pending] ' + ('PASSED' if not result['gaps'] else 'BLOCKED') + ' '
          + json.dumps(summary, ensure_ascii=False))
    for gap in result['gaps']:
        print('  - ' + gap)
    for warning in result['warnings']:
        print('  ~ 提示：' + warning)
    return 0 if not result['gaps'] else 2


if __name__ == '__main__':
    sys.exit(main())
