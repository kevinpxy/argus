import json
import importlib.util
import hashlib
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from openpyxl import load_workbook

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/render_review_table.py'
SKILLS = SCRIPT.parents[2]
sys.path.insert(0, str(SCRIPT.parent))


class ReviewTableTest(unittest.TestCase):
    def test_group_must_be_short_module_not_title_copy(self):
        spec = importlib.util.spec_from_file_location("render", SCRIPT)
        module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        row = {'caseId': 'C1', 'title': '加签处理人重新发起且路径不经过原节点',
               'group': '加签处理人重新发起且路径不经过原节点',
               'fixtures': ['已启用'], 'steps': ['驳回'], 'expected': ['从起点重审']}
        issues = module.presentation_issues({'cases': [row]}, None)
        self.assertTrue(any('照抄用例标题' in issue for issue in issues), issues)
        row['group'] = '多人节点由原审批人驳回后继续且路径仍经过'
        issues = module.presentation_issues({'cases': [row]}, None)
        self.assertTrue(any('场景名称过长' in issue for issue in issues), issues)
        row['group'] = '重新发起'
        self.assertEqual(module.presentation_issues({'cases': [row]}, None), [])

    def test_numbered_keeps_embedded_flow_record_lines(self):
        spec = importlib.util.spec_from_file_location("render", SCRIPT)
        module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        text = module.numbered(['从 C 开始，按照 C>D 流转', '流转记录：\n- C 驳回\n- B 通过'])
        self.assertEqual(text.split('\n'), ['1. 从 C 开始，按照 C>D 流转', '2. 流转记录：', '- C 驳回', '- B 通过'])

    def test_render_main_groups_non_adjacent_same_group_and_keeps_mapping_accurate(self):
        spec = importlib.util.spec_from_file_location("render", SCRIPT)
        module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        from openpyxl import Workbook
        wb = Workbook()
        units = [
            {'case': {'caseId': 'C1', 'steps': [{'id': 's1'}], 'assertions': [{'stepId': 's1'}]},
             'row': {'group': '核心流转', 'title': '流转1', 'fixtures': ['前'], 'steps': ['步1'], 'expected': ['结1']},
             'stepSources': [['s1']], 'expectedSources': [[0]], 'stepExemptions': {}, 'assertionExemptions': {}},
            {'case': {'caseId': 'C2', 'steps': [{'id': 's1'}], 'assertions': [{'stepId': 's1'}]},
             'row': {'group': '操作记录', 'title': '记录1', 'fixtures': ['前'], 'steps': ['步2'], 'expected': ['结2']},
             'stepSources': [['s1']], 'expectedSources': [[0]], 'stepExemptions': {}, 'assertionExemptions': {}},
            {'case': {'caseId': 'C3', 'steps': [{'id': 's1'}], 'assertions': [{'stepId': 's1'}]},
             'row': {'group': '核心流转', 'title': '流转2', 'fixtures': ['前'], 'steps': ['步3'], 'expected': ['结3']},
             'stepSources': [['s1']], 'expectedSources': [[0]], 'stepExemptions': {}, 'assertionExemptions': {}},
        ]
        sheet_rows = module.render_main(wb, units, {'cases': [u['case'] for u in units]})
        ws = wb['用例主表']
        self.assertEqual([ws.cell(r, 7).value for r in (2, 3, 4)], ['C1', 'C3', 'C2'])
        self.assertEqual(sheet_rows, [2, 4, 3])
        self.assertEqual([str(m) for m in ws.merged_cells.ranges], ['A2:A3'])

    def test_expected_rejects_backtick_inline_lists_glued_blocks_and_mixed_record_terms(self):
        spec = importlib.util.spec_from_file_location("render", SCRIPT)
        module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        source = {'cases': [{'caseId': 'C1', 'assertions': [{'expected': '流转记录展示新旧动作'}]}]}

        # 1. Inline backtick concatenation
        bad1 = {'cases': [{'caseId': 'C1', 'group': '状态流转', 'title': '验证流转记录',
                           'fixtures': ['已启用'], 'steps': ['提交'],
                           'expected': ['流转记录：`B（当前）`、`- B新处理`、`- B旧记录`']}]}
        issues1 = module.presentation_issues(bad1, source)
        self.assertTrue(any('反引号' in i for i in issues1), issues1)

        # 2. Glued record list attached after conclusion sentence
        bad2 = {'cases': [{'caseId': 'C1', 'group': '状态流转', 'title': '验证流转记录',
                           'fixtures': ['已启用'], 'steps': ['提交'],
                           'expected': ['页面提示生效。流转记录：\n- 本轮从 A 追加\n- C 驳回']}]}
        issues2 = module.presentation_issues(bad2, source)
        self.assertTrue(any('拼接在上一句' in i for i in issues2), issues2)

        # 3. Term not in source ("操作记录" when source only says "流转记录")
        bad3 = {'cases': [{'caseId': 'C1', 'group': '状态流转', 'title': '验证流转记录',
                           'fixtures': ['已启用'], 'steps': ['提交'],
                           'expected': ['操作记录：\n- B（当前节点）\n- B新处理']}]}
        issues3 = module.presentation_issues(bad3, source)
        self.assertTrue(any('统一使用输入中的名称' in i for i in issues3), issues3)

        # 4. Clean standalone newline list matching source terminology passes
        good = {'cases': [{'caseId': 'C1', 'group': '状态流转', 'title': '验证流转记录',
                           'fixtures': ['已启用'], 'steps': ['提交'],
                           'expected': ['页面提示生效', '流转记录：\n- 本轮从 A 追加\n- C 驳回']}]}
        self.assertEqual(module.presentation_issues(good, source), [])

    def test_fully_mapped_source_cannot_also_be_exempt(self):
        spec = importlib.util.spec_from_file_location("render", SCRIPT)
        module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        errors, _ = module.check_destination("C1 步骤", ["s1"], [["s1"]], {"s1": "已放到前置"})
        self.assertTrue(any("同时有去向和豁免" in error for error in errors))

    def test_bad_mapping_returns_field_error(self):
        spec = importlib.util.spec_from_file_location("render", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        errors, _ = module.check_destination('TC-1 步骤', ['s1'], [{'id': 's1'}], {})
        self.assertTrue(errors)
        source = {'cases': [{'caseId': 'C1', 'steps': [{'id': 's1'}], 'assertions': [{}]}]}
        row = {'caseId': 'C1', 'steps': ['操作'], 'expected': ['结果'], 'stepSources': 1}
        errors = []
        self.assertEqual(module.normalize({'cases': [row]}, source, errors), [])
        self.assertTrue(errors)
        row['stepSources'] = [['s1']]
        row['assertionExemptions'] = {'s1': '错误键空间'}
        errors = []
        self.assertEqual(module.normalize({'cases': [row]}, source, errors), [])
        self.assertIn('assertionExemptions', errors[0])

    def test_partition_input_preserves_evidence_and_rejects_invalid_scope(self):
        spec = importlib.util.spec_from_file_location('render', SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'cases').mkdir()
            cases = [{'caseId': f'C{i}', 'scenarioIds': [f'S{i}'],
                      'fixtures': ['边界 0/1/多'], 'steps': [{'id': 's', 'action': '并发提交'}],
                      'assertions': [{'stepId': 's', 'expected': '仅一次副作用'}]}
                     for i in range(1, 4)]
            files = {'cases.json': cases,
                     'scenarios.json': [{'scenarioId': f'S{i}', 'acIds': [f'A{i}']} for i in range(1, 4)],
                     'acs.json': [{'acId': f'A{i}', 'text': '完整原文'} for i in range(1, 4)],
                     'impact-analysis.json': {'unknown': ['跨组规则待确认'], 'obligations': ['全部义务']},
                     'semantic-review.json': {'status': 'BLOCKED', 'reason': '完整保留，不代替门禁'}}
            for name, value in files.items():
                (root / 'cases' / name).write_text(json.dumps(value, ensure_ascii=False))
            command = [sys.executable, str(SCRIPT), str(root), '--print-input', '--case-ids']
            result = subprocess.run(command + ['C1', 'C3'], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            packet = json.loads(result.stdout)
            self.assertEqual(packet['cases'], [cases[0], cases[2]])
            self.assertEqual(packet['acs'], [files['acs.json'][0], files['acs.json'][2]])
            self.assertEqual(packet['scenarios'], [files['scenarios.json'][0], files['scenarios.json'][2]])
            self.assertEqual(packet['impact'], files['impact-analysis.json'])
            self.assertNotIn('semantic', packet)
            self.assertNotIn('cases/semantic-review.json', packet['sourceArtifacts'])
            self.assertEqual(len(packet['caseIndex']), 3)
            for ref, digest in packet['sourceArtifacts'].items():
                self.assertEqual(digest, hashlib.sha256((root / ref).read_bytes()).hexdigest())
            self.assertEqual(sorted(p.name for p in (root / 'cases').iterdir()), sorted(files))
            for ids in (['C3', 'C1'], ['C1', 'C1'], ['unknown'], ['C1'] * 9, []):
                result = subprocess.run(command + ids, capture_output=True, text=True)
                self.assertEqual(result.returncode, 2, result.stderr)
            source = module.load_run(root)
            del source['acs']['A1']
            with self.assertRaises(KeyError):
                module.presentation_input(source, ['C1'])
            (root / 'cases/semantic-review.json').unlink()
            result = subprocess.run(command + ['C1'], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn('semantic', json.loads(result.stdout))

    def test_review_workbook_and_internal_trace(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases = root / 'cases'
            presentation = cases / 'presentation/1'
            presentation.mkdir(parents=True)
            case = {'caseId': 'C1', 'scenarioIds': ['S'], 'suite': 'ui', 'priority': 'P1',
                    'automationRef': 'spec', 'fixtures': ['已登录'],
                    'steps': [{'id': 'S1', 'action': '打开页面'}],
                    'assertions': [{'stepId': 'S1', 'expected': '显示成功'}]}
            data = {'cases.json': [case], 'scenarios.json': [{'scenarioId': 'S', 'acIds': ['A']}],
                    'acs.json': [{'acId': 'A'}], 'impact-analysis.json': {'obligations': [{'text': '原始影响'}]}}
            for name, value in data.items():
                (cases / name).write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
            content = {'title': '评审', 'cases': [
                {'caseId': 'C1', 'group': '审批', 'title': '提交', 'fixtures': ['已登录'],
                 'steps': ['打开页面'], 'expected': ['显示成功']}],
                'notes': [{'category': '审批规则', 'question': '再次提交使用哪个版本？',
                           'action': '请产品确认', 'sourceRefs': ['impact-analysis.json:obligations[0]']}]}
            file = presentation / 'content.json'
            file.write_text(json.dumps(content, ensure_ascii=False), encoding='utf-8')
            check = [sys.executable, str(SCRIPT), str(root), '--check-only',
                     '--out-dir', str(root / 'unused'), '--case-ids', 'C1']
            result = subprocess.run(check, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse((root / 'unused').exists())
            self.assertFalse((cases / 'cases.xlsx').exists())
            self.assertFalse((presentation / 'mapping.json').exists())
            row = content['cases'][0]
            for lines, expected_code in ((26, 0), (27, 2)):
                row['steps'] = ['打开页面' + '\n继续操作' * (lines - 1)]
                row['densityExceptions'] = {'steps': {'display': list(row['steps']),
                    'reason': '布局边界测试', 'sourceRefs': ['cases.json:C1.steps']}}
                file.write_text(json.dumps(content, ensure_ascii=False), encoding='utf-8')
                result = subprocess.run(check, capture_output=True, text=True)
                self.assertEqual(result.returncode, expected_code, result.stderr)
                if expected_code:
                    self.assertIn('C1 操作步骤', result.stderr)
            row['steps'] = ['打开页面']
            content['padding'] = '中' * 9000
            file.write_text(json.dumps(content, ensure_ascii=False), encoding='utf-8')
            result = subprocess.run(check, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            del content['padding']
            file.write_text(json.dumps(content, ensure_ascii=False), encoding='utf-8')
            result = subprocess.run(check + ['C2'], capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            result = subprocess.run(check + ['C1'] * 8, capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn('caseId', result.stderr)
            result = subprocess.run([x for x in check if x != '--check-only'],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            final_cases = json.dumps([case, dict(case, caseId='C2')], ensure_ascii=False, sort_keys=True)
            (cases / 'cases.json').write_text(final_cases, encoding='utf-8')
            content['cases'].append(dict(row, caseId='C2', title='再次提交'))
            file.write_text(json.dumps(content, ensure_ascii=False), encoding='utf-8')
            legacy_report = {'schemaVersion': 3, 'status': 'APPLIED', 'mergedInto': {},
                             'finalHash': hashlib.sha256(final_cases.encode()).hexdigest(),
                             'decisions': [{'caseIds': ['C1', 'C2'], 'disposition': 'uncertain',
                                            'probabilities': {'equivalent': 0.6}}]}
            (cases / 'dedup-report.json').write_text(json.dumps(legacy_report))
            subprocess.run([sys.executable, str(SCRIPT), str(root)], check=True, capture_output=True)
            # 展示门禁与发布脚本要求本轮目录与 cases/ 的同一份字节，避免二次渲染漂移
            self.assertEqual((presentation / 'cases.xlsx').read_bytes(), (cases / 'cases.xlsx').read_bytes())
            self.assertEqual((presentation / 'cases.md').read_bytes(), (cases / 'cases.md').read_bytes())
            workbook = load_workbook(cases / 'cases.xlsx')
            self.assertEqual(workbook.sheetnames, ['用例主表', '待确认事项'])
            self.assertEqual([c.value for c in workbook['待确认事项'][1]], ['类别', '待确认内容', '建议处理'])
            self.assertEqual(workbook['待确认事项']['B2'].value, '再次提交使用哪个版本？')
            self.assertEqual(workbook['用例主表']['D2'].value, '1. 打开页面')
            self.assertEqual(workbook['用例主表']['F2'].value, '未测试')
            self.assertEqual(workbook['用例主表']['G2'].value, 'C1')
            self.assertTrue(workbook['用例主表'].column_dimensions['G'].hidden)
            self.assertEqual(len(workbook['用例主表'].data_validations.dataValidation), 1)
            mapping = json.loads((presentation / 'mapping.json').read_text(encoding='utf-8'))
            self.assertIsNone(workbook['用例主表']['B2'].comment)
            self.assertIsNone(workbook['用例主表']['B2'].fill.patternType)
            self.assertNotIn('dedup', mapping)
            self.assertNotIn('dedupReportHash', mapping)
            self.assertEqual(mapping['cases'][0]['tracking']['file'], 'cases.md')
            self.assertEqual(mapping['notes'][0]['sourceRefs'], content['notes'][0]['sourceRefs'])
            md = (cases / 'cases.md').read_text(encoding='utf-8')
            self.assertIn('原始影响', md)
            self.assertIn('"automationRef": "spec"', md)

            reviewed = root / 'reviewed.xlsx'
            workbook['用例主表']['D2'] = '1. 打开新页面'
            workbook.save(reviewed)
            report = root / 'changes.json'
            command = [sys.executable, str(SCRIPT.with_name('reconcile_review.py')),
                       str(cases / 'cases.xlsx'), str(reviewed), str(presentation / 'mapping.json'), str(report)]
            subprocess.run(command, check=True, capture_output=True)
            changes = json.loads(report.read_text(encoding='utf-8'))
            self.assertEqual(changes['changes'][0]['status'], 'modified')
            self.assertEqual(changes['changes'][0]['changedColumns'], ['操作步骤'])
            workbook['用例主表']['G2'] = None
            workbook.save(reviewed)
            result = subprocess.run(command, capture_output=True)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(json.loads(report.read_text(encoding='utf-8'))['identityStatus'], 'blocked')

            content['notes'] = [{'tag': 'Q1', 'text': '不完整'}]
            file.write_text(json.dumps(content, ensure_ascii=False), encoding='utf-8')
            result = subprocess.run([sys.executable, str(SCRIPT), str(root)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn('question', result.stderr)

    def test_reconcile_moves_edits_deletes_and_ambiguous_rows(self):
        spec = importlib.util.spec_from_file_location('reconcile', SCRIPT.with_name('reconcile_review.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        old = [{'row': 2, 'caseId': 'C1', 'values': ['组', '标题1', '条件', '步骤', '结果']},
               {'row': 3, 'caseId': 'C2', 'values': ['组', '标题2', '条件', '步骤', '结果']}]
        mapping = {'cases': [{'caseId': c['caseId'], 'mainSheet': {'row': c['row']}} for c in old]}
        reviewed = [{'row': 2, 'caseId': 'C2', 'values': old[1]['values']},
                    {'row': 3, 'caseId': 'C1', 'values': ['组', '新标题', '条件', '步骤', '结果']}]
        result = module.compare(old, reviewed, mapping)
        self.assertEqual([r['status'] for r in result], ['unchanged', 'modified'])
        self.assertEqual(result[1]['changedColumns'], ['用例标题'])
        self.assertEqual(module.compare(old, reviewed[:1], mapping)[1]['status'], 'deleted')
        reviewed.append({'row': 4, 'caseId': '', 'values': ['组', '新增', '', '', '']})
        self.assertEqual(module.compare(old, reviewed, mapping)[2]['status'], 'added')
        ambiguous = module.compare(old, reviewed[1:], mapping)
        self.assertEqual([r['status'] for r in ambiguous], ['modified', 'unidentified', 'missing_unresolved'])
        reviewed[2]['caseId'] = 'C1'
        self.assertTrue(any(r['status'] == 'identity_conflict' for r in module.compare(old, reviewed, mapping)))

    def test_presentation_hides_protocol_and_sample_ids_from_reviewers(self):
        spec = importlib.util.spec_from_file_location('render', SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        source = {'cases': [{'caseId': 'C1', 'suite': 'ui'}, {'caseId': 'C2', 'suite': 'api'}]}
        content = {'cases': [
            {'caseId': 'C1', 'group': '配置', 'title': '保存',
             'fixtures': ['FA-ADMIN 新建 AR-930a49fc-C-CFG-01-model'],
             'steps': ['GET /bpm/model/get 读取 metaInfo'], 'expected': ['状态不变']},
            {'caseId': 'C2', 'group': '接口', 'title': '鉴权', 'fixtures': [],
             'steps': ['GET /bpm/model/get'], 'expected': ['HTTP 403']}],
            'notes': [{'category': '规则', 'question': 'C-CFG-02 由哪个版本生效？', 'action': '请产品确认'}]}
        issues = module.presentation_issues(content, source)
        self.assertTrue(any('FA-ADMIN' in s for s in issues))
        self.assertTrue(any('AR-930a49fc' in s for s in issues))
        self.assertTrue(any('C1 ' in s and 'GET /bpm/model/get' in s for s in issues))
        self.assertTrue(any('C2 ' in s and 'GET /bpm/model/get' in s for s in issues))
        self.assertTrue(any('notes[1]' in s for s in issues))
        content['cases'][0].update(fixtures=['管理员已登录'], steps=['进入模型设置，查看开关'])
        content['cases'][1]['steps'] = ['未登录时查看该模型']
        content['notes'][0]['question'] = '再次提交时使用哪个版本？'
        self.assertEqual(module.presentation_issues(content, source), [])
        content['cases'][0]['steps'] = ['使用 FA-ADMIN 查看开关']
        content['cases'][0]['technicalExceptions'] = [{'field': 'steps', 'index': 1,
            'token': 'FA-ADMIN', 'reason': '页面上原样展示该账号', 'evidenceRef': 'cases.json:C1'}]
        self.assertEqual(module.presentation_issues(content, source), [])
        content['cases'][0]['technicalExceptions'][0]['evidenceRef'] = ''
        self.assertTrue(module.presentation_issues(content, source))
        content['cases'][1]['steps'] = ['GET /bpm/model/get']
        content['cases'][1]['technicalExceptions'] = [{'field': 'steps', 'index': 1,
            'token': 'GET /bpm/model/get', 'reason': '接口为测试对象', 'evidenceRef': 'cases.json:C2'}]
        self.assertTrue(any('C2 ' in s and 'GET /bpm/model/get' in s
                            for s in module.presentation_issues(content, source)))
        content['cases'][1]['steps'] = [
            '提交申请 SUB-07',
            '调用时传入 {"id":"<taskId>","rejectMethod":"CONTINUE_FROM_CURRENT_NODE"}']
        leaked = module.presentation_issues(content, source)
        self.assertTrue(any('SUB-07' in s for s in leaked))
        self.assertTrue(any('{"id":' in s for s in leaked))
        self.assertTrue(any('CONTINUE_FROM_CURRENT_NODE' in s for s in leaked))
        self.assertTrue(any('taskId' in s or 'rejectMethod' in s for s in leaked))

    def test_review_density_rejects_walkthrough_but_keeps_any_one_approval_rule(self):
        spec = importlib.util.spec_from_file_location('render', SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        source = {'cases': [{'caseId': 'C1', 'suite': 'ui'}]}
        row = {'caseId': 'C1', 'group': '多人审批人待办',
               'title': '多人节点继续审批：待办只到一名审批人，任一人通过即可',
               'fixtures': ['配置人已开启并发布目标流程的「允许驳回后继续审批」，节点 C 审批人为甲、乙且任一人通过即可',
                            '发起人已发起一张申请，审批人 A、B 已依次通过，待办停在节点 C 并由审批人甲持有'],
               'steps': ['审批人甲在「审批中心 > 我的待办」打开该申请的节点 C 待办，点击「驳回」，填写审批意见「请补充合同金额」，选择「驳回后从当前节点继续审批」并确定',
                         '发起人在「审批中心 > 我的发起」打开该申请详情，点击「再次提交」，仅把申请说明改为「已补充合同金额」后提交',
                         '分别查看审批人甲、审批人乙的待办中该申请在节点 C 的待办归属',
                         '本轮待办持有人打开该待办，填写审批意见「同意」并通过',
                         '再次查看审批人甲、审批人乙的待办与该申请的流转记录'],
               'expected': ['驳回后审批人甲的待办中不再出现该申请；流转记录新增驳回记录，动作为「驳回至发起人」与「驳回后从当前节点继续审批」，处理人为审批人甲',
                            '再次提交后仍停留在该申请详情，我的发起条数不变、未新建申请，该申请仍为审批中',
                            '节点 C 本轮只有一条待办，由审批人甲或审批人乙其中一人持有，不因甲是本次驳回人而固定给甲',
                            '持有人通过后其待办中不再出现该申请；流转记录在驳回记录之后追加节点 C 的「已通过」，处理人为该持有人',
                            '审批人甲、审批人乙均无该申请在节点 C 的待办，节点 C 本轮只有一条「已通过」记录；原 A 通过、B 通过、甲驳回记录仍在，处理人与意见保持原值']}
        issues = module.presentation_issues({'cases': [row]}, source)
        for field in ('steps', 'expected'):
            self.assertTrue(any(f'C1 {field}: 评审密度' in issue for issue in issues), issues)
        source['cases'][0].update(
            steps=[{'id': f'S{i}', 'action': action} for i, action in enumerate(row['steps'], 1)],
            assertions=[{'stepId': f'S{i}', 'expected': result}
                        for i, result in enumerate(row['expected'], 1)])
        source['cases'][0]['assertions'][2]['expected'] = '甲、乙均收到节点 C 待办，任一人通过即可'
        row.update(title='甲、乙各有待办，任一人通过即可',
                   fixtures=['开关已开启并发布；节点 C 配置甲、乙，任一人通过即可',
                             'A、B 已通过；节点 C 待办由甲持有'],
                   steps=['甲选择「从当前节点继续审批」驳回',
                          '发起人仅修改申请说明后再次提交',
                          '查询甲、乙待办，由本轮持有人审批通过',
                          '核对甲、乙待办与流转记录'],
                   expected=['驳回后甲无待办，追加甲的驳回记录',
                             '再次提交仍为原申请，状态审批中、我的发起条数不变',
                             '节点 C 的待办分别发给甲、乙，任一人通过即可',
                             '通过后甲、乙均无节点 C 待办，仅追加本轮持有人的一条通过记录',
                             '原 A、B 通过及甲驳回记录保留，处理人与意见不变'])
        row.update(title='甲、乙都收到待办，任一人通过即可',
                   fixtures=['开关已开启。节点 C 为甲、乙，任一人通过即可',
                             'A、B 已通过，当前在 C'],
                   steps=['甲选择「从当前节点继续审批」驳回',
                          '发起人再次提交',
                          '分别查看甲、乙的待办'],
                   expected=['甲、乙各收到一条节点 C 待办，任一人通过即可',
                             '通过后两人都没有这条待办',
                             '流转记录仍有 A、B 的通过和甲的驳回'])
        self.assertEqual(module.presentation_issues({'cases': [row]}, source), [])
        row['steps'] = ['新建后读回，开关是关闭，版本号为 1']
        self.assertTrue(any('读回' in issue for issue in module.presentation_issues({'cases': [row]}, source)))
        row['steps'] = ['甲选择「从当前节点继续审批」驳回',
                        '发起人再次提交',
                        '分别查看甲、乙的待办']
        row['expected'] = ['待办中有该单 1 条']
        self.assertTrue(any('1 条' in issue for issue in module.presentation_issues({'cases': [row]}, source)))
        row['expected'] = ['甲、乙各收到一条节点 C 待办，任一人通过即可',
                           '通过后两人都没有这条待办',
                           '流转记录仍有 A、B 的通过和甲的驳回']
        row['stepSources'] = [['S1'], ['S2'], ['S3', 'S4', 'S5']]
        row['expectedSources'] = [[0], [1], [2, 3, 4]]
        errors = []
        units = module.normalize({'cases': [row]}, source, errors)
        self.assertEqual(errors, [])
        self.assertEqual(units[0]['expectedSources'], [[0], [1], [2, 3, 4]])
        self.assertEqual(len(source['cases'][0]['steps']), 5)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'review.xlsx'
            wb = module.Workbook()
            rows = module.render_main(wb, units, source)
            mapping = module.build_mapping(units, source, rows, Path(tmp))
            wb.save(path)
            rendered = load_workbook(path)
            sheet = rendered['用例主表']
            self.assertEqual(sheet['D2'].value, module.numbered(row['steps']))
            self.assertEqual(sheet['E2'].value, module.numbered(row['expected']))
            self.assertIn('各收到一条', sheet['E2'].value)
            self.assertEqual(sheet['F2'].value, '未测试')
            self.assertEqual(mapping['cases'][0]['stepMapping'][2]['sourceStepIds'], ['S3', 'S4', 'S5'])
            rendered.close()

    def test_density_exception_needs_specific_source_evidence(self):
        spec = importlib.util.spec_from_file_location('render', SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        source = {'cases': [{'caseId': 'C1', 'suite': 'api'}]}
        row = {'caseId': 'C1', 'group': '并发', 'title': '并发重试', 'fixtures': [],
               'steps': ['三名审批人按固定时序重试；' + '并发时序边界' * 50], 'expected': []}
        self.assertTrue(module.presentation_issues({'cases': [row]}, source))
        row['densityExceptions'] = {'steps': {'reason': '必要步骤', 'sourceRefs': []}}
        self.assertTrue(module.presentation_issues({'cases': [row]}, source))
        row['densityExceptions']['steps'] = {
            'reason': '三个参与者的交错顺序和重试次数均为验收边界，不能合并',
            'sourceRefs': ['acs.json:A1.text'], 'display': list(row['steps'])}
        self.assertEqual(module.presentation_issues({'cases': [row]}, source), [])
        # Evidence belongs to the exact current text; an edit requires re-review.
        row['steps'][0] += '修改后的时序'
        self.assertTrue(module.presentation_issues({'cases': [row]}, source))

    def test_presentation_gate_binds_prompt_and_artifacts_without_readability_scores(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = root / 'cases/presentation/1'
            base.mkdir(parents=True)
            def write(ref, data):
                path = root / ref
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(data, encoding='utf-8')
            def sha(ref):
                return hashlib.sha256((root / ref).read_bytes()).hexdigest()
            write('manifest.json', json.dumps({'presentation': {'round': 1}}))
            files = {'cases.json': [{'caseId': 'C1', 'suite': 'ui',
                                     'steps': [{'id': 'S1', 'kind': 'action', 'action': '保存配置'}],
                                     'assertions': [{'stepId': 'S1',
                                                     'expected': '重新进入页面后开关仍为开启'}]}],
                     'scenarios.json': [], 'acs.json': [], 'impact-analysis.json': {}}
            for name, data in files.items():
                write('cases/' + name, json.dumps(data))
            write('cases/exploration/evidence-check.json',
                  json.dumps({'status': 'PASSED', 'failed': 0, 'failures': []}))
            content = {'cases': [{'caseId': 'C1', 'group': '配置', 'title': '保存',
                                  'fixtures': [], 'steps': ['打开页面'], 'expected': ['保存成功']}],
                       'notes': [{'category': '审批规则', 'question': '再次提交使用哪个版本？',
                                  'action': '请产品确认', 'sourceRefs': ['impact-analysis.json:obligations[0]']}]}
            write('cases/presentation/1/content.json', json.dumps(content, ensure_ascii=False))
            for name in ('cases.xlsx', 'cases.md'):
                write('cases/presentation/1/' + name, 'fixture')
            write('cases/presentation/1/mapping.json', '{}')
            refs = ['cases/' + name for name in files] + ['cases/presentation/1/' + name for name in
                    ('content.json', 'cases.xlsx', 'cases.md', 'mapping.json')]
            contract = (SKILLS / 'prd-to-cases/references/review-table.md').read_text(encoding='utf-8')
            prompt = contract.split('## 固定提示词（原样派发）\n', 1)[1].split('\n## 主 Agent 验收', 1)[0].strip()
            receipt = {'agentId': 'agent', 'model': 'model', 'effort': 'high', 'isolation': 'fresh',
                       'promptHash': hashlib.sha256(prompt.encode()).hexdigest(),
                       'artifactHashes': {ref: sha(ref) for ref in refs}}
            write('cases/presentation/1/receipt.json', json.dumps(receipt))
            write('cases/cases.xlsx', 'workbook')
            write('deliverables/审批驳回后重新发起用例(V0.3).xlsx', 'workbook')
            filled = subprocess.run([sys.executable, str(SCRIPT), str(root), '--fill-receipt'], capture_output=True, text=True)
            self.assertEqual(filled.returncode, 0, filled.stderr)
            command = [sys.executable, str(SKILLS / 'argus/scripts/phase_gate.py'), str(root), '--phase', 'presentation']
            self.assertEqual(subprocess.run(command, capture_output=True).returncode, 0)
            content['cases'][0]['title'] = '修改后的标题'
            write('cases/presentation/1/content.json', json.dumps(content, ensure_ascii=False))
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn('哈希不一致', result.stdout)

            ref = 'cases/decision-table.json#/rows/0'
            write('cases/decision-table.json', json.dumps({
                'dimensions': [{'name': '配置', 'values': ['历史配置']}],
                'rows': [{'values': {'配置': '历史配置'}, 'status': 'unknown', 'risk': 'low',
                          'affectsAcceptance': True, 'reason': '历史配置的保存行为尚未定义'}],
            }))
            content['notes'][0]['sourceRefs'] = [ref]
            write('cases/notes.json', json.dumps({'notes': content['notes']}))
            write('cases/presentation/1/content.json', json.dumps(content))
            mapping = {'sourceRefs': [ref], 'disposition': 'decision', 'file': 'cases.md'}
            write('cases/presentation/1/mapping.json', json.dumps({'notes': [mapping]}))
            subprocess.run([sys.executable, str(SCRIPT), str(root), '--fill-receipt'], check=True,
                           capture_output=True)
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn(f'组合未知项必须在待确认事项工作表中可见：{ref}', result.stdout)
            mapping.update({'sheet': '待确认事项', 'row': 2})
            write('cases/presentation/1/mapping.json', json.dumps({'notes': [mapping]}))
            subprocess.run([sys.executable, str(SCRIPT), str(root), '--fill-receipt'], check=True,
                           capture_output=True)
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout)

    def test_more_than_one_slice_cannot_be_one_dispatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'cases').mkdir(parents=True)
            cases = [{'caseId': f'C{index}'} for index in range(9)]
            (root / 'cases/cases.json').write_text(json.dumps(cases), encoding='utf-8')
            (root / 'manifest.json').write_text(json.dumps({'presentation': {'round': 1}}), encoding='utf-8')
            base = root / 'cases/presentation/1'
            base.mkdir(parents=True)
            receipt = {'agentId': 'agent', 'model': 'model', 'effort': 'high', 'isolation': 'fresh'}
            (base / 'receipt.json').write_text(json.dumps(receipt), encoding='utf-8')
            command = [sys.executable, str(SKILLS / 'argus/scripts/phase_gate.py'), str(root), '--phase', 'presentation']
            first = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(first.returncode, 2)
            self.assertIn('逐片派发', first.stdout)
            plan = subprocess.run([sys.executable, str(SCRIPT), str(root), '--plan-slices'],
                                  capture_output=True, text=True)
            self.assertEqual(plan.returncode, 0, plan.stderr)
            body = json.loads((base / 'plan.json').read_text(encoding='utf-8'))
            slices = body['slices']
            case_rows = [row for row in slices if row['kind'] == 'cases']
            self.assertEqual([len(row['caseIds']) for row in case_rows], [4, 4, 1])
            self.assertEqual(slices[-1]['kind'], 'notes')
            self.assertEqual(slices[-1]['caseIds'], [])
            self.assertTrue(slices[-1]['ownsNotes'])
            self.assertFalse(case_rows[0]['ownsNotes'])
            self.assertIn('--cases-only', case_rows[0]['checkCommand'])
            self.assertIn('--notes-only', slices[-1]['checkCommand'])
            self.assertIn('--parse-only', case_rows[0]['probeCommand'])
            self.assertEqual(body['lineBudgets']['fixtures'], 4)
            self.assertEqual(body['lineBudgets']['steps'], 5)
            self.assertEqual(body['lineBudgets']['expected'], 10)
            self.assertEqual(body['cap'], 4)
            probed = subprocess.run(shlex.split(case_rows[0]['probeCommand']), capture_output=True, text=True)
            self.assertEqual(probed.returncode, 0, probed.stderr)
            rejected = subprocess.run(shlex.split(case_rows[0]['probeCommand']) + ['/tmp/content.json'],
                                      capture_output=True, text=True)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn('unrecognized arguments', rejected.stderr)
            receipt['shards'] = [{'agentId': 'agent', 'caseIds': row['caseIds'], 'status': 'completed'}
                                 for row in slices]
            (base / 'receipt.json').write_text(json.dumps(receipt), encoding='utf-8')
            second = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(second.returncode, 2)
            self.assertNotIn('逐片派发', second.stdout)
            self.assertIn('缺失', second.stdout)
            split = [case_rows[0]['caseIds'][:2], case_rows[0]['caseIds'][2:],
                     case_rows[1]['caseIds'], case_rows[2]['caseIds']]
            receipt['shards'] = [{'agentId': f'agent-{i}', 'caseIds': ids, 'status': 'completed'}
                                 for i, ids in enumerate(split)]
            receipt['shards'].append({'agentId': 'notes', 'caseIds': [], 'status': 'completed'})
            (base / 'receipt.json').write_text(json.dumps(receipt), encoding='utf-8')
            retry = subprocess.run(command, capture_output=True, text=True)
            self.assertNotIn('逐片派发', retry.stdout)
            receipt['shards'][1]['caseIds'].pop()
            (base / 'receipt.json').write_text(json.dumps(receipt), encoding='utf-8')
            incomplete = subprocess.run(command, capture_output=True, text=True)
            self.assertIn('逐片派发', incomplete.stdout)

    def test_plan_slices_widen_on_narrow_host(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'cases').mkdir(parents=True)
            cases = [{'caseId': f'C{index}'} for index in range(9)]
            (root / 'cases/cases.json').write_text(json.dumps(cases), encoding='utf-8')
            (root / 'manifest.json').write_text(json.dumps({'presentation': {'round': 1}}), encoding='utf-8')
            plan = subprocess.run([sys.executable, str(SCRIPT), str(root), '--plan-slices', '--slots', '3'],
                                  capture_output=True, text=True)
            self.assertEqual(plan.returncode, 0, plan.stderr)
            body = json.loads((root / 'cases/presentation/1/plan.json').read_text(encoding='utf-8'))
            # notes 片占 1 槽，其余 2 槽一波装完 9 条用例。
            self.assertEqual([len(row['caseIds']) for row in body['slices']], [5, 4, 0])
            self.assertEqual(body['cap'], 5)
            self.assertEqual(body['weightBudget'], 30)

    def test_long_cases_make_shorter_slices(self):
        spec = importlib.util.spec_from_file_location('render_slice', SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        heavy = {'steps': [{'id': str(i), 'action': '步骤' * 70} for i in range(6)],
                 'assertions': [{'stepId': str(i), 'expected': '结果' * 70} for i in range(6)]}
        cases = [{'caseId': f'C{i}', **heavy} for i in range(9)]
        slices = module.slice_case_ids(cases)
        self.assertEqual([len(group) for group in slices], [2, 2, 2, 2, 1])
        self.assertEqual([item for group in slices for item in group], [f'C{i}' for i in range(9)])
        light = [{'caseId': f'C{i}'} for i in range(9)]
        self.assertEqual([len(group) for group in module.slice_case_ids(light)], [4, 4, 1])

    def test_notes_slice_is_separate_and_empty_outputs_redispatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'cases').mkdir()
            (root / 'cases/cases.json').write_text(json.dumps([{'caseId': 'C1'}]), encoding='utf-8')
            plan = subprocess.run([sys.executable, str(SCRIPT), str(root), '--plan-slices'],
                                  capture_output=True, text=True)
            self.assertEqual(plan.returncode, 0, plan.stderr)
            body = json.loads((root / 'cases/presentation/1/plan.json').read_text(encoding='utf-8'))
            self.assertEqual([row['kind'] for row in body['slices']], ['cases', 'notes'])
            missing = subprocess.run([sys.executable, str(SCRIPT), str(root), '--stat-slices'],
                                     capture_output=True, text=True)
            self.assertEqual(missing.returncode, 2)
            self.assertEqual(json.loads(missing.stdout)['status'], 'REDISPATCH')
            notes = root / body['slices'][1]['output']
            notes.parent.mkdir(parents=True)
            notes.write_bytes(b'')
            case_out = root / body['slices'][0]['output']
            case_out.parent.mkdir(parents=True)
            case_out.write_text('{"title":"评审","cases":[],"notes":[]}\n', encoding='utf-8')
            empty = subprocess.run([sys.executable, str(SCRIPT), str(root), '--stat-slices'],
                                   capture_output=True, text=True)
            self.assertEqual(json.loads(empty.stdout)['empty'], [body['slices'][1]['output']])
            notes.write_text(json.dumps({'title': '评审', 'cases': [], 'notes': [
                {'category': '规则', 'question': '留空是否合法？', 'action': '按任务包，留空合法',
                 'sourceRefs': ['impact-gaps.json:GAP-1']}]}), encoding='utf-8')
            ready = subprocess.run([sys.executable, str(SCRIPT), str(root), '--stat-slices'],
                                   capture_output=True, text=True)
            self.assertEqual(ready.returncode, 0, ready.stderr)
            checked = subprocess.run(shlex.split(body['slices'][1]['checkCommand']),
                                     capture_output=True, text=True)
            self.assertEqual(checked.returncode, 0, checked.stderr)
            (root / 'cases/cases.json').write_text(json.dumps([{
                'caseId': 'C1', 'scenarioIds': ['S'], 'steps': [{'id': 'S1', 'action': '打开'}],
                'assertions': [{'stepId': 'S1', 'expected': '成功'}]}]), encoding='utf-8')
            (root / 'cases/scenarios.json').write_text(
                json.dumps([{'scenarioId': 'S', 'acIds': ['A']}]), encoding='utf-8')
            (root / 'cases/acs.json').write_text(json.dumps([{'acId': 'A'}]), encoding='utf-8')
            (root / 'cases/impact-analysis.json').write_text(
                json.dumps({'obligations': []}), encoding='utf-8')
            case_out.write_text(json.dumps({
                'title': '评审',
                'cases': [{'caseId': 'C1', 'group': '审批', 'title': '提交', 'fixtures': ['已登录'],
                           'steps': ['打开'], 'expected': ['成功']}],
                'notes': json.loads(notes.read_text(encoding='utf-8'))['notes']}, ensure_ascii=False),
                encoding='utf-8')
            rejected = subprocess.run(shlex.split(body['slices'][0]['checkCommand']),
                                      capture_output=True, text=True)
            self.assertEqual(rejected.returncode, 2, rejected.stderr)
            self.assertIn('notes 必须是空数组', rejected.stderr)

    def test_only_decision_notes_reach_workbook(self):
        """已自查结论与假设不进 Excel，但仍在 mapping 和 cases.md 留痕。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases = root / 'cases'
            presentation = cases / 'presentation/1'
            presentation.mkdir(parents=True)
            case = {'caseId': 'C1', 'scenarioIds': ['S'], 'suite': 'ui', 'priority': 'P1',
                    'automationRef': 'spec', 'fixtures': ['已登录'],
                    'steps': [{'id': 'S1', 'action': '打开页面'}],
                    'assertions': [{'stepId': 'S1', 'expected': '显示成功'}]}
            data = {'cases.json': [case], 'scenarios.json': [{'scenarioId': 'S', 'acIds': ['A']}],
                    'acs.json': [{'acId': 'A'}], 'impact-analysis.json': {'obligations': []}}
            for name, value in data.items():
                (cases / name).write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
            refs = ['impact-analysis.json:obligations[0]']
            content = {'title': '评审', 'cases': [
                {'caseId': 'C1', 'group': '审批', 'title': '提交', 'fixtures': ['已登录'],
                 'steps': ['打开页面'], 'expected': ['显示成功']}],
                'notes': [
                    {'category': '驳回记录', 'question': '记录如何展示？', 'action': '请产品确认',
                     'sourceRefs': refs, 'disposition': 'decision'},
                    {'category': '动作名称', 'question': '驳回文案是什么？', 'action': '查代码确定',
                     'sourceRefs': refs, 'disposition': 'resolved_by_code',
                     'evidenceRef': 'bpm/src/BpmCommentTypeEnum.java:12',
                     'conclusion': '流转记录沿用既有驳回动作名称，不新增独立枚举值。'},
                    {'category': '停留时长', 'question': '提示停留多久？', 'action': '按既有实现',
                     'sourceRefs': refs, 'disposition': 'assumption',
                     'basis': '既有浮层提示均为三秒，按它写不影响业务结论。',
                     'falsifier': '产品要求更长时间'}],
                'notesPlaceholder': None}
            del content['notesPlaceholder']
            (presentation / 'content.json').write_text(
                json.dumps(content, ensure_ascii=False), encoding='utf-8')
            command = [sys.executable, str(SCRIPT), str(root)]
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            workbook = load_workbook(cases / 'cases.xlsx')
            notes_sheet = workbook['待确认事项']
            self.assertEqual(notes_sheet.max_row, 2)
            self.assertEqual(notes_sheet['A2'].value, '驳回记录')
            mapping = json.loads((presentation / 'mapping.json').read_text(encoding='utf-8'))
            self.assertEqual([row['disposition'] for row in mapping['notes']],
                             ['decision', 'resolved_by_code', 'assumption'])
            self.assertEqual([row.get('sheet') for row in mapping['notes']],
                             ['待确认事项', None, None])
            md = (cases / 'cases.md').read_text(encoding='utf-8')
            self.assertIn('已自查结论与假设', md)
            self.assertIn('BpmCommentTypeEnum.java:12', md)

            # 分片没带 disposition 时按生成阶段 cases/notes.json 回填，仍只有 decision 进 Excel
            (cases / 'notes.json').write_text(json.dumps({'schemaVersion': 1, 'notes': [
                {'category': '驳回记录', 'disposition': 'decision'},
                {'category': '动作名称', 'disposition': 'resolved_by_code'},
                {'category': '停留时长', 'disposition': 'assumption'}]}, ensure_ascii=False),
                encoding='utf-8')
            for note in content['notes']:
                note.pop('disposition')
            (presentation / 'content.json').write_text(
                json.dumps(content, ensure_ascii=False), encoding='utf-8')
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(load_workbook(cases / 'cases.xlsx')['待确认事项'].max_row, 2)

    def test_empty_or_placeholder_group_is_blocked(self):
        import render_review_table
        for bad_group in ('', '   ', '填写业务分组'):
            content = {'cases': [{
                'caseId': 'C1', 'group': bad_group, 'title': '开关默认关闭',
                'fixtures': ['新建模型'], 'steps': ['打开更多设置'], 'expected': ['开关处于关闭状态'],
            }]}
            issues = render_review_table.presentation_issues(content, {'cases': []})
            self.assertTrue(any('场景名称不能为空' in item for item in issues), bad_group)

    def test_plan_slices_blocks_incomplete_acs_or_missing_matrix_when_design_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases_dir = root / 'cases'
            cases_dir.mkdir()
            (cases_dir / 'acs.json').write_text(json.dumps([
                {'acId': 'AC-1', 'text': '规则1'},
                {'acId': 'AC-2', 'text': '规则2'},
            ]), encoding='utf-8')
            (cases_dir / 'scenarios.json').write_text(json.dumps([
                {'scenarioId': 'SCN-1', 'acIds': ['AC-1']},
            ]), encoding='utf-8')
            (cases_dir / 'decision-table.json').write_text(json.dumps({
                'schemaVersion': 1,
                'dimensions': [{'name': '开关', 'values': ['开']}],
                'rows': [{'values': {'开关': '开'}, 'status': 'covered', 'scenarios': ['SCN-1'], 'expected': 'ok'}],
            }, ensure_ascii=False), encoding='utf-8')
            (cases_dir / 'cases.json').write_text(json.dumps([
                {'caseId': 'C1', 'title': '重复标题', 'scenarioIds': ['SCN-1'],
                 'steps': [{'id': 'S1', 'action': 'a'}], 'assertions': [{'stepId': 'S1', 'expected': 'ok'}]},
                {'caseId': 'C2', 'title': '重复标题', 'scenarioIds': ['SCN-1'],
                 'steps': [{'id': 'S1', 'action': 'a'}], 'assertions': [{'stepId': 'S1', 'expected': 'ok'}]},
                {'caseId': 'C3', 'title': '重复标题', 'scenarioIds': ['SCN-1'],
                 'steps': [{'id': 'S1', 'action': 'a'}], 'assertions': [{'stepId': 'S1', 'expected': 'ok'}]},
            ], ensure_ascii=False), encoding='utf-8')
            blocked = subprocess.run([sys.executable, str(SCRIPT), str(root), '--plan-slices'],
                                     capture_output=True, text=True)
            self.assertEqual(blocked.returncode, 2, blocked.stderr)
            self.assertIn('展示分片前校验未通过', blocked.stderr)
            self.assertFalse((cases_dir / 'presentation/1/plan.json').exists())

    def test_blocks_defensive_expected_and_fragmented_workbook_groups(self):
        import render_review_table
        bad_content = {'cases': [{
            'caseId': 'C1', 'group': '结算规则', 'title': '阶梯计费验证',
            'fixtures': ['账号已开通'], 'steps': ['提交结算申请'],
            'expected': ['订单状态变为「待确认」', '确认前不采用唯一计费预期'],
        }]}
        issues = render_review_table.presentation_issues(bad_content, {'cases': []})
        self.assertEqual(len([x for x in issues if '逃避判定的元语言' in x]), 1, issues)

        # Fragmented 10+ groups on >= 12-case whole workbook is blocked
        frag_cases = [
            {'caseId': f'C{i}', 'group': f'分组{i}', 'title': f'独立标题{i}',
             'fixtures': ['前置已就绪'], 'steps': ['执行操作'], 'expected': [f'观察结果{i}']}
            for i in range(1, 13)
        ]
        frag_issues = render_review_table.presentation_issues(
            {'cases': frag_cases}, {'cases': []}, check_workbook_groups=True
        )
        self.assertTrue(any('3~8 个业务模块大类' in item for item in frag_issues), frag_issues)

        # Duplicate pending notes and empty category are blocked in notes check
        dup_notes_issues = render_review_table.presentation_issues({
            'cases': [],
            'notes': [
                {'category': '资源分配', 'question': '多角色处理同一资源时，按配置只发给一名还是全员可处理？',
                 'action': '请确认规则', 'sourceRefs': ['r1']},
                {'category': 'None', 'question': '多角色处理同一资源时，按配置只分给一名还是全员可处理？',
                 'action': '请确认规则', 'sourceRefs': ['r2']},
            ],
        }, {'cases': []})
        self.assertTrue(any('category' in item for item in dup_notes_issues), dup_notes_issues)
        self.assertTrue(any('重复或高度雷同' in item for item in dup_notes_issues), dup_notes_issues)


if __name__ == '__main__':
    unittest.main()
