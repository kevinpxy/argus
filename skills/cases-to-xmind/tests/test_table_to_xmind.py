import copy
import csv
import json
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import table_to_xmind  # noqa: E402
from cases_tool import MAIN_HEADERS, deliverable_name, render_csv, render_xlsx, render_xmind  # noqa: E402

DATA = {
    'feature': '审批驳回', 'version': 'V0.3',
    'rules': [
        {'id': 'R1', 'ref': '6.1', 'text': '开关默认关闭'},
        {'id': 'R2', 'ref': '4.3-6', 'text': '任意一人审批即可'},
        {'id': 'R3', 'ref': '1.3', 'text': '不改造抄送节点'},
    ],
    'cases': [
        {'id': 'TC-001', 'group': '配置开关', 'title': '新建模型时开关默认关闭', 'priority': 'P1', 'rules': ['R1'],
         'preconditions': [], 'steps': ['新建流程模型'], 'expected': ['开关为关闭']},
        {'id': 'TC-002', 'group': '再次提交', 'title': '会签驳回后一人审批即推进', 'priority': 'P0',
         'rules': ['R1', 'R2'], 'preconditions': ['节点为会签，审批人 A、B'],
         'steps': ['A 驳回', '发起人再次提交'], 'expected': ['流程进入下一节点', 'B 的待办消失']},
        {'id': 'TC-003', 'group': '再次提交', 'title': '或签驳回后一人审批即推进', 'priority': 'P1',
         'rules': ['R2'], 'preconditions': ['节点为或签'], 'steps': ['A 驳回'], 'expected': ['流程退回发起人']},
    ],
    'questions': [{'topic': '多人节点', 'question': '是否适用全部审批方式？', 'assumption': '按全部适用编写',
                   'cases': ['TC-002']}],
    'outOfScope': [{'rule': 'R3', 'reason': 'PRD 1.3 本期不做'}],
}


def _tree(path):
    """去掉随机 id 后的导图节点树。"""
    def strip(node):
        node = {k: v for k, v in node.items() if k != 'id'}
        if 'children' in node:
            node['children'] = [strip(c) for c in node['children']['attached']]
        return node
    with zipfile.ZipFile(path) as z:
        return strip(json.loads(z.read('content.json'))[0]['rootTopic'])


def _direct(tmp_path, data=DATA):
    path = tmp_path / 'direct' / deliverable_name(data, 'xmind')
    path.parent.mkdir()
    render_xmind(data, path)
    return _tree(path)


def test_default_excel_converts_to_same_mind_map_as_direct_render(tmp_path, capsys):
    src = tmp_path / deliverable_name(DATA, 'xlsx')
    render_xlsx(DATA, src)  # 含合并的场景单元格、隐藏的编号与条款列
    assert table_to_xmind.main([str(src)]) == 0
    assert _tree(src.with_suffix('.xmind')) == _direct(tmp_path)
    out = capsys.readouterr().out
    assert '用例 3 条，场景 2 个：配置开关、再次提交' in out
    assert '待确认 1 条，本轮不测 1 条' in out


def test_default_csv_converts_cases_only(tmp_path):
    src = tmp_path / deliverable_name(DATA, 'csv')
    render_csv(DATA, src)
    assert table_to_xmind.main([str(src)]) == 0
    main_only = {**copy.deepcopy(DATA), 'questions': [], 'outOfScope': []}
    assert _tree(src.with_suffix('.xmind')) == _direct(tmp_path, main_only)


def test_edited_csv_in_gbk_without_optional_columns(tmp_path):
    src = tmp_path / '手改用例.csv'
    with open(src, 'w', encoding='gbk', newline='') as f:
        csv.writer(f).writerows([['场景', '用例标题', '操作步骤', '预期结果'],
                                 ['登录', '正向-密码正确可登录', '输入正确密码', '进入首页'],
                                 ['', '异常-密码错误提示', '输入错误密码', '提示「密码错误」']])
    assert table_to_xmind.main([str(src)]) == 0
    root = _tree(src.with_suffix('.xmind'))
    assert root['title'] == '手改用例'
    [group] = root['children']
    assert group['title'] == '登录'
    assert [c['labels'] for c in group['children']] == [['TC-001'], ['TC-002']]
    assert [s['title'] for s in group['children'][0]['children']] == ['操作步骤', '预期结果']


def test_missing_required_columns_lists_actual_headers(tmp_path, capsys):
    src = tmp_path / '用例.csv'
    src.write_text('模块,标题,步骤\n登录,a,b\n', encoding='utf-8')
    assert table_to_xmind.main([str(src)]) == 1
    out = capsys.readouterr().out
    assert '缺少列：场景、用例标题、操作步骤、预期结果' in out
    assert '实际表头：模块、标题、步骤' in out
    assert '、'.join(MAIN_HEADERS) in out
    assert not src.with_suffix('.xmind').exists()


def test_existing_xmind_kept_unless_force(tmp_path, capsys):
    src = tmp_path / '用例.csv'
    render_csv(DATA, src)
    target = src.with_suffix('.xmind')
    target.write_text('人工整理过的导图', encoding='utf-8')
    assert table_to_xmind.main([str(src)]) == 1
    assert '确认覆盖后加 --force' in capsys.readouterr().out
    assert target.read_text(encoding='utf-8') == '人工整理过的导图'
    assert table_to_xmind.main([str(src), '--force']) == 0
    assert zipfile.is_zipfile(target)
