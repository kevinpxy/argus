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

    def receipts(self):
        plan = json.loads((self.root / 'plan.json').read_text())
        for task in plan['tasks']:
            packet = json.loads((self.root / task['packet']).read_text())
            result = packet['resultContract']
            for row in result['assessments']:
                row.update(disposition='covered', reason='原文业务约束', rules=['对应规则'])
            if result['assessments']:
                result['assessments'][0]['questions'] = ['配置冲突时以哪条为准？']
            mod.store(self.root / task['result'], result)
        return plan

    def test_single_document_slices_and_exact_backreferences(self):
        self.assertEqual(self.prepare()['tasks'], 2)
        self.assertEqual(self.prepare()['blocks'], 4)
        plan = self.receipts()
        merged = mod.merge(self.root, self.run)
        self.assertEqual(merged['blocks'], 4)
        self.assertEqual(merged['questionCount'], 1)
        questions = json.loads((self.root / 'questions.json').read_text())
        self.assertEqual(questions['questions'][0]['questionId'], 'PRD-Q001')
        self.assertEqual(questions['questions'][0]['question'], '配置冲突时以哪条为准？')
        units = json.loads((self.root / 'units.json').read_text())
        self.assertEqual(units[-1]['originalLocator'], {'line': 5})
        self.assertEqual(units[-1]['sourceExcerpt'], '失败时保留原值')
        self.assertEqual(units[-1]['evidenceRef'], 'run://cases/source-collection/prd/normalized.txt:4-4')
        self.assertEqual(plan['tasks'][0]['dependsOn'], [])

    def test_slots_merge_heading_slices_into_one_wave(self):
        self.source.write_text(''.join(f'# 章节{i}\n' + '规则内容\n' * 3 + '\n' for i in range(9)), encoding='utf-8')
        self.assertEqual(mod.prepare(self.source, 'PRD', self.run / 'wide', 12000)['tasks'], 9)
        self.assertEqual(mod.prepare(self.source, 'PRD', self.run / 'codex', 12000, slots=3)['tasks'], 3)
        # Size limits still win over slot packing.
        self.assertEqual(mod.prepare(self.source, 'PRD', self.run / 'tight', 12000, max_blocks=4, slots=3)['tasks'], 9)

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

    def test_authoritative_pdf_never_reads_or_queues_secondary(self):
        pdf = self.run / 'prd.pdf'
        pdf.write_bytes(b'frozen PDF')
        (self.run / 'authority.md').write_text('用户已确认 PDF 为权威来源')
        config = {'authoritativeSourceId': 'PDF', 'authorityEvidenceRef': 'authority.md',
                  'sources': [{'sourceId': 'PDF', 'path': 'prd.pdf'},
                              {'sourceId': 'MD', 'path': 'missing-secondary.md'}]}
        selection = mod.select_sources(config, self.run)
        self.assertEqual([row['status'] for row in selection['sources']], ['required', 'not_required'])
        self.assertEqual(mod.select_sources(config, self.run), selection)
        root = self.run / 'cases/source-collection/PDF'
        with patch.object(mod, 'normalized', return_value=iter([('正文', {'page': 1, 'line': 1})])):
            mod.prepare(pdf, 'PDF', root, 12000)
        mod.check_selection(self.run, 'PDF', mod.digest(pdf.read_bytes()))
        with self.assertRaisesRegex(ValueError, '未选中'):
            mod.check_selection(self.run, 'MD', 'irrelevant')
        self.assertFalse((self.run / 'cases/source-collection/MD').exists())
        pdf.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, '已变化'):
            mod.check_selection(self.run, 'PDF', mod.digest(pdf.read_bytes()))

    def test_authority_requires_confirmation_and_explicit_gap_supplement(self):
        (self.run / 'authority.md').write_text('确认')
        (self.run / 'prd.pdf').write_bytes(b'PDF')
        config = {'authoritativeSourceId': 'PDF', 'sources': [
            {'sourceId': 'PDF', 'path': 'prd.pdf'}, {'sourceId': 'MD', 'path': 'prd.md'}]}
        with self.assertRaisesRegex(ValueError, 'authorityEvidenceRef'):
            mod.select_sources(config, self.run)
        config.update(authorityEvidenceRef='authority.md', supplementSourceIds=['MD'])
        with self.assertRaisesRegex(ValueError, 'gapReason'):
            mod.select_sources(config, self.run)
        config['gapReason'] = 'PDF 的异常条件引用 MD 附件'
        selection = mod.select_sources(config, self.run)
        self.assertEqual([row['status'] for row in selection['sources']], ['required', 'required'])

    def test_prepare_splits_plain_text_by_max_blocks_and_chinese_headings(self):
        plain = self.run / 'prd.pdf'
        plain.write_bytes(b'%PDF-1.4 dummy')
        (self.run / 'authority.md').write_text('确认', encoding='utf-8')
        mod.select_sources({
            'authoritativeSourceId': 'PDF',
            'authorityEvidenceRef': 'authority.md',
            'sources': [{'sourceId': 'PDF', 'path': 'prd.pdf'}],
        }, self.run)
        root = self.run / 'cases/source-collection/PDF'
        fake_blocks = [
            (f'6.{i // 40 + 1} 章节规则', {'page': 1, 'line': i + 1}) if i % 40 == 0 else (f'正文条款 {i}', {'page': 1, 'line': i + 1})
            for i in range(150)
        ]
        with patch.object(mod, 'normalized', return_value=iter(fake_blocks)):
            res = mod.prepare(plain, 'PDF', root, 12000, max_blocks=50)
        self.assertEqual(res['blocks'], 150)
        self.assertGreaterEqual(res['tasks'], 4)

    def test_prepare_merges_tiny_subheadings_and_autostamps_input_timing(self):
        (self.run / 'manifest.json').write_text(json.dumps({'runId': 'r1', 'timing': {}}), encoding='utf-8')
        lines = []
        for idx in range(1, 7):
            lines.append((f'3.{idx} 小节标题{idx}', {'page': 1, 'line': len(lines) + 1}))
            lines.append((f'规则描述 {idx}', {'page': 1, 'line': len(lines) + 1}))
        prd_pdf = self.run / 'prd.pdf'
        prd_pdf.write_bytes(b'%PDF-1.4 dummy')
        root = self.run / 'cases/source-collection/PDF'
        with patch.object(mod, 'normalized', return_value=iter(lines)):
            res = mod.prepare(prd_pdf, 'PDF', root, 8000, max_blocks=40)
        # 6 tiny 2-line subheadings (12 blocks total) should merge into 1 balanced task rather than 6 micro-tasks
        self.assertEqual(res['tasks'], 1)
        manifest = json.loads((self.run / 'manifest.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['timing']['input']['source'], 'timing.py')
        self.assertIn('startedAt', manifest['timing']['input'])
        self.assertNotIn('endedAt', manifest['timing']['input'])

        plan = json.loads((root / 'plan.json').read_text(encoding='utf-8'))
        for task in plan['tasks']:
            packet = json.loads((root / task['packet']).read_text(encoding='utf-8'))
            result = packet['resultContract']
            for row in result['assessments']:
                row.update(disposition='covered', reason='原文规则', rules=['规则'])
            mod.store(root / task['result'], result)
        mod.merge(root, self.run)
        manifest_after = json.loads((self.run / 'manifest.json').read_text(encoding='utf-8'))
        self.assertIn('endedAt', manifest_after['timing']['input'])


if __name__ == '__main__':
    unittest.main()
