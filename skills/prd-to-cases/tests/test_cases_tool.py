import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest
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
                   'findings': [
                       {'file': 'bpm/BpmUserTaskApproveMethodEnum.java',
                        'symbol': 'BpmUserTaskApproveMethodEnum',
                        'text': '现有随机一人、会签、或签、依次审批四种方式',
                        'question': '多人节点'},
                       {'file': 'bpm/BpmTaskServiceImpl.java',
                        'symbol': 'rejectTask',
                        'text': '驳回时取消同节点其他待办并记录流转日志',
                        'cases': ['TC-002']},
                   ]},
}


def surveyed(tmp_path, files=None):
    """在临时 git 仓库提交 files，返回 codeSurvey 指向该基线的文档副本。"""
    files = files or {
        'bpm/BpmUserTaskApproveMethodEnum.java': 'public enum BpmUserTaskApproveMethodEnum { RANDOM, SEQUENTIAL }\n',
        'bpm/BpmTaskServiceImpl.java': 'public class BpmTaskServiceImpl { void rejectTask() {} }\n',
    }
    repo = tmp_path / 'repo'
    for name, body in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(body, encoding='utf-8')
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


@pytest.mark.parametrize('expected', [
    '长名称按当前APP端超出文案规则展示，不遮挡其他字段',
    '首次态和结果态符合品牌查重稿',
    '计数和卡片与本次响应一致',
    '列表数据显示正确',
])
def test_expected_referring_to_external_standard_is_rejected(expected):
    data = copy.deepcopy(VALID)
    data['cases'][1]['expected'] = [expected]
    assert lint(data)[0] == []
    assert any('无法直判' in e for e in cases_tool.vague_expected(data))


def test_quoted_ui_text_is_not_mistaken_for_vague_expected():
    data = copy.deepcopy(VALID)
    data['cases'][1]['expected'] = ['提示「显示正常」，第二页首条相似度不高于第一页末条']
    assert cases_tool.vague_expected(data) == []


def test_code_symbols_in_questions_are_rejected():
    for text in ['仅查 BrandServiceImpl 的结果', 'checkBrandNameDuplicate 返回浮点', 'LEAD_STATUSES 仅含待处理',
                 'lead_main 无审批字段', 'Web 字典 data.ts 文案不同', 'origin/main 尚无接口',
                 '权限码 crm:customer:quick-dedup:query', '输入框 maxlength=100', '请联调确认后端通路']:
        data = copy.deepcopy(VALID)
        data['questions'][0]['question'] = text
        errors, _ = lint(data)
        assert any('questions[0]' in e and '开发' in e for e in errors), text


def test_code_symbols_in_ui_case_are_rejected_but_allowed_for_api():
    data = copy.deepcopy(VALID)
    data['cases'][1]['expected'] = ['CHANGE_PENDING 展示橙色「变更审批中」']
    errors, _ = lint(data)
    assert any('TC-002' in e and '开发' in e for e in errors)
    data['cases'][1]['suite'] = 'api'
    assert lint(data)[0] == []


def test_business_wording_is_not_mistaken_for_code():
    data = copy.deepcopy(VALID)
    data['questions'][0]['question'] = 'APP 与 iPhone 端按 PRD 6.1 和 Figma 原型，85% 阈值是否一致？'
    data['cases'][1]['expected'] = ['iOS 与 Android 均提示「调整后的审批路径不经过原驳回节点，已从流程起点重新审批，请留意待办」']
    assert lint(data) == ([], [])


def test_verbose_wording_is_warned():
    data = copy.deepcopy(VALID)
    data['questions'][0]['question'] = '请确认：（1）采购共同体是否计入；（2）作废线索是否计入？'
    data['questions'][0]['assumption'] = '按' + '品牌库排除归档草稿' * 5
    data['cases'][1]['title'] = '会签节点驳回后再次提交只需任意一名审批人审批即可推进到下一节点'
    data['cases'][1]['expected'] = ['流程进入下一节点' + '，B 的待办消失且流转记录完整' * 3]
    errors, warnings = lint(data)
    assert errors == []
    text = '\n'.join(warnings)
    for key in ('多个子问题', 'assumption', '标题', '预期'):
        assert key in text, key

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
    data['codeSurvey']['findings'] = [{'file': 'bpm/A.java', 'text': '缺少 symbol'}]
    assert any('codeSurvey' in e for e in lint(data)[0])
    data['codeSurvey']['findings'] = [{'file': 'bpm/A.java', 'symbol': 'A', 'text': '未关联用例或问题'}]
    assert any('需关联至少一条 cases 或 question' in e for e in lint(data)[0])
    data['codeSurvey']['findings'] = [{'file': 'bpm/A.java', 'symbol': 'A', 'text': '坏引用', 'cases': ['TC-999'], 'question': '不存在'}]
    errs = lint(data)[0]
    assert any('不存在的用例 TC-999' in e for e in errs) and any('不存在的待确认主题 不存在' in e for e in errs)
    data['codeSurvey']['findings'] = [{'file': 'bpm/A.java', 'symbol': 'A', 'text': '单文件警告', 'cases': ['TC-001']}]
    errors, warnings = lint(data)
    assert errors == [] and any('仅引用 1 个文件' in w for w in warnings)
    data['codeSurvey'] = {'skipped': '纯新功能，不改动既有行为'}
    assert lint(data) == ([], [])
    data['codeSurvey'] = {'skipped': '展示回归，预期来自缺陷说明'}
    assert lint(data) == ([], [])
    assert cases_tool.verify_survey(data) == []


def test_verify_survey_requires_baseline_files_and_symbols_to_exist(tmp_path):
    data = surveyed(tmp_path)
    assert cases_tool.verify_survey(data) == []
    data['codeSurvey']['findings'].append(
        {'file': 'bpm/BpmTaskServiceImpl.java', 'symbol': 'inventedMethod', 'text': '编造的方法'})
    assert any('找不到符号 inventedMethod' in e for e in cases_tool.verify_survey(data))
    data['codeSurvey']['findings'][-1] = {'file': 'bpm/Invented.java', 'symbol': 'Invented', 'text': '编造的类'}
    assert cases_tool.verify_survey(data) == [
        f"codeSurvey: 基线 {data['codeSurvey']['baseline']} 中不存在文件 bpm/Invented.java（file 写仓库内相对路径）"]
    data['codeSurvey']['baseline'] = 'main@' + '0' * 40
    assert '找不到基线提交' in cases_tool.verify_survey(data)[0]
    assert cases_tool.verify_survey({'codeSurvey': {'skipped': '纯新功能'}}) == []


def test_verify_survey_rejects_baseline_behind_origin_main_and_allows_latest_or_ahead(tmp_path):
    data = surveyed(tmp_path)
    repo = Path(data['codeSurvey']['repo'])
    git = ['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@t']
    old_sha = subprocess.run([*git, 'rev-parse', 'HEAD'], capture_output=True, text=True, check=True).stdout.strip()
    (repo / 'bpm/BpmTaskServiceImpl.java').write_text(
        'public class BpmTaskServiceImpl { void rejectTask() {} void latest() {} }\n', encoding='utf-8')
    subprocess.run([*git, 'add', '.'], check=True)
    subprocess.run([*git, 'commit', '-qm', 'latest'], check=True)
    latest_sha = subprocess.run([*git, 'rev-parse', 'HEAD'], capture_output=True, text=True, check=True).stdout.strip()
    subprocess.run([*git, 'update-ref', 'refs/remotes/origin/main', latest_sha], check=True)

    data['codeSurvey']['baseline'] = f'main@{old_sha}'
    errors = cases_tool.verify_survey(data)
    assert any(f'落后于 origin/main@{latest_sha[:7]}' in e for e in errors), errors

    data['codeSurvey']['baseline'] = f'origin/main@{latest_sha}'
    assert cases_tool.verify_survey(data) == []

    (repo / 'bpm/BpmTaskServiceImpl.java').write_text(
        'public class BpmTaskServiceImpl { void rejectTask() {} void feature() {} }\n', encoding='utf-8')
    subprocess.run([*git, 'add', '.'], check=True)
    subprocess.run([*git, 'commit', '-qm', 'feature'], check=True)
    feature_sha = subprocess.run([*git, 'rev-parse', 'HEAD'], capture_output=True, text=True, check=True).stdout.strip()
    data['codeSurvey']['baseline'] = f'feature@{feature_sha}'
    assert cases_tool.verify_survey(data) == []


def test_verify_survey_supports_multi_repo_finding_override(tmp_path):
    data = surveyed(tmp_path)
    fe = tmp_path / 'frontend'
    (fe / 'src/RejectModal.vue').parent.mkdir(parents=True, exist_ok=True)
    (fe / 'src/RejectModal.vue').write_text('<script>function submitReject() {}</script>\n', encoding='utf-8')
    git = ['git', '-C', str(fe), '-c', 'user.name=t', '-c', 'user.email=t@t']
    subprocess.run(['git', 'init', '-q', str(fe)], check=True)
    subprocess.run([*git, 'add', '.'], check=True)
    subprocess.run([*git, 'commit', '-qm', 'fe'], check=True)
    fe_sha = subprocess.run([*git, 'rev-parse', 'HEAD'], capture_output=True, text=True, check=True).stdout.strip()
    data['codeSurvey']['findings'].append({
        'repo': str(fe), 'baseline': f'main@{fe_sha}',
        'file': 'src/RejectModal.vue', 'symbol': 'submitReject',
        'text': '前端驳回弹窗提交参数',
    })
    assert cases_tool.verify_survey(data) == []


def test_lint_command_rejects_unverifiable_survey(tmp_path, capsys):
    src = tmp_path / 'cases.json'
    src.write_text(json.dumps(VALID, ensure_ascii=False), encoding='utf-8')
    assert cases_tool.main(['lint', str(src)]) == 1
    assert '找不到基线提交' in capsys.readouterr().out


def test_lint_command_rejects_vague_expected(tmp_path, capsys):
    data = copy.deepcopy(VALID)
    data['cases'][1]['expected'] = ['首次态和结果态符合品牌查重稿']
    src = tmp_path / 'cases.json'
    src.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    assert cases_tool.main(['lint', str(src)]) == 1
    assert '无法直判' in capsys.readouterr().out


def test_lint_reports_missing_file_without_traceback(tmp_path, capsys):
    missing = tmp_path / 'cases' / 'cases.json'
    assert cases_tool.main(['lint', str(missing)]) == 1
    assert f'ERROR 文件不存在：{missing}' in capsys.readouterr().out


def test_render_writes_named_workbook_without_markdown(tmp_path, capsys):
    src = tmp_path / 'cases.json'
    data = surveyed(tmp_path)
    src.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    assert cases_tool.main(['render', str(src), '--out', str(tmp_path / 'default')]) == 0
    assert [f.suffix for f in (tmp_path / 'default').iterdir()] == ['.xmind']
    capsys.readouterr()
    assert cases_tool.main(['render', str(src), '--format', 'xlsx']) == 0
    out = capsys.readouterr().out
    assert '用例 2 条，覆盖规则 3 条' in out and '分组：配置开关 1、再次提交 1' in out
    assert '查证 2 个文件，发现 2 条' in out and '待确认 1 条，本轮不测 1 条' in out
    assert not (tmp_path / 'cases.md').exists()

    xlsx = tmp_path / '审批驳回后重新发起用例(V0.3).xlsx'
    wb = load_workbook(xlsx)
    main = wb['用例主表']
    assert [c.value for c in main[1]] == ['场景', '用例编号', '用例标题', '前置条件',
                                          '操作步骤', '预期结果', '需求条款', '测试结果']
    assert main['E2'].value == '新建流程模型并打开更多设置'
    assert main['D3'].value == '节点为会签，审批人为 A、B'
    assert main['E3'].value == '1. A 驳回\n2. 发起人再次提交\n3. A 审批通过'
    assert main['F3'].value == '流程进入下一节点，B 的待办消失'
    assert main['B3'].value == 'TC-002'
    assert main['G3'].value == '4.3-6'
    assert main.column_dimensions['B'].hidden and main.column_dimensions['G'].hidden
    assert main['H2'].value == '未测试'
    assert main.data_validations.dataValidation[0].formula1.startswith('"未测试,通过')
    notes = wb['待确认事项']
    assert [c.value for c in notes[2]] == ['多人节点', '会签降级为或签是否适用全部审批方式？',
                                           '按任意一人通过即推进编写', '会签节点驳回后再次提交只需一人审批']
    oos = wb['本轮不测']
    assert [c.value for c in oos[1]] == ['需求条款', '不测内容', '不测原因']
    assert [c.value for c in oos[2]] == ['1.3', '不改造抄送节点', 'PRD 1.3 明确本期不做']
    assert cases_tool.review_matches(xlsx, data, 'xlsx')
    stale = copy.deepcopy(data)
    stale['cases'][0]['title'] = '改了标题未重渲染'
    assert not cases_tool.review_matches(xlsx, stale, 'xlsx')


def test_render_xmind_writes_mind_map_only(tmp_path, capsys):
    import zipfile
    src = tmp_path / 'cases.json'
    data = surveyed(tmp_path)
    src.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    assert cases_tool.main(['render', str(src), '--format', 'xmind']) == 0
    xmind = tmp_path / '审批驳回后重新发起用例(V0.3).xmind'
    assert str(xmind) in capsys.readouterr().out
    assert not list(tmp_path.glob('*.xlsx')) and not (tmp_path / 'cases.md').exists()

    with zipfile.ZipFile(xmind) as z:
        assert {'content.json', 'metadata.json', 'manifest.json'} <= set(z.namelist())
        root = json.loads(z.read('content.json'))[0]['rootTopic']
    assert root['title'] == '审批驳回后重新发起用例(V0.3)'
    branches = {t['title']: t for t in root['children']['attached']}
    assert list(branches) == ['配置开关', '再次提交', '待确认事项', '本轮不测']
    [oos] = branches['本轮不测']['children']['attached']
    assert oos['title'] == '1.3 不改造抄送节点'
    assert [c['title'] for c in oos['children']['attached']] == ['不测原因：PRD 1.3 明确本期不做']
    case = branches['再次提交']['children']['attached'][0]
    assert case['title'] == '会签节点驳回后再次提交只需一人审批'
    assert 'markers' not in case
    assert case['labels'] == ['TC-002', '4.3-6']
    parts = {t['title']: [c['title'] for c in t['children']['attached']] for t in case['children']['attached']}
    assert parts['前置条件'] == ['节点为会签，审批人为 A、B']
    assert parts['操作步骤'] == ['1. A 驳回\n2. 发起人再次提交\n3. A 审批通过']
    assert parts['预期结果'] == ['流程进入下一节点，B 的待办消失']
    assert cases_tool.review_matches(xmind, data, 'xmind')
    stale = copy.deepcopy(data)
    stale['cases'][0]['title'] = '改了标题未重渲染'
    assert not cases_tool.review_matches(xmind, stale, 'xmind')


def test_render_csv_writes_main_table_only(tmp_path):
    import csv
    src = tmp_path / 'cases.json'
    data = surveyed(tmp_path)
    src.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    assert cases_tool.main(['render', str(src), '--format', 'csv']) == 0
    assert not list(tmp_path.glob('*.xlsx')) and not list(tmp_path.glob('*.xmind')) and not (tmp_path / 'cases.md').exists()
    csv_path = tmp_path / '审批驳回后重新发起用例(V0.3).csv'
    with open(csv_path, encoding='utf-8-sig', newline='') as f:
        rows = list(csv.reader(f))
    assert rows[0] == ['场景', '用例编号', '用例标题', '前置条件', '操作步骤', '预期结果', '需求条款', '测试结果']
    assert rows[1][4] == '新建流程模型并打开更多设置'
    assert rows[2][1] == 'TC-002'
    assert rows[2][4] == '1. A 驳回\n2. 发起人再次提交\n3. A 审批通过'
    assert rows[2][5] == '流程进入下一节点，B 的待办消失'
    assert cases_tool.review_matches(csv_path, data, 'csv')
    stale = copy.deepcopy(data)
    stale['cases'][0]['title'] = '改了标题未重渲染'
    assert not cases_tool.review_matches(csv_path, stale, 'csv')


def test_render_accepts_exactly_one_known_format(tmp_path):
    src = tmp_path / 'cases.json'
    src.write_text(json.dumps(surveyed(tmp_path), ensure_ascii=False), encoding='utf-8')
    for value in ('pdf', 'xlsx,csv'):
        with pytest.raises(SystemExit):
            cases_tool.main(['render', str(src), '--format', value])


def test_render_xlsx_auto_expands_row_height_for_wrapped_text(tmp_path):
    data = surveyed(tmp_path)
    long_line = '页面提示调整后的审批路径不再经过原驳回节点并自动从流程起点重新发起审批且保留原申请编号不新建记录'
    data['cases'][0]['expected'] = [long_line]
    data['cases'].append({
        'id': 'TC-003', 'group': '再次提交', 'title': '短标题', 'priority': 'P1',
        'rules': ['R2'], 'preconditions': ['前置短'], 'steps': ['步骤短'], 'expected': ['预期短'],
    })
    data['cases'].append({
        'id': 'TC-004', 'group': '超长独立场景名称需要折行展示', 'title': '短标题二', 'priority': 'P1',
        'rules': ['R2'], 'preconditions': ['前置短'], 'steps': ['步骤短'], 'expected': ['预期短'],
    })
    data['questions'][0]['question'] = long_line * 2
    out = tmp_path / 'out.xlsx'
    cases_tool.render_xlsx(data, out)

    wb = load_workbook(out)
    main = wb['用例主表']
    assert main.row_dimensions[1].height >= 26
    # 单行无换行符的长中文预期必须按列宽折行撑开，不能停留在单行高度
    assert main.row_dimensions[2].height >= 60
    # 单行独立超长分组名也必须撑开，避免场景列被截断
    assert main.row_dimensions[5].height >= 60
    # 待确认事项中的单行无换行符长问题同样按列宽折行撑开
    notes = wb['待确认事项']
    assert notes.row_dimensions[1].height >= 26
    assert notes.row_dimensions[2].height >= 90


def test_render_xlsx_hidden_columns_do_not_bloat_row_height(tmp_path):
    data = surveyed(tmp_path)
    data['rules'].extend({'id': f'R{i}', 'ref': f'6.{i}-10', 'text': f'规则{i}'} for i in range(4, 15))
    data['cases'][0]['rules'] = [f'R{i}' for i in range(1, 15) if i != 3]
    out = tmp_path / 'hidden.xlsx'
    cases_tool.render_xlsx(data, out)

    wb = load_workbook(out)
    main = wb['用例主表']
    # 隐藏列 G 塞入大量条款编号不应撑大可见行高
    assert main.row_dimensions[2].height <= 44


def test_lint_rejects_group_names_differing_only_by_whitespace_or_punctuation():
    data = copy.deepcopy(VALID)
    data['cases'][0]['group'] = '匹配范围'
    data['cases'][1]['group'] = '匹配 范围'
    errors, _ = lint(data)
    assert any('场景「匹配 范围」与「匹配范围」仅差空白或标点' in e for e in errors)

    data['cases'][1]['group'] = '匹配范围：'
    errors, _ = lint(data)
    assert any('场景「匹配范围：」与「匹配范围」仅差空白或标点' in e for e in errors)

    data['cases'][1]['group'] = ' 匹配范围 '
    assert lint(data) == ([], [])


def test_render_groups_interleaved_scenarios_consistently_across_formats(tmp_path, capsys):
    import csv
    import zipfile

    data = surveyed(tmp_path)
    data['cases'] = [
        {'id': 'TC-001', 'group': '入口状态', 'title': '正向-入口一', 'priority': 'P0',
         'rules': ['R1'], 'preconditions': ['前置'], 'steps': ['步骤'], 'expected': ['预期一']},
        {'id': 'TC-002', 'group': '结果汇总', 'title': '正向-汇总排序', 'priority': 'P1',
         'rules': ['R2'], 'preconditions': ['前置'], 'steps': ['步骤'], 'expected': ['预期二']},
        {'id': 'TC-003', 'group': '匹配范围', 'title': '正向-权限过滤', 'priority': 'P1',
         'rules': ['R2'], 'preconditions': ['前置'], 'steps': ['步骤'], 'expected': ['预期三']},
        {'id': 'TC-004', 'group': ' 结果汇总 ', 'title': '正向-纵向查看', 'priority': 'P1',
         'rules': ['R2'], 'preconditions': ['前置'], 'steps': ['步骤'], 'expected': ['预期四']},
        {'id': 'TC-005', 'group': '匹配范围', 'title': '正向-草稿不出现', 'priority': 'P0',
         'rules': ['R2'], 'preconditions': ['前置'], 'steps': ['步骤'], 'expected': ['预期五']},
        {'id': 'TC-006', 'group': '匹配范围', 'title': '正向-未转化线索命中', 'priority': 'P0',
         'rules': ['R2'], 'preconditions': ['前置'], 'steps': ['步骤'], 'expected': ['预期六']},
        {'id': 'TC-007', 'group': '入口状态', 'title': '正向-入口二', 'priority': 'P1',
         'rules': ['R1'], 'preconditions': ['前置'], 'steps': ['步骤'], 'expected': ['预期七']},
    ]
    data['questions'][0]['cases'] = ['TC-002']
    data['codeSurvey']['findings'][1]['cases'] = ['TC-002']
    src = tmp_path / 'cases.json'
    src.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')

    expected_order = [
        ('入口状态', 'TC-001'), ('入口状态', 'TC-007'),
        ('结果汇总', 'TC-002'), ('结果汇总', 'TC-004'),
        ('匹配范围', 'TC-003'), ('匹配范围', 'TC-005'), ('匹配范围', 'TC-006'),
    ]

    assert cases_tool.main(['render', str(src), '--format', 'xlsx']) == 0
    assert '分组：入口状态 2、结果汇总 2、匹配范围 3' in capsys.readouterr().out
    xlsx = tmp_path / '审批驳回后重新发起用例(V0.3).xlsx'
    wb = load_workbook(xlsx)
    main = wb['用例主表']
    assert [main.cell(r, 2).value for r in range(2, 9)] == [cid for _, cid in expected_order]
    assert {str(rng) for rng in main.merged_cells.ranges} == {'A2:A3', 'A4:A5', 'A6:A8'}
    assert [main['A2'].value, main['A4'].value, main['A6'].value] == ['入口状态', '结果汇总', '匹配范围']
    assert cases_tool.review_matches(xlsx, data, 'xlsx')

    assert cases_tool.main(['render', str(src), '--format', 'csv']) == 0
    capsys.readouterr()
    csv_path = tmp_path / '审批驳回后重新发起用例(V0.3).csv'
    with open(csv_path, encoding='utf-8-sig', newline='') as f:
        rows = list(csv.reader(f))
    assert [(row[0], row[1]) for row in rows[1:]] == expected_order
    assert cases_tool.review_matches(csv_path, data, 'csv')

    assert cases_tool.main(['render', str(src), '--format', 'xmind']) == 0
    capsys.readouterr()
    xmind = tmp_path / '审批驳回后重新发起用例(V0.3).xmind'
    with zipfile.ZipFile(xmind) as z:
        root = json.loads(z.read('content.json'))[0]['rootTopic']
    case_branches = [t for t in root['children']['attached'] if t['title'] not in {'待确认事项', '本轮不测'}]
    assert [b['title'] for b in case_branches] == ['入口状态', '结果汇总', '匹配范围']
    assert [[c['labels'][0] for c in b['children']['attached']] for b in case_branches] == [
        ['TC-001', 'TC-007'], ['TC-002', 'TC-004'], ['TC-003', 'TC-005', 'TC-006'],
    ]
    assert cases_tool.review_matches(xmind, data, 'xmind')


def test_render_numbers_only_multi_item_lists_and_groups_xmind_items_in_one_node(tmp_path):
    import csv
    import zipfile

    data = surveyed(tmp_path)
    data['cases'][0]['preconditions'] = []
    data['cases'][0]['expected'] = ['开关默认关闭', '不展示历史数据迁移提示']
    data['cases'][1]['preconditions'] = ['节点为会签，审批人为 A、B', '已开启驳回后继续审批开关']
    src = tmp_path / 'cases.json'
    src.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')

    assert cases_tool.main(['render', str(src), '--format', 'xlsx']) == 0
    wb = load_workbook(tmp_path / '审批驳回后重新发起用例(V0.3).xlsx')
    main = wb['用例主表']
    assert main['D2'].value in (None, '')
    assert main['E2'].value == '新建流程模型并打开更多设置'
    assert main['F2'].value == '1. 开关默认关闭\n2. 不展示历史数据迁移提示'
    assert main['D3'].value == '1. 节点为会签，审批人为 A、B\n2. 已开启驳回后继续审批开关'

    assert cases_tool.main(['render', str(src), '--format', 'csv']) == 0
    with open(tmp_path / '审批驳回后重新发起用例(V0.3).csv', encoding='utf-8-sig', newline='') as f:
        rows = list(csv.reader(f))
    assert rows[1][3] == ''
    assert rows[1][4] == '新建流程模型并打开更多设置'
    assert rows[1][5] == '1. 开关默认关闭\n2. 不展示历史数据迁移提示'
    assert rows[2][3] == '1. 节点为会签，审批人为 A、B\n2. 已开启驳回后继续审批开关'

    assert cases_tool.main(['render', str(src), '--format', 'xmind']) == 0
    with zipfile.ZipFile(tmp_path / '审批驳回后重新发起用例(V0.3).xmind') as z:
        root = json.loads(z.read('content.json'))[0]['rootTopic']
    branches = {t['title']: t for t in root['children']['attached']}
    tc1 = branches['配置开关']['children']['attached'][0]
    tc1_parts = {t['title']: [c['title'] for c in t['children']['attached']] for t in tc1['children']['attached']}
    assert '前置条件' not in tc1_parts
    assert tc1_parts['操作步骤'] == ['新建流程模型并打开更多设置']
    assert tc1_parts['预期结果'] == ['1. 开关默认关闭\n2. 不展示历史数据迁移提示']
    tc2 = branches['再次提交']['children']['attached'][0]
    tc2_parts = {t['title']: [c['title'] for c in t['children']['attached']] for t in tc2['children']['attached']}
    assert tc2_parts['前置条件'] == ['1. 节点为会签，审批人为 A、B\n2. 已开启驳回后继续审批开关']
    assert tc2_parts['操作步骤'] == ['1. A 驳回\n2. 发起人再次提交\n3. A 审批通过']
    assert tc2_parts['预期结果'] == ['流程进入下一节点，B 的待办消失']


def test_render_refuses_invalid_document(tmp_path):
    data = copy.deepcopy(VALID)
    data['cases'][0]['steps'] = []
    src = tmp_path / 'cases.json'
    src.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    assert cases_tool.main(['render', str(src)]) == 1
    assert not list(tmp_path.glob('*.xlsx'))


def _edit_xmind(path, edit):
    import zipfile
    with zipfile.ZipFile(path) as z:
        files = {name: z.read(name) for name in z.namelist()}
    content = json.loads(files['content.json'])
    edit(content[0]['rootTopic'])
    files['content.json'] = json.dumps(content, ensure_ascii=False).encode()
    with zipfile.ZipFile(path, 'w') as z:
        for name, body in files.items():
            z.writestr(name, body)


def test_import_xmind_reports_identity_and_text_changes(tmp_path, capsys):
    data = surveyed(tmp_path)
    src = tmp_path / 'cases.json'
    src.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    assert cases_tool.main(['render', str(src), '--format', 'xmind']) == 0
    xmind = tmp_path / '审批驳回后重新发起用例(V0.3).xmind'

    def edit(root):
        groups = {t['title']: t for t in root['children']['attached']}
        tc1 = groups['配置开关']['children']['attached'][0]
        del groups['配置开关']['children']
        groups['再次提交']['children']['attached'].insert(0, tc1)  # 移动分组不改身份
        tc2 = groups['再次提交']['children']['attached'][1]
        parts = {t['title']: t for t in tc2['children']['attached']}
        parts['预期结果']['children']['attached'][0]['title'] = '1. 流程进入下一节点\n2. B 的待办消失'
        groups['再次提交']['children']['attached'].append({
            'id': 'new', 'title': '新增一条', 'children': {'attached': [
                {'id': 's', 'title': '操作步骤', 'children': {'attached': [{'id': 'x', 'title': '点击提交'}]}},
                {'id': 'e', 'title': '预期结果', 'children': {'attached': [{'id': 'y', 'title': '提示成功'}]}}]}})

    _edit_xmind(xmind, edit)
    capsys.readouterr()
    assert cases_tool.main(['import', str(src), '--review', str(xmind)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['sourceHash'] and report['removed'] == []
    assert [c['title'] for c in report['added']] == ['新增一条']
    assert report['added'][0]['steps'] == ['点击提交'] and report['added'][0]['preconditions'] == []
    assert report['modified'] == {
        'TC-001': {'group': {'before': '配置开关', 'after': '再次提交'}},
        'TC-002': {'expected': {'before': ['流程进入下一节点，B 的待办消失'],
                                'after': ['流程进入下一节点', 'B 的待办消失']}}}
    assert report['questions'] == {'changed': False} and report['outOfScope'] == {'changed': False}


def test_import_xmind_reports_removed_and_duplicate_ids(tmp_path, capsys):
    data = surveyed(tmp_path)
    src = tmp_path / 'cases.json'
    src.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    assert cases_tool.main(['render', str(src), '--format', 'xmind']) == 0
    xmind = tmp_path / '审批驳回后重新发起用例(V0.3).xmind'

    def edit(root):
        groups = {t['title']: t for t in root['children']['attached']}
        groups['配置开关']['children']['attached'][0]['labels'] = ['TC-002']
        groups['待确认事项']['children']['attached'][0]['title'] = '改过的问题'

    _edit_xmind(xmind, edit)
    capsys.readouterr()
    assert cases_tool.main(['import', str(src), '--review', str(xmind)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['removed'] == ['TC-001'] and report['duplicates'] == ['TC-002']
    assert report['questions']['changed'] is True


def _render(tmp_path, fmt):
    src = tmp_path / 'cases.json'
    src.write_text(json.dumps(surveyed(tmp_path), ensure_ascii=False), encoding='utf-8')
    assert cases_tool.main(['render', str(src), '--format', fmt]) == 0
    return src, tmp_path / f'审批驳回后重新发起用例(V0.3).{fmt}'


def _import(src, review, capsys):
    capsys.readouterr()
    assert cases_tool.main(['import', str(src), '--review', str(review)]) == 0
    return json.loads(capsys.readouterr().out)


@pytest.mark.parametrize('fmt', ['xmind', 'xlsx', 'csv'])
def test_import_unchanged_review_reports_no_diff(tmp_path, capsys, fmt):
    src, review = _render(tmp_path, fmt)
    report = _import(src, review, capsys)
    assert (report['added'], report['removed'], report['modified'], report['duplicates']) == ([], [], {}, [])


def test_import_xlsx_reports_text_changes_new_rows_and_sheet_edits(tmp_path, capsys):
    src, xlsx = _render(tmp_path, 'xlsx')
    wb = load_workbook(xlsx)
    main = wb['用例主表']
    col = {cell.value: cell.column for cell in main[1]}
    row = next(r for r in range(2, main.max_row + 1) if main.cell(r, col['用例编号']).value == 'TC-002')
    main.cell(row, col['预期结果']).value = '1. 流程进入下一节点\n2. B 的待办消失'
    main.cell(row, col['测试结果']).value = '通过'  # 结果列不算用例内容
    new = main.max_row + 1  # 场景列留空，视同合并单元格沿用上一行
    main.cell(new, col['用例标题']).value = '新增一条'
    main.cell(new, col['操作步骤']).value = '点击提交'
    main.cell(new, col['预期结果']).value = '提示成功'
    wb['本轮不测'].cell(2, 3).value = '改过的原因'
    wb.save(xlsx)

    report = _import(src, xlsx, capsys)
    assert report['modified'] == {'TC-002': {'expected': {'before': ['流程进入下一节点，B 的待办消失'],
                                                          'after': ['流程进入下一节点', 'B 的待办消失']}}}
    assert report['added'] == [{'group': '再次提交', 'title': '新增一条', 'preconditions': [],
                                'steps': ['点击提交'], 'expected': ['提示成功']}]
    assert report['questions'] == {'changed': False} and report['outOfScope'] == {'changed': True}


def test_import_csv_reports_removed_and_duplicate_ids(tmp_path, capsys):
    import csv
    src, path = _render(tmp_path, 'csv')
    with open(path, encoding='utf-8-sig', newline='') as f:
        rows = list(csv.reader(f))
    header = rows[0]
    tc2 = next(r for r in rows if r[header.index('用例编号')] == 'TC-002')
    rows = [header, tc2, tc2]
    with open(path, 'w', encoding='utf-8-sig', newline='') as f:
        csv.writer(f).writerows(rows)

    report = _import(src, path, capsys)
    assert report['removed'] == ['TC-001'] and report['duplicates'] == ['TC-002']
    assert report['questions'] == {'changed': None} and report['outOfScope'] == {'changed': None}


def test_import_rejects_unknown_format_and_missing_columns(tmp_path, capsys):
    src, path = _render(tmp_path, 'csv')
    other = tmp_path / 'review.txt'
    other.write_text('x', encoding='utf-8')
    capsys.readouterr()
    assert cases_tool.main(['import', str(src), '--review', str(other)]) == 1
    assert 'ERROR' in capsys.readouterr().out
    path.write_text('场景,用例标题\n配置开关,x\n', encoding='utf-8-sig')
    assert cases_tool.main(['import', str(src), '--review', str(path)]) == 1
    assert '用例编号' in capsys.readouterr().out


def test_render_without_format_reuses_existing_deliverable_format(tmp_path):
    data = surveyed(tmp_path)
    src = tmp_path / 'cases.json'
    src.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    assert cases_tool.main(['render', str(src), '--format', 'xmind']) == 0

    data['cases'][0]['title'] = '评审后修订的标题'
    src.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    assert cases_tool.main(['render', str(src)]) == 0
    assert not list(tmp_path.glob('*.xlsx'))
    assert cases_tool.review_matches(tmp_path / '审批驳回后重新发起用例(V0.3).xmind', data, 'xmind')


def test_render_refreshes_every_existing_format_so_deliverables_stay_in_sync(tmp_path, capsys):
    data = surveyed(tmp_path)
    src = tmp_path / 'cases.json'
    src.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    assert cases_tool.main(['render', str(src), '--format', 'xmind']) == 0

    data['cases'][0]['title'] = '评审后修订的标题'
    src.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    capsys.readouterr()
    assert cases_tool.main(['render', str(src), '--format', 'xlsx']) == 0
    out = capsys.readouterr().out
    for ext in ('xlsx', 'xmind'):
        path = tmp_path / f'审批驳回后重新发起用例(V0.3).{ext}'
        assert cases_tool.review_matches(path, data, ext)
        assert str(path) in out


def test_render_carries_format_across_version_bump_and_flags_old_version(tmp_path, capsys):
    data = surveyed(tmp_path)
    src = tmp_path / 'cases.json'
    src.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    assert cases_tool.main(['render', str(src), '--format', 'xmind']) == 0
    (tmp_path / 'review').mkdir()
    (tmp_path / '审批驳回后重新发起用例(V0.3)-评审版.xlsx').write_bytes(b'user file')

    data['version'] = 'V0.4'
    src.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    capsys.readouterr()
    assert cases_tool.main(['render', str(src)]) == 0
    out = capsys.readouterr().out
    assert cases_tool.review_matches(tmp_path / '审批驳回后重新发起用例(V0.4).xmind', data, 'xmind')
    assert not (tmp_path / '审批驳回后重新发起用例(V0.4).xlsx').exists()
    assert 'WARN' in out and '审批驳回后重新发起用例(V0.3).xmind' in out
    assert (tmp_path / '审批驳回后重新发起用例(V0.3)-评审版.xlsx').read_bytes() == b'user file'


def test_actors_validation_covers_multi_role_and_same_role_instances():
    data = copy.deepcopy(VALID)
    data['cases'][1]['actors'] = [
        {'alias': '发起人', 'role': 'applicant'},
        {'alias': 'A', 'role': 'approver'},
        {'alias': 'B', 'role': 'approver', 'tenant': 't1'},
    ]
    assert lint(data) == ([], [])

    data['cases'][1]['actors'] = [{'alias': 'A', 'role': 'approver'}]
    assert any('两个及以上' in e for e in lint(data)[0])

    data['cases'][1]['actors'] = [{'alias': 'A', 'role': 'approver'}, {'alias': 'A', 'role': 'approver'}]
    assert any('重复' in e for e in lint(data)[0])

    data['cases'][1]['actors'] = [{'alias': 'A', 'role': 'approver'}, {'alias': '丙', 'role': 'approver'}]
    assert any('未出现' in e for e in lint(data)[0])

    data['cases'][1]['actors'] = [{'alias': 'A', 'role': 'approver', 'extra': 'x'}, {'alias': 'B', 'role': 'approver'}]
    assert any('须写 alias 与账号角色 role' in e for e in lint(data)[0])

