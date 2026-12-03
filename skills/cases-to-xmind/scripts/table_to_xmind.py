#!/usr/bin/env python3
"""把 prd-to-cases 默认导出的用例 Excel/CSV 直接转成 XMind，无需重跑用例生成。

用法：
  python3 table_to_xmind.py <用例表.xlsx|.csv> [--out <目录>] [--force]

按表头名取列，列顺序、隐藏列与合并的「场景」单元格不影响转换；单元格内容逐字保留。
导图结构复用 prd-to-cases 的 render_xmind，与直接出 XMind 一致。
"""
import argparse
import csv
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'prd-to-cases' / 'scripts'))
from cases_tool import MAIN_HEADERS, render_xmind  # noqa: E402

REQUIRED = ('场景', '用例标题', '操作步骤', '预期结果')


def _text(value):
    return '' if value is None else str(value).strip()


def _records(rows):
    """首行为表头，返回 (表头, 每行 {表头: 文本})，跳过整行为空的行。"""
    rows = [[_text(v) for v in row] for row in rows]
    if not rows:
        return [], []
    headers = rows[0]
    return headers, [dict(zip(headers, row)) for row in rows[1:] if any(row)]


def read_table(path):
    """返回 (用例主表记录, 待确认事项记录, 本轮不测记录, 主表表头)。"""
    if path.suffix.lower() == '.csv':
        raw = path.read_bytes()
        try:
            text = raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            text = raw.decode('gbk')  # Excel 在中文 Windows 上另存的 CSV
        headers, main = _records(csv.reader(io.StringIO(text, newline='')))
        return main, [], [], headers

    from openpyxl import load_workbook
    wb = load_workbook(path, data_only=True)
    ws = wb['用例主表'] if '用例主表' in wb.sheetnames else wb.worksheets[0]
    headers, main = _records(ws.iter_rows(values_only=True))
    extra = {name: _records(wb[name].iter_rows(values_only=True))[1] if name in wb.sheetnames else []
             for name in ('待确认事项', '本轮不测')}
    return main, extra['待确认事项'], extra['本轮不测'], headers


def to_cases_data(main, questions, out_of_scope):
    """还原成 render_xmind 需要的 cases.json 结构；每个单元格作为一个节点原样保留。"""
    rules, cases, group = [], [], ''
    for n, row in enumerate(main, 1):
        group = row.get('场景') or group  # 合并单元格只有首行有值
        rule_id = f'R{n}'
        rules.append({'id': rule_id, 'ref': row.get('需求条款', ''), 'text': ''})
        cases.append({
            'id': row.get('用例编号') or f'TC-{n:03d}', 'group': group, 'title': row['用例标题'],
            'rules': [rule_id],
            'preconditions': [row['前置条件']] if row.get('前置条件') else [],
            'steps': [row['操作步骤']] if row['操作步骤'] else [],
            'expected': [row['预期结果']] if row['预期结果'] else [],
        })
    scope = []
    for n, row in enumerate(out_of_scope, 1):
        rules.append({'id': f'O{n}', 'ref': row.get('需求条款', ''), 'text': row.get('不测内容', '')})
        scope.append({'rule': f'O{n}', 'reason': row.get('不测原因', '')})
    return {'rules': rules, 'cases': cases,
            'questions': [{'question': q.get('问题', ''), 'assumption': q.get('当前按此编写', '')} for q in questions],
            'outOfScope': scope}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('table')
    parser.add_argument('--out', help='输出目录，默认与输入文件同目录')
    parser.add_argument('--force', action='store_true', help='覆盖已存在的同名 XMind')
    args = parser.parse_args(argv)

    src = Path(args.table)
    if src.suffix.lower() not in ('.xlsx', '.csv') or not src.is_file():
        print(f'ERROR 需要已存在的 .xlsx 或 .csv 文件：{src}')
        return 1
    main_rows, questions, out_of_scope, headers = read_table(src)
    missing = [h for h in REQUIRED if h not in headers]
    if missing:
        print(f"ERROR 缺少列：{'、'.join(missing)}；实际表头：{'、'.join(h for h in headers if h) or '（空）'}")
        print(f"      默认表头：{'、'.join(MAIN_HEADERS)}，其中{'、'.join(REQUIRED)}为必需")
        return 1
    blank = [str(n) for n, row in enumerate(main_rows, 2) if not row['用例标题']]
    if blank:
        print(f"ERROR 第 {'、'.join(blank)} 行用例标题为空")
        return 1
    if not main_rows:
        print('ERROR 用例主表没有用例')
        return 1

    out = Path(args.out) if args.out else src.parent
    target = out / f'{src.stem}.xmind'
    if target.exists() and not args.force:
        print(f'ERROR 已存在 {target}；确认覆盖后加 --force')
        return 1
    out.mkdir(parents=True, exist_ok=True)
    data = to_cases_data(main_rows, questions, out_of_scope)
    render_xmind(data, target)
    groups = dict.fromkeys(c['group'] for c in data['cases'])
    print('转换摘要：')
    print(f"- 用例 {len(data['cases'])} 条，场景 {len(groups)} 个：{'、'.join(groups)}")
    print(f"- 待确认 {len(questions)} 条，本轮不测 {len(out_of_scope)} 条")
    print(f'- 文件：{target}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
