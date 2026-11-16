import importlib.util
import json
import sys
import tempfile
import unittest
import zipfile
from unittest.mock import patch
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location('source_inputs', SCRIPTS / 'source_inputs.py')
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class SourceInputTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.run = Path(self.temp.name)
        self.source = self.run / 'prd.md'
        self.source.write_text('# 配置\n必须校验必填项\n\n# 失败\n失败时保留原值\n', encoding='utf-8')
        self.root = self.run / 'cases/source-collection/prd'

    def prepare(self):
        return mod.prepare(self.source, 'PRD', self.root, 12000)

    def receipts(self, update=None):
        plan = json.loads((self.root / 'plan.json').read_text())
        for task in plan['tasks']:
            packet = json.loads((self.root / task['packet']).read_text())
            result = packet['resultContract']
            for row in result['assessments']:
                row.update(disposition='covered', reason='原文业务约束', rules=['对应规则'])
                if update:
                    update(row)
            mod.store(self.root / task['result'], result)
        return plan

    def test_single_document_slices_and_exact_backreferences(self):
        self.assertEqual(self.prepare()['tasks'], 2)
        self.assertEqual(self.prepare()['blocks'], 4)
        plan = self.receipts()
        self.assertEqual(mod.merge(self.root, self.run)['blocks'], 4)
        units = json.loads((self.root / 'units.json').read_text())
        self.assertEqual(units[-1]['originalLocator'], {'line': 5})
        self.assertEqual(units[-1]['sourceExcerpt'], '失败时保留原值')
        self.assertEqual(units[-1]['evidenceRef'], 'run://cases/source-collection/prd/normalized.txt:4-4')
        self.assertEqual(plan['tasks'][0]['dependsOn'], [])

    def test_candidates_are_anchored_to_original_blocks_and_duplicates_retained(self):
        self.prepare()
        def update(row):
            row['candidateDimensions'] = [{'key': 'mode', 'reason': 'source variable', 'values': [row['blockId']],
                                           'sourceRefs': ['untrusted:999'], 'sourceExcerpt': 'invented',
                                           'classification': 'global_axis', 'confidence': 1,
                                           'admission': {'input': True, 'changesBehavior': True, 'discrete': True},
                                           'decisionEvidence': {'untrusted': 'fake receipt'}}]
            row.update(states=['ready'], transitions=['ready -> done'])
        self.receipts(update)
        mod.merge(self.root, self.run)
        extraction = json.loads((self.root / 'extraction.json').read_text())
        dimensions = extraction['candidateDimensions']
        self.assertEqual(len(dimensions), 4)
        self.assertEqual({row['key'] for row in dimensions}, {'mode'})
        for assessment, candidate in zip(extraction['candidates'], dimensions):
            self.assertEqual(candidate['sourceRefs'], [assessment['evidenceRef']])
            self.assertNotEqual(candidate['sourceExcerpt'], 'invented')
            self.assertEqual(candidate['classification'], 'unresolved')
            self.assertEqual(candidate['confidence'], 0)
            self.assertEqual(candidate['proposedClassification'], 'global_axis')
            self.assertNotIn('admission', candidate)
            self.assertNotIn('decisionEvidence', candidate)
            self.assertEqual(assessment['states'], ['ready'])
            self.assertEqual(assessment['transitions'], ['ready -> done'])
        self.assertEqual(dimensions[-1]['sourceExcerpt'], '失败时保留原值')

    def test_old_receipts_without_candidate_or_state_fields_still_merge(self):
        self.prepare()
        def update(row):
            for field in ('candidateDimensions', 'states', 'transitions'):
                row.pop(field)
        self.receipts(update)
        mod.merge(self.root, self.run)
        extraction = json.loads((self.root / 'extraction.json').read_text())
        self.assertEqual(extraction['candidateDimensions'], [])

    def test_invalid_candidate_and_state_fact_receipts_are_rejected(self):
        self.prepare()
        plan = self.receipts()
        path = self.root / plan['tasks'][0]['result']
        original = json.loads(path.read_text())
        for field, value in (
                ('candidateDimensions', {}), ('candidateDimensions', [None]),
                ('candidateDimensions', [{'key': '', 'reason': 'missing key'}]),
                ('candidateDimensions', [{'key': 'x', 'reason': 'source', 'values': 'invalid'}]),
                ('states', [None]), ('transitions', 'event')):
            with self.subTest(field=field, value=value):
                result = json.loads(json.dumps(original))
                result['assessments'][0][field] = value
                path.write_text(json.dumps(result))
                with self.assertRaises(ValueError):
                    mod.merge(self.root, self.run)

    def test_missing_foreign_duplicate_and_changed_source_rejected(self):
        self.prepare()
        plan = self.receipts()
        result_path = self.root / plan['tasks'][0]['result']
        original = json.loads(result_path.read_text())
        for ids in ([], ['PRD-B00001', 'PRD-B00001'], ['PRD-B00001', 'OTHER']):
            result = dict(original)
            result['assessments'] = [{**original['assessments'][0], 'blockId': ident} for ident in ids]
            result_path.write_text(json.dumps(result))
            with self.assertRaisesRegex(ValueError, '来源块'):
                mod.merge(self.root, self.run)
        result_path.write_text(json.dumps(original))
        self.source.write_text('变化')
        with self.assertRaisesRegex(ValueError, '已变化'):
            mod.merge(self.root, self.run)

    def test_multiline_connector_locator_and_no_ac_required(self):
        self.source = self.run / 'blocks.json'
        self.source.write_text(json.dumps([{'text': '条件\n异常', 'locator': {'page': 3, 'table': 2, 'row': 4}}]))
        self.prepare()
        self.receipts()
        mod.merge(self.root, self.run)
        unit = json.loads((self.root / 'units.json').read_text())[0]
        self.assertTrue(unit['evidenceRef'].endswith(':1-2'))
        self.assertEqual(unit['originalLocator']['page'], 3)
        self.assertEqual(unit['obligationIds'], [])

    def test_docx_preserves_paragraph_table_order(self):
        path = self.run / 'prd.docx'
        with zipfile.ZipFile(path, 'w') as archive:
            archive.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>前</w:t></w:r></w:p><w:tbl><w:tr><w:tc><w:p><w:r><w:t>表格</w:t></w:r></w:p></w:tc></w:tr></w:tbl><w:p><w:r><w:t>后</w:t></w:r></w:p></w:body></w:document>')
        self.assertEqual([text for text, _ in mod.normalized(path)], ['前', '表格', '后'])

    def test_pdf_page_locators_and_blank_page_block(self):
        path = self.run / 'prd.pdf'
        with patch.object(mod.subprocess, 'run') as command:
            command.return_value.stdout = '首页\n\f次页\n\f'.encode()
            self.assertEqual(list(mod.normalized(path)), [
                ('首页', {'page': 1, 'line': 1}), ('次页', {'page': 2, 'line': 1})])
            command.return_value.stdout = b'page one\f\f'
            with self.assertRaisesRegex(ValueError, 'OCR'):
                list(mod.normalized(path))

    def test_csv_and_xlsx_keep_table_locators(self):
        path = self.run / 'prd.csv'
        path.write_text('name,rule\nA,"line one\nline two"\n')
        rows = list(mod.normalized(path))
        self.assertEqual(rows[-1], ('A\tline one\nline two', {'row': 2, 'lineEnd': 3}))
        from openpyxl import Workbook
        book = Workbook()
        book.active.title = '规则'
        book.active.append(['name', 'rule'])
        book.active.append(['A', 'required'])
        path = self.run / 'prd.xlsx'
        book.save(path)
        self.assertEqual(list(mod.normalized(path))[-1], ('A\trequired', {'sheet': '规则', 'row': 2}))

    def test_changed_frozen_plan_cannot_overwrite(self):
        self.prepare()
        self.source.write_text('另一个需求')
        with self.assertRaisesRegex(ValueError, '禁止覆盖'):
            self.prepare()

    def test_boundary_context_and_plan_binding(self):
        self.source.write_text('| 项目 | 规则 |\n| --- | --- |\n| A | 必填 |\n| B | 可选 |\n')
        mod.prepare(self.source, 'PRD', self.root, 15)
        plan = self.receipts()
        packet = json.loads((self.root / plan['tasks'][-1]['packet']).read_text())
        self.assertTrue(packet['context']['previous'])
        self.assertEqual(packet['context']['tableHeaders'][0]['text'], '| 项目 | 规则 |')
        plan['blocks'][0]['normalizedLine'] = 2
        (self.root / 'plan.json').write_text(json.dumps(plan))
        with self.assertRaisesRegex(ValueError, '计划指纹'):
            mod.merge(self.root, self.run)
        plan['planHash'] = mod.digest(mod.encoded({key: value for key, value in plan.items() if key != 'planHash'}))
        (self.root / 'plan.json').write_text(json.dumps(plan))
        with self.assertRaisesRegex(ValueError, '原文与规范化行号'):
            mod.merge(self.root, self.run)

    def test_single_task_can_finish_before_other_slices(self):
        self.prepare()
        plan = self.receipts()
        (self.root / plan['tasks'][1]['result']).unlink()
        first = plan['tasks'][0]['taskId']
        self.assertEqual(mod.merge(self.root, self.run, first)['status'], 'PASSED')
        self.assertFalse((self.root / 'units.json').exists())
        with self.assertRaises(FileNotFoundError):
            mod.merge(self.root, self.run)


if __name__ == '__main__':
    unittest.main()
