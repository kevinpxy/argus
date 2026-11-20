#!/usr/bin/env python3
"""Normalize frozen sources, slice independent extraction packets, check full coverage."""
import argparse
import csv
import io
import json
import re
import subprocess
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from source_snapshot import digest, write_once


def normalized(path):
    suffix = path.suffix.lower()
    if suffix == '.pdf':
        text = subprocess.run(['pdftotext', '-layout', str(path), '-'], check=True,
                              capture_output=True).stdout.decode('utf-8')
        pages = text.split('\f')
        if pages and not pages[-1].strip():
            pages.pop()
        for page, content in enumerate(pages, 1):
            if not content.strip():
                raise ValueError(f'PDF 第 {page} 页无文本，须 OCR 并核验')
            for line, value in enumerate(content.splitlines(), 1):
                yield value, {'page': page, 'line': line}
    elif suffix == '.docx':
        ns = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
        with zipfile.ZipFile(path) as archive:
            root = ET.fromstring(archive.read('word/document.xml'))
        paragraph, table = 0, 0
        for node in root.find('w:body', ns):
            if node.tag == '{' + ns['w'] + '}p':
                paragraph += 1
                yield ''.join(node.itertext()), {'paragraph': paragraph}
            elif node.tag == '{' + ns['w'] + '}tbl':
                table += 1
                for row, tr in enumerate(node.findall('w:tr', ns), 1):
                    yield '\t'.join(''.join(tc.itertext()) for tc in tr.findall('w:tc', ns)), {'table': table, 'row': row}
    elif suffix in {'.csv', '.tsv'}:
        reader = csv.reader(io.StringIO(path.read_text(encoding='utf-8-sig')),
                            delimiter='\t' if suffix == '.tsv' else ',')
        for row, cells in enumerate(reader, 1):
            yield '\t'.join(cells), {'row': row, 'lineEnd': reader.line_num}
    elif suffix == '.xlsx':
        from openpyxl import load_workbook
        workbook = load_workbook(path, read_only=True, data_only=False)
        try:
            for sheet in workbook:
                for row, values in enumerate(sheet.iter_rows(values_only=True), 1):
                    yield '\t'.join('' if value is None else str(value) for value in values), {'sheet': sheet.title, 'row': row}
        finally:
            workbook.close()
    elif suffix == '.json':
        rows = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(rows, list) or not rows:
            raise ValueError('连接器 JSON 须为非空 [{text, locator}] 内容块数组')
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get('text'), str) or not isinstance(row.get('locator'), dict) or not row['locator']:
                raise ValueError('连接器内容块缺少 text 或 locator')
            yield row['text'], row['locator']
    elif suffix in {'.md', '.txt'}:
        for line, value in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
            yield value, {'line': line}
    else:
        raise ValueError('支持 PDF/DOCX/Markdown/TXT/CSV/TSV/XLSX 或连接器内容块 JSON；其他格式先转换并保留定位')


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode()


def store(path, value):
    write_once(path, encoded(value))


def select_sources(config, run):
    sources = config.get('sources')
    if not isinstance(sources, list) or not sources or any(not isinstance(row, dict) for row in sources):
        raise ValueError('sources 须为非空来源数组')
    ids = [row.get('sourceId') for row in sources]
    if any(not isinstance(ident, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', ident) for ident in ids) or len(set(ids)) != len(ids):
        raise ValueError('sourceId 缺失、重复或不是安全标识')
    primary = config.get('authoritativeSourceId')
    if primary is not None:
        if primary not in ids:
            raise ValueError('权威来源不在 sources 中')
        evidence = config.get('authorityEvidenceRef')
        if not isinstance(evidence, str) or not evidence.strip():
            raise ValueError('权威来源须有实际确认的 authorityEvidenceRef')
        ref = (run / evidence).resolve()
        if not ref.is_relative_to(run.resolve()) or not ref.is_file() or not ref.read_bytes().strip():
            raise ValueError('权威来源确认依据须为 run 内非空文件')
        selected = next(row for row in sources if row['sourceId'] == primary)
        if Path(selected['path']).suffix.lower() != '.pdf':
            raise ValueError('权威直通仅适用于已确认的 PDF 来源')
    supplements = config.get('supplementSourceIds', [])
    if not isinstance(supplements, list) or any(ident not in ids or ident == primary for ident in supplements) or len(set(supplements)) != len(supplements):
        raise ValueError('补充来源须为其他已登记来源')
    if supplements and (primary is None or not str(config.get('gapReason', '')).strip()):
        raise ValueError('按需补充须指定权威来源及其缺口 gapReason')
    rows = []
    for row in sources:
        needed = primary is None or row['sourceId'] == primary or row['sourceId'] in supplements
        item = {'sourceId': row['sourceId'], 'path': row['path'],
                'status': 'required' if needed else 'not_required',
                'reason': '当前主来源或明确缺口所需来源' if needed else '已确认权威 PDF；仅在存在缺口时补充'}
        if needed:
            path = (run / row['path']).resolve()
            item.update(path=str(path), sourceHash=digest(path.read_bytes()))
        rows.append(item)
    selection = {'schemaVersion': 1, 'configHash': digest(encoded(config)),
                 'authoritativeSourceId': primary, 'sources': rows}
    selection['selectionHash'] = digest(encoded(selection))
    store(run / 'cases/source-selection.json', selection)
    return selection


def check_selection(run, source_id, source_hash):
    path = run / 'cases/source-selection.json'
    if not path.is_file():
        return
    selection = json.loads(path.read_text(encoding='utf-8'))
    if selection.get('selectionHash') != digest(encoded({key: value for key, value in selection.items() if key != 'selectionHash'})):
        raise ValueError('来源选择指纹不匹配')
    row = next((row for row in selection['sources'] if row['sourceId'] == source_id), None)
    if not row or row.get('status') != 'required' or row.get('sourceHash') != source_hash:
        raise ValueError('来源未选中或已变化，不得创建或消费提取队列')


def context_for(blocks, group):
    first = blocks.index(group[0])
    last = first + len(group)
    headers = []
    for index, block in enumerate(blocks[:last]):
        locator = block['locator']
        is_header = locator.get('row') == 1 or (index + 1 < len(blocks) and
            bool(re.match(r'^\s*\|?\s*:?-{3,}', blocks[index + 1]['text'])))
        if is_header and (block['heading'] == group[0]['heading'] or
                          any(block['locator'].get(key) == member['locator'].get(key)
                              for member in group for key in ('sheet', 'table') if key in block['locator'])):
            headers.append({'blockId': block['blockId'], 'text': block['text'][:2000], 'locator': locator})
    def neighbor(index):
        if index < 0 or index >= len(blocks):
            return None
        block = blocks[index]
        return {'blockId': block['blockId'], 'text': block['text'][:1000], 'locator': block['locator']}
    return {'precedingHeading': group[0]['heading'], 'previous': neighbor(first - 1),
            'next': neighbor(last), 'tableHeaders': headers[-4:]}


_TOP_HEADING_RE = re.compile(
    r'^(?:'
    r'\s{0,3}#{1,6}\s+(.+)'
    r'|\s*(第[一二三四五六七八九十百]+[章节部分](?:\s+.*)?)'
    r'|\s*([一二三四五六七八九十]+、\s*\S.{0,50})'
    r')$'
)
_SUB_HEADING_RE = re.compile(r'^\s*(\d+(?:\.\d+){1,3}\s+[^\d\s].{0,50})$')


def _detect_heading_with_level(text):
    first_line = text.splitlines()[0].strip() if text else ''
    if not first_line or len(first_line) > 64 or first_line.endswith(('。', '；', ';', '，', ',')):
        return '', 0
    match = _TOP_HEADING_RE.match(first_line)
    if match:
        return next((g.strip() for g in match.groups() if g), ''), 1
    match = _SUB_HEADING_RE.match(first_line)
    if match:
        return match.group(1).strip(), 2
    return '', 0


def _detect_heading(text):
    return _detect_heading_with_level(text)[0]


def _auto_stamp_input(anchor, event):
    """Best-effort timing stamp for the input stage when run inside an Argus runDir."""
    resolved = Path(anchor).resolve()
    run_dir = next((p for p in (resolved, *resolved.parents) if (p / 'manifest.json').is_file()), None)
    if run_dir is None:
        return
    import sys
    argus_scripts = str(Path(__file__).resolve().parents[2] / 'argus/scripts')
    if argus_scripts not in sys.path:
        sys.path.insert(0, argus_scripts)
    try:
        import timing
        timing.stamp(run_dir / 'manifest.json', 'input', event)
    except (OSError, ValueError, json.JSONDecodeError, ImportError):
        pass


def prepare(source, source_id, out, max_chars, max_blocks=40, slots=None):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', source_id) or max_chars < 1 or max_blocks < 1:
        raise ValueError('source-id 须为安全标识，max-chars 与 max-blocks 须为正整数')
    source = source.resolve()
    run = next((parent for parent in out.resolve().parents if (parent / 'cases/source-selection.json').is_file()), None)
    if run is not None:
        check_selection(run, source_id, digest(source.read_bytes()))
    _auto_stamp_input(out, 'start')
    blocks, levels, heading, level, line = [], [], '', 0, 1
    for original, locator in normalized(source):
        if not original.strip():
            continue
        detected, detected_level = _detect_heading_with_level(original)
        if detected:
            heading, level = detected, detected_level
        end = line + original.count('\n')
        blocks.append({'blockId': f'{source_id}-B{len(blocks) + 1:05d}', 'text': original,
                       'heading': heading, 'locator': locator, 'normalizedLine': line, 'normalizedLineEnd': end})
        levels.append(level)
        line = end + 1
    if not blocks:
        raise ValueError('来源无可提取文本，须补采集或 OCR 核验')
    text_bytes = ('\n'.join(block['text'] for block in blocks) + '\n').encode()
    min_blocks = min(15, max(1, max_blocks // 3))
    min_chars = min(1500, max(1, max_chars // 4))
    slices, current, size = [], [], 0
    for block, blk_level in zip(blocks, levels):
        heading_changed = current and block['heading'] != current[-1]['heading']
        should_break_heading = heading_changed and (
            blk_level == 1 or len(current) >= min_blocks or size >= min_chars
        )
        if current and (
            size + len(block['text']) > max_chars
            or len(current) >= max_blocks
            or should_break_heading
        ):
            slices.append(current)
            current, size = [], 0
        current.append(block)
        size += len(block['text'])
    if current:
        slices.append(current)
    # Fold a tiny trailing sub-section (<= 4 blocks) into the previous slice when within limits.
    if len(slices) >= 2 and len(slices[-1]) <= 4:
        tail_level = levels[len(blocks) - len(slices[-1])]
        prev_chars = sum(len(b['text']) for b in slices[-2])
        tail_chars = sum(len(b['text']) for b in slices[-1])
        if (tail_level != 1
                and len(slices[-2]) + len(slices[-1]) <= max_blocks
                and prev_chars + tail_chars <= max_chars):
            slices[-2].extend(slices.pop())
    if slots is not None and len(slices) > slots:
        slices = pack_slices(slices, slots, max_chars, max_blocks)
    tasks = []
    for number, group in enumerate(slices, 1):
        task_id = f'{source_id}-extract-{number:03d}'
        tasks.append({'taskId': task_id, 'blockIds': [block['blockId'] for block in group],
                      'dependsOn': [], 'packet': f'packets/{task_id}.json', 'result': f'results/{task_id}.json'})
    plan = {'schemaVersion': 1, 'sourceId': source_id, 'sourcePath': str(source),
            'sourceHash': digest(source.read_bytes()), 'normalizedHash': digest(text_bytes),
            'blocks': blocks, 'tasks': tasks}
    plan['planHash'] = digest(encoded(plan))
    artifacts = [(out / 'normalized.txt', text_bytes), (out / 'plan.json', encoded(plan))]
    for task, group in zip(tasks, slices):
        packet = {key: plan[key] for key in ('schemaVersion', 'sourceId', 'sourceHash', 'normalizedHash', 'planHash')}
        packet.update(taskId=task['taskId'], blocks=group, context=context_for(blocks, group),
                      extractionChecklist=[
                          '核对同文档前后条款/表格对同一规则、分配策略、数量或提示是否存在冲突或歧义，发现即写入 questions',
                          '核对正文明确引用但本轮未提供的附件、交互原型或外部契约，发现即写入 questions',
                          '核对未写明的默认值、边界、异常或并发处置，发现即写入 questions（不得全部留空）',
                      ],
                      resultContract={'taskId': task['taskId'], 'sourceHash': plan['sourceHash'],
                                      'normalizedHash': plan['normalizedHash'], 'planHash': plan['planHash'],
                                      'assessments': [{'blockId': block['blockId'], 'disposition': 'unknown',
                                                       'reason': '', 'rules': [], 'conditions': [],
                                                       'exceptions': [], 'questions': []} for block in group]})
        artifacts.append((out / task['packet'], encoded(packet)))
    for target, data in artifacts:
        if target.exists() and target.read_bytes() != data:
            raise ValueError(f'已有不同内容，禁止覆盖: {target}')
    for target, data in artifacts:
        write_once(target, data)
    return {'tasks': len(tasks), 'blocks': len(blocks), 'plan': str(out / 'plan.json')}


def merge(root, run, task_id=None):
    plan = json.loads((root / 'plan.json').read_text(encoding='utf-8'))
    check_selection(run, plan['sourceId'], plan['sourceHash'])
    if plan.get('planHash') != digest(encoded({key: value for key, value in plan.items() if key != 'planHash'})):
        raise ValueError('分片计划指纹不匹配')
    normalized_lines = (root / 'normalized.txt').read_text(encoding='utf-8').split('\n')[:-1]
    cursor = 1
    for block in plan['blocks']:
        start, end = block.get('normalizedLine'), block.get('normalizedLineEnd')
        if start != cursor or not isinstance(end, int) or end < start or end > len(normalized_lines) or '\n'.join(normalized_lines[start - 1:end]) != block.get('text'):
            raise ValueError('来源块原文与规范化行号不匹配')
        cursor = end + 1
    if cursor != len(normalized_lines) + 1:
        raise ValueError('规范化全文未完整分块')
    if digest(Path(plan['sourcePath']).read_bytes()) != plan['sourceHash'] or digest((root / 'normalized.txt').read_bytes()) != plan['normalizedHash']:
        raise ValueError('冻结来源或规范化文本已变化，须重新分片')
    relative = (root / 'normalized.txt').resolve().relative_to(run.resolve()).as_posix()
    units, candidates, seen = [], [], set()
    blocks = {row['blockId']: row for row in plan['blocks']}
    if task_id is not None and task_id not in {task['taskId'] for task in plan['tasks']}:
        raise ValueError('未知提取任务')
    for task in plan['tasks']:
        if task_id is not None and task['taskId'] != task_id:
            continue
        result = json.loads((root / task['result']).read_text(encoding='utf-8'))
        if any(result.get(key) != plan.get(key) for key in ('sourceHash', 'normalizedHash', 'planHash')) or result.get('taskId') != task['taskId']:
            raise ValueError(f'回执身份或输入指纹不匹配: {task["taskId"]}')
        assessments = result.get('assessments')
        if not isinstance(assessments, list) or any(not isinstance(row, dict) for row in assessments) or len(assessments) != len(task['blockIds']) or {row.get('blockId') for row in assessments} != set(task['blockIds']):
            raise ValueError(f'来源块未完整处置或重复/越界: {task["taskId"]}')
        for row in assessments:
            ident, disposition = row['blockId'], row.get('disposition')
            if ident in seen:
                raise ValueError(f'重复来源块: {ident}')
            seen.add(ident)
            block = blocks[ident]
            if disposition not in {'covered', 'not_applicable', 'unknown', 'out_of_scope'} or not isinstance(row.get('reason'), str) or not row['reason'].strip():
                raise ValueError(f'缺少处置及依据: {ident}')
            for key in ('rules', 'conditions', 'exceptions', 'questions'):
                if not isinstance(row.get(key), list) or any(not isinstance(value, str) or not value.strip() for value in row[key]):
                    raise ValueError(f'{ident} 的 {key} 须为字符串数组')
            if disposition == 'covered' and not row['rules']:
                raise ValueError(f'covered 来源块没有规则: {ident}')
            evidence = f'run://{relative}:{block["normalizedLine"]}-{block["normalizedLineEnd"]}'
            units.append({'schemaVersion': 1, 'unitId': ident, 'sourceIds': [plan['sourceId']],
                          'sourceExcerpt': block['text'], 'evidenceRef': evidence, 'disposition': disposition,
                          'obligationIds': [], 'reason': row['reason'],
                          'reviewRef': f'{root.relative_to(run)}/{task["result"]}', 'originalLocator': block['locator']})
            candidates.append({**row, 'evidenceRef': evidence, 'originalLocator': block['locator']})
    if task_id is not None:
        return {'status': 'PASSED', 'taskId': task_id, 'blocks': len(seen)}
    if seen != set(blocks):
        raise ValueError('全文来源块覆盖不完整')
    questions_map = {}
    for item in candidates:
        ev = item.get('evidenceRef')
        bid = item.get('blockId')
        for q in item.get('questions') or []:
            key = q.strip()
            entry = questions_map.setdefault(key, {
                'question': key,
                'blockIds': [],
                'evidenceRefs': [],
            })
            if bid and bid not in entry['blockIds']:
                entry['blockIds'].append(bid)
            if ev and ev not in entry['evidenceRefs']:
                entry['evidenceRefs'].append(ev)
    source_id = plan['sourceId']
    questions = [
        {'questionId': f'{source_id}-Q{idx:03d}', **row}
        for idx, row in enumerate(questions_map.values(), 1)
    ]
    store(root / 'units.json', units)
    store(root / 'extraction.json', {'schemaVersion': 1, 'sourceId': source_id,
                                    'sourceHash': plan['sourceHash'], 'candidates': candidates})
    store(root / 'questions.json', {'schemaVersion': 1, 'sourceId': source_id,
                                    'sourceHash': plan['sourceHash'], 'questions': questions})
    _auto_stamp_input(run, 'end')
    return {'status': 'READY_FOR_REVIEW', 'blocks': len(seen), 'units': str(root / 'units.json'),
            'candidates': str(root / 'extraction.json'), 'questions': str(root / 'questions.json'),
            'questionCount': len(questions)}


def pack_slices(slices, slots, max_chars, max_blocks):
    """Merge adjacent heading slices toward full waves of host slots, never past the size limits."""
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'argus/scripts'))
    from slots import effective_slots, pack

    slots = effective_slots(slots)
    chars = [sum(len(block['text']) for block in group) for group in slices]
    for cap in (-(-sum(chars) // slots), max_chars):  # one full wave first, then fewest full waves
        merged = [[block for i in indexes for block in slices[i]] for indexes in pack(chars, slots, cap)]
        if all(sum(len(block['text']) for block in group) <= max_chars and len(group) <= max_blocks
               for group in merged):
            return merged if len(merged) < len(slices) else slices
    return slices


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    command = commands.add_parser('select')
    command.add_argument('--config', type=Path, required=True)
    command.add_argument('--run', type=Path, required=True)
    command = commands.add_parser('prepare')
    command.add_argument('--input', type=Path, required=True)
    command.add_argument('--source-id', required=True)
    command.add_argument('--out-dir', type=Path, required=True)
    command.add_argument('--max-chars', type=int, default=8000)
    command.add_argument('--max-blocks', type=int, default=40)
    command.add_argument('--slots', type=int, help='宿主子 Agent 有效槽位；给出时把相邻小片合并到整波，不超过 max-chars/max-blocks')
    command = commands.add_parser('merge')
    command.add_argument('--out-dir', type=Path, required=True)
    command.add_argument('--run', type=Path, required=True)
    command = commands.add_parser('check')
    command.add_argument('--out-dir', type=Path, required=True)
    command.add_argument('--run', type=Path, required=True)
    command.add_argument('--task', required=True)
    args = parser.parse_args()
    try:
        if args.command == 'select':
            result = select_sources(json.loads(args.config.read_text(encoding='utf-8')), args.run.resolve())
        else:
            result = prepare(args.input, args.source_id, args.out_dir.resolve(), args.max_chars, args.max_blocks, args.slots) if args.command == 'prepare' else merge(args.out_dir.resolve(), args.run.resolve(), getattr(args, 'task', None))
    except (OSError, ValueError, KeyError, TypeError, ImportError, subprocess.CalledProcessError, zipfile.BadZipFile, ET.ParseError) as exc:
        parser.exit(2, f'BLOCKED: {exc}\n')
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
