import copy
import json
import sys
from pathlib import Path

from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import cases_tool  # noqa: E402

VALID = {
    'feature': '审批驳回后重新发起',
    'version': 'V0.3',
    'source': '审批驳回后重新发起PRD.pdf',
    'rules': [
        {'id': 'R1', 'ref': '6.1', 'text': '更多设置新增开关，默认关闭'},
        {'id': 'R2', 'ref': '4.3-6', 'text': '多人节点再次提交后任意一人审批即可'},
        {'id': 'R3', 'ref': '1.3', 'text': '不改造抄送节点'},
    ],
    'cases': [
        {'id': 'TC-001', 'group': '配置开关', 'title': '新建流程模型时开关默认关闭', 'priority': 'P1',
         'rules': ['R1'], 'preconditions': ['流程配置人已登录'],
         'steps': ['新建流程模型并打开更多设置'], 'expected': ['允许驳回后继续审批开关为关闭']},
        {'id': 'TC-002', 'group': '再次提交', 'title': '会签节点驳回后再次提交只需一人审批', 'priority': 'P0',
         'rules': ['R2'], 'preconditions': ['节点为会签，审批人为 A、B'],
         'steps': ['A 驳回', '发起人再次提交', 'A 审批通过'],
         'expected': ['流程进入下一节点，B 的待办消失']},
    ],
    'questions': [
        {'topic': '多人节点', 'question': '会签降级为或签是否适用全部审批方式？',
         'assumption': '按任意一人通过即推进编写', 'cases': ['TC-002']},
    ],
    'outOfScope': [{'rule': 'R3', 'reason': 'PRD 1.3 明确本期不做'}],
    'codeSurvey': {'baseline': 'main@31afa52',
                   'findings': ['BpmUserTaskApproveMethodEnum 现有随机一人、会签、或签、依次审批四种方式']},
}


def lint(data):
    return cases_tool.lint(data)


def test_valid_document_passes():
    errors, warnings = lint(VALID)
    assert errors == [] and warnings == []


def test_uncovered_rule_is_reported():
    data = copy.deepcopy(VALID)
    data['outOfScope'] = []
    errors, _ = lint(data)
    assert any('规则 R3 没有用例覆盖' in e for e in errors)


def test_duplicate_title_ignores_punctuation():
    data = copy.deepcopy(VALID)
    data['cases'][1]['title'] = '新建流程模型时，开关默认关闭。'
    errors, _ = lint(data)
    assert any('标题与 TC-001 相同' in e for e in errors)


def test_evasive_expected_is_rejected():
    data = copy.deepcopy(VALID)
    data['cases'][1]['expected'] = ['待确认：是否一人通过即推进']
    errors, _ = lint(data)
    assert any('回避判定' in e for e in errors)


def test_dangling_references_are_rejected():
    data = copy.deepcopy(VALID)
    data['cases'][0]['rules'] = ['R9']
    data['questions'][0]['cases'] = ['TC-999']
    errors, _ = lint(data)
    assert any('不存在的规则 R9' in e for e in errors)
    assert any('不存在的用例 TC-999' in e for e in errors)


def test_code_survey_must_record_findings_or_skip_reason():
    data = copy.deepcopy(VALID)
    del data['codeSurvey']
    assert any('codeSurvey' in e for e in lint(data)[0])
    data['codeSurvey'] = {'baseline': 'main@31afa52', 'findings': []}
    assert any('codeSurvey' in e for e in lint(data)[0])
    data['codeSurvey'] = {'skipped': '纯新功能，不改动既有行为'}
    assert lint(data) == ([], [])


def test_render_writes_named_workbook_and_readable_markdown(tmp_path):
    src = tmp_path / 'cases.json'
    src.write_text(json.dumps(VALID, ensure_ascii=False), encoding='utf-8')
    assert cases_tool.main(['render', str(src)]) == 0

    wb = load_workbook(tmp_path / '审批驳回后重新发起用例(V0.3).xlsx')
    main = wb['用例主表']
    assert [c.value for c in main[1]] == ['场景', '用例编号', '用例标题', '优先级', '前置条件',
                                          '操作步骤', '预期结果', '需求条款', '测试结果']
    assert main['G3'].value == '1. 流程进入下一节点，B 的待办消失'
    assert main['B3'].value == 'TC-002'
    assert main['H3'].value == '4.3-6'
    assert main.column_dimensions['B'].hidden and main.column_dimensions['H'].hidden
    assert main['I2'].value == '未测试'
    assert main.data_validations.dataValidation[0].formula1.startswith('"未测试,通过')
    notes = wb['待确认事项']
    assert [c.value for c in notes[2]] == ['多人节点', '会签降级为或签是否适用全部审批方式？',
                                           '按任意一人通过即推进编写', '会签节点驳回后再次提交只需一人审批']

    md = (tmp_path / 'cases.md').read_text(encoding='utf-8')
    assert '### TC-002 会签节点驳回后再次提交只需一人审批' in md
    assert '{' not in md
    assert '本轮不测' in md
    assert '源码摸底（main@31afa52）' in md and 'BpmUserTaskApproveMethodEnum' in md


def test_render_refuses_invalid_document(tmp_path):
    data = copy.deepcopy(VALID)
    data['cases'][0]['steps'] = []
    src = tmp_path / 'cases.json'
    src.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    assert cases_tool.main(['render', str(src)]) == 1
    assert not list(tmp_path.glob('*.xlsx'))
