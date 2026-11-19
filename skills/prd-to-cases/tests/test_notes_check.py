import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/notes_check.py'


def run(root: Path, *extra):
    return subprocess.run([sys.executable, str(SCRIPT), str(root), *extra], capture_output=True, text=True)


class NotesCheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / 'cases').mkdir()
        (self.root / 'cases/cases.json').write_text(
            json.dumps([{'caseId': 'TC-1'}, {'caseId': 'TC-2'}]), encoding='utf-8')

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, notes):
        (self.root / 'cases/notes.json').write_text(
            json.dumps({'schemaVersion': 1, 'notes': notes}, ensure_ascii=False), encoding='utf-8')

    base = {'category': '驳回记录', 'question': '记录如何展示？', 'action': '请产品确认',
            'sourceRefs': ['cases/generation/G4/2/notes.md']}

    def test_minimal_note_needs_no_classification_or_repeated_refs(self):
        self.write([{'question': '谁处理？', 'evidence': '共享转办契约', 'impact': '决定待办归属'}])
        result = run(self.root)
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_note_keeps_evidence_and_effect(self):
        self.write([{'question': '谁处理？'}])
        result = run(self.root)
        self.assertEqual(result.returncode, 2)
        self.assertIn('已查证据', result.stdout)
        self.assertIn('影响用例', result.stdout)

    def test_blank_evidence_is_not_content(self):
        self.write([{'conclusion': '沿用原行为', 'evidence': ['  '], 'impact': '断言保持不变'}])
        result = run(self.root)
        self.assertEqual(result.returncode, 2)
        self.assertIn('已查证据', result.stdout)

    def test_resolved_note_passes_and_counts(self):
        self.write([dict(self.base, disposition='resolved_by_code',
                         searchedRefs=['bpm/src/BpmCommentTypeEnum.java:12-20'],
                         evidenceRef='bpm/src/BpmCommentTypeEnum.java:12-20',
                         conclusion='流转记录沿用既有驳回动作名称，不新增独立枚举值。')])
        result = run(self.root)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('"resolved_by_code": 1', result.stdout)

    def test_unknown_impact_case_blocks(self):
        self.write([dict(self.base, disposition='decision', searchedRefs=['检索无命中：驳回方式'],
                         impactCaseIds=['TC-404'], blocking=True)])
        result = run(self.root)
        self.assertEqual(result.returncode, 2)
        self.assertIn('TC-404', result.stdout)

    def test_short_basis_needs_no_falsifier_or_minimum_length(self):
        self.write([dict(self.base, disposition='assumption', basis='短')])
        self.assertEqual(run(self.root).returncode, 0)

    def test_acceptance_unknown_requires_a_visible_disposition_and_source_ref(self):
        (self.root / 'cases/decision-table.json').write_text(json.dumps({
            'dimensions': [{'name': '审批方式', 'values': ['转办']}],
            'rows': [{'values': {'审批方式': '转办'}, 'status': 'unknown', 'risk': 'low',
                      'affectsAcceptance': True, 'reason': '待办归属未明确'}],
        }), encoding='utf-8')
        ref = 'cases/decision-table.json#/rows/0'
        for notes in ([], [dict(self.base, disposition='assumption', sourceRefs=[ref])]):
            self.write(notes)
            result = run(self.root)
            self.assertEqual(result.returncode, 2, result.stdout)
            self.assertIn(f'组合未知项必须写进待确认事项：{ref}', result.stdout)
        self.write([dict(self.base, disposition='needs_confirmation', sourceRefs=[ref])])
        self.assertEqual(run(self.root).returncode, 0)

    def test_blocked_formal_route_requires_structured_unresolved_note(self):
        (self.root / 'manifest.json').write_text(
            json.dumps({'gates': {'formalVerification': {'status': 'BLOCKED'}}}))
        flagged = dict(self.base, sourceRefs=['evidence/formal-routing.md'])
        for notes in (None, [], [dict(flagged, disposition='resolved_by_code')],
                      [dict(self.base, disposition='needs_confirmation')]):
            with self.subTest(notes=notes):
                if notes is not None:
                    self.write(notes)
                result = run(self.root)
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertIn('形式化路由 BLOCKED 未进入待确认事项', result.stdout)
        self.write([dict(flagged, disposition='needs_confirmation')])
        self.assertEqual(run(self.root).returncode, 0)

    def test_legacy_run_only_warns(self):
        (self.root / 'manifest.json').write_text(
            json.dumps({'presentation': {'round': '2'}}), encoding='utf-8')
        round_dir = self.root / 'cases/presentation/2'
        round_dir.mkdir(parents=True)
        (round_dir / 'content.json').write_text(json.dumps({'notes': [self.base]}, ensure_ascii=False),
                                                encoding='utf-8')
        result = run(self.root)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('旧契约', result.stdout)
        strict = run(self.root, '--strict')
        self.assertEqual(strict.returncode, 0)

    def test_missing_notes_json_with_cases_blocks(self):
        (self.root / 'cases/presentation').mkdir()
        result = run(self.root)
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn('缺少 cases/notes.json', result.stdout)

    def test_missing_inputs_with_empty_notes_blocks(self):
        (self.root / 'manifest.json').write_text(
            json.dumps({'inputs': {'missing': [{'ref': 'proto.html', 'reason': '未提供'}]}}),
            encoding='utf-8')
        self.write([])
        result = run(self.root)
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn('manifest.inputs.missing', result.stdout)

    def test_missing_inputs_with_only_assumptions_blocks(self):
        (self.root / 'manifest.json').write_text(
            json.dumps({'inputs': {'missing': [{'ref': 'proto.html', 'reason': '未提供'}]}}),
            encoding='utf-8')
        self.write([dict(self.base, disposition='assumption')])
        result = run(self.root)
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn('待确认事项工作表为空', result.stdout)

    def test_assumption_affecting_acceptance_blocks(self):
        self.write([dict(self.base, disposition='assumption', affectsAcceptance=True)])
        result = run(self.root)
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn('不能标为 assumption', result.stdout)

    def test_all_assumptions_emits_empty_sheet_warning(self):
        self.write([dict(self.base, disposition='assumption')])
        result = run(self.root)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('Excel「待确认事项」工作表将为空', result.stdout)

    def test_open_handoffs_must_enter_pending_notes(self):
        # Module-named receiver without a real exploration task is still unclosed and must enter notes
        (self.root / 'cases/impact-analysis.json').write_text(json.dumps({
            'handoffs': [
                {'handoffId': 'EXP-H1', 'receiver': '', 'question': '下游模块状态文案是否调整？'},
                {'handoffId': 'EXP-H2', 'receiver': 'OMS', 'question': '监听事件在非终态下如何同步？'},
                {'handoffId': 'EXP-H3', 'receiver': 'T2', 'status': 'resolved', 'question': '已闭环交接项不强制进待确认'},
            ]
        }, ensure_ascii=False), encoding='utf-8')
        self.write([dict(self.base)])
        blocked = run(self.root)
        self.assertEqual(blocked.returncode, 2, blocked.stdout)
        self.assertIn('EXP-H1', blocked.stdout)
        self.assertIn('EXP-H2', blocked.stdout)
        self.assertNotIn('EXP-H3', blocked.stdout)

        self.write([
            dict(self.base, disposition='needs_confirmation', sourceRefs=['impact-analysis.json:EXP-H1']),
            dict(self.base, category='跨模块同步', disposition='needs_confirmation',
                 sourceRefs=['impact-analysis.json:EXP-H2']),
        ])
        passed = run(self.root)
        self.assertEqual(passed.returncode, 0, passed.stdout)

    def test_source_questions_must_be_accounted_for_in_notes(self):
        qdir = self.root / 'cases/source-collection/PRD-PDF'
        qdir.mkdir(parents=True)
        (qdir / 'questions.json').write_text(json.dumps({
            'schemaVersion': 1,
            'sourceId': 'PRD-PDF',
            'questions': [{
                'questionId': 'PRD-PDF-Q001',
                'question': '规则 3.1 与 6.2 对多角色分配策略不一致，按哪条执行？',
                'evidenceRefs': ['run://cases/source-collection/PRD-PDF/normalized.txt:30-30'],
            }],
        }, ensure_ascii=False), encoding='utf-8')
        self.write([dict(self.base)])
        blocked = run(self.root)
        self.assertEqual(blocked.returncode, 2, blocked.stdout)
        self.assertIn('PRD-PDF-Q001', blocked.stdout)

        self.write([dict(self.base, disposition='needs_confirmation',
                         sourceRefs=['questions.json:PRD-PDF-Q001'])])
        passed = run(self.root)
        self.assertEqual(passed.returncode, 0, passed.stdout)

    def test_duplicate_and_near_duplicate_pending_notes_block(self):
        self.write([
            dict(self.base, category='资源分配',
                 question='多角色协作节点提交后，系统应将待处理任务发给指定一名还是按配置全部分发？',
                 sourceRefs=['cases/decision-table.json#/rows/1']),
            dict(self.base, category='资源分配',
                 question='多角色协作节点提交后，系统应将待处理任务发给其中一名还是按配置全部分发？',
                 sourceRefs=['cases/decision-table.json#/rows/2']),
        ])
        blocked = run(self.root)
        self.assertEqual(blocked.returncode, 2, blocked.stdout)
        self.assertIn('重复或高度雷同条目', blocked.stdout)

        # Consolidated single note absorbing both refs passes
        self.write([
            dict(self.base, category='资源分配',
                 question='多角色协作节点提交后，任务应分发给指定一人还是按配置全员接收？',
                 sourceRefs=['cases/decision-table.json#/rows/1', 'cases/decision-table.json#/rows/2']),
        ])
        passed = run(self.root)
        self.assertEqual(passed.returncode, 0, passed.stdout)

    def test_unsigned_out_of_scope_subtype_must_enter_pending_notes(self):
        exp_dir = self.root / 'cases/exploration'
        exp_dir.mkdir(parents=True)
        (exp_dir / 'subtypes.json').write_text(json.dumps({
            'schemaVersion': 1,
            'subtypes': [
                {
                    'parent': 'WorkAssignApplyStatusEnum',
                    'values': ['DRAFT', 'APPROVED'],
                    'differsIn': 'out_of_scope',
                    'outOfScopeRef': 'impact-analysis.json:CRM-H1',
                    'sameFlowReason': 'CRM 单据回写属跨模块范围',
                }
            ],
        }, ensure_ascii=False), encoding='utf-8')
        self.write([dict(self.base)])
        blocked = run(self.root)
        self.assertEqual(blocked.returncode, 2, blocked.stdout)
        self.assertIn('WorkAssignApplyStatusEnum', blocked.stdout)

        # Surfacing via subtypes.json:<parent> or its handoffId satisfies notes_check
        self.write([dict(self.base, disposition='needs_confirmation',
                         sourceRefs=['impact-analysis.json:CRM-H1'])])
        passed = run(self.root)
        self.assertEqual(passed.returncode, 0, passed.stdout)


if __name__ == '__main__':
    unittest.main()
