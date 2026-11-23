import copy
import json
import subprocess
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
    'codeSurvey': {'repo': '/repo', 'baseline': 'main@31afa52',
                   'findings': [{'file': 'bpm/BpmUserTaskApproveMethodEnum.java',
                                 'text': '现有随机一人、会签、或签、依次审批四种方式'}]},
}


def surveyed(tmp_path, files=('bpm/BpmUserTaskApproveMethodEnum.java',)):
    """在临时 git 仓库提交 files，返回 codeSurvey 指向该基线的文档副本。"""
    repo = tmp_path / 'repo'
    for name in files:
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text('enum', encoding='utf-8')
    git = ['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@t']
    subprocess.run(['git', 'init', '-q', str(repo)], check=True)
    subprocess.run([*git, 'add', '.'], check=True)
    subprocess.run([*git, 'commit', '-qm', 'base'], check=True)
    sha = subprocess.run([*git, 'rev-parse', 'HEAD'], capture_output=True, text=True, check=True).stdout.strip()
    data = copy.deepcopy(VALID)
    data['codeSurvey'].update(repo=str(repo), baseline=f'main@{sha}')
    return data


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
    data['codeSurvey'] = {'repo': '/repo', 'baseline': 'main@31afa52', 'findings': []}
    assert any('codeSurvey' in e for e in lint(data)[0])
    data['codeSurvey']['findings'] = ['BpmUserTaskApproveMethodEnum 四种方式']
    assert any('codeSurvey' in e for e in lint(data)[0])
    data['codeSurvey'] = {'skipped': '纯新功能，不改动既有行为'}
    assert lint(data) == ([], [])


def test_verify_survey_requires_baseline_and_files_to_exist(tmp_path):
    data = surveyed(tmp_path)
    assert cases_tool.verify_survey(data) == []
    data['codeSurvey']['findings'].append({'file': 'bpm/Invented.java', 'text': '编造的类'})
    assert cases_tool.verify_survey(data) == [
        f"codeSurvey: 基线 {data['codeSurvey']['baseline']} 中不存在文件 bpm/Invented.java（file 写仓库内相对路径）"]
    data['codeSurvey']['baseline'] = 'main@' + '0' * 40
    assert '找不到基线提交' in cases_tool.verify_survey(data)[0]
    assert cases_tool.verify_survey({'codeSurvey': {'skipped': '纯新功能'}}) == []


def test_lint_command_rejects_unverifiable_survey(tmp_path, capsys):
    src = tmp_path / 'cases.json'
    src.write_text(json.dumps(VALID, ensure_ascii=False), encoding='utf-8')
    assert cases_tool.main(['lint', str(src)]) == 1
    assert '找不到基线提交' in capsys.readouterr().out


def test_render_writes_named_workbook_and_readable_markdown(tmp_path, capsys):
    src = tmp_path / 'cases.json'
    src.write_text(json.dumps(surveyed(tmp_path), ensure_ascii=False), encoding='utf-8')
    assert cases_tool.main(['render', str(src)]) == 0
    out = capsys.readouterr().out
    assert '用例 2 条，覆盖规则 3 条' in out and '分组：配置开关 1、再次提交 1' in out
    assert '发现 1 条' in out and '待确认 1 条，本轮不测 1 条' in out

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
    assert '`bpm/BpmUserTaskApproveMethodEnum.java`：现有随机一人' in md


def test_render_refuses_invalid_document(tmp_path):
    data = copy.deepcopy(VALID)
    data['cases'][0]['steps'] = []
    src = tmp_path / 'cases.json'
    src.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    assert cases_tool.main(['render', str(src)]) == 1
    assert not list(tmp_path.glob('*.xlsx'))
