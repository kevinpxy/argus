import hashlib
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
SKILLS = SCRIPTS.parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SKILLS / 'argus/scripts'))
spec = importlib.util.spec_from_file_location('publish_review', SCRIPTS / 'publish_review.py')
publisher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(publisher)


class PublishReviewTest(unittest.TestCase):
    def test_latest_and_name(self):
        doc = '| 版本 | 日期 |\n|---|---|\n| V0.3 | 2026-11-09 |\n| V0.10 | 2026-11-10 |\n'
        self.assertEqual(publisher.latest_version(doc), 'V0.10')
        self.assertEqual(publisher.delivery_name('审批驳回后重新发起', 'V0.3'),
                         '审批驳回后重新发起用例(V0.3).xlsx')
        self.assertEqual(publisher.delivery_name('审批驳回后重新发起用例', 'V0.3'),
                         '审批驳回后重新发起用例(V0.3).xlsx')
        aligned = '版本    日期    说明\nV0.1    2026-10-26    初稿\nV0.3    2026-11-09    驳回意见\n'
        self.assertEqual(publisher.latest_version(aligned), 'V0.3')
        self.assertIsNone(publisher.latest_version(doc + '\n' + aligned))
        self.assertIsNone(publisher.latest_version('文档里有业务模型 V1.2，但没有版本历史表'))
        self.assertIsNone(publisher.latest_version('| 版本 |\n|---|\n| V0.3 |\n| V0.4-beta |\n'))
        self.assertEqual(publisher.delivery_name('审批驳回后重新发起', None),
                         '审批驳回后重新发起用例.xlsx')
        with self.assertRaises(ValueError):
            publisher.delivery_name('../其他', 'V0.3')

    def test_frozen_source_and_idempotent_publication(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            (run / 'cases/sources').mkdir(parents=True)
            (run / 'cases/presentation/1').mkdir(parents=True)
            text = '| 版本 | 日期 |\n|---|---|\n| V0.1 | 2026-10-26 |\n| V0.3 | 2026-11-09 |\n'
            source = run / 'cases/sources/prd.md'
            source.write_text(text, encoding='utf-8')
            sha = hashlib.sha256(source.read_bytes()).hexdigest()
            impact = {'sources': [{'sourceId': 'PRD', 'kind': 'prd', 'sourceRef': 'run://cases/sources/prd.md',
                                    'sourceHash': sha, 'version': 'V0.3'}]}
            (run / 'cases/impact-analysis.json').write_text(json.dumps(impact), encoding='utf-8')
            (run / 'manifest.json').write_text(json.dumps({'presentation': {'round': 1}}), encoding='utf-8')
            (run / 'cases/cases.xlsx').write_bytes(b'workbook')
            (run / 'cases/presentation/1/cases.xlsx').write_bytes(b'workbook')
            with patch('phase_gate.Gate.presentation', return_value=None):
                impact['sources'].append({**impact['sources'][0], 'sourceId': 'PRD2'})
                (run / 'cases/impact-analysis.json').write_text(json.dumps(impact), encoding='utf-8')
                self.assertIsNone(publisher.source_version(run, None))
                self.assertEqual(publisher.source_version(run, 'PRD'), 'V0.3')
                impact['sources'].pop()
                impact['sources'][0]['sourceHash'] = ''
                (run / 'cases/impact-analysis.json').write_text(json.dumps(impact), encoding='utf-8')
                self.assertIsNone(publisher.source_version(run, None))
                impact['sources'][0]['sourceHash'] = sha
                (run / 'cases/impact-analysis.json').write_text(json.dumps(impact), encoding='utf-8')
                result = publisher.publish(run, '审批驳回后重新发起')
                self.assertEqual(result.name, '审批驳回后重新发起用例(V0.3).xlsx')
                self.assertEqual(result.read_bytes(), b'workbook')
                self.assertEqual(publisher.publish(run, '审批驳回后重新发起'), result)
                impact['sources'][0]['version'] = 'V0.2'
                (run / 'cases/impact-analysis.json').write_text(json.dumps(impact), encoding='utf-8')
                fallback = publisher.publish(run, '审批驳回后重新发起')
                self.assertEqual(fallback.name, '审批驳回后重新发起用例.xlsx')
                impact['sources'][0]['version'] = 'V0.3'
                (run / 'cases/impact-analysis.json').write_text(json.dumps(impact), encoding='utf-8')
                result.write_bytes(b'other')
                with self.assertRaises(ValueError):
                    publisher.publish(run, '审批驳回后重新发起')
                source.write_text(text + ' changed', encoding='utf-8')
                with self.assertRaises(ValueError):
                    publisher.publish(run, '审批驳回后重新发起')

    def test_precheck_catches_copy_ref_and_aligned_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            (run / 'cases/sources').mkdir(parents=True)
            (run / 'cases/presentation/1').mkdir(parents=True)
            text = '版本    日期\nV0.3    2026-11-09\n'
            source = run / 'cases/sources/prd.md'
            source.write_text(text, encoding='utf-8')
            sha = hashlib.sha256(source.read_bytes()).hexdigest()
            impact = {'sources': [{'sourceId': 'PRD', 'kind': 'prd', 'sourceRef': 'file://prd.md',
                                    'sourceHash': sha, 'version': 'V0.3'}]}
            (run / 'cases/impact-analysis.json').write_text(json.dumps(impact), encoding='utf-8')
            (run / 'manifest.json').write_text(json.dumps({'presentation': {'round': 1}}), encoding='utf-8')
            (run / 'cases/cases.xlsx').write_bytes(b'workbook')
            (run / 'cases/presentation/1/cases.xlsx').write_bytes(b'stale')
            blocked = publisher.precheck(run, '审批驳回后重新发起')
            self.assertEqual(blocked['status'], 'BLOCKED')
            self.assertTrue(any('sourceRef' in item for item in blocked['issues']))
            self.assertTrue(any('不一致' in item for item in blocked['issues']))
            impact['sources'][0]['sourceRef'] = 'run://cases/sources/prd.md'
            (run / 'cases/impact-analysis.json').write_text(json.dumps(impact), encoding='utf-8')
            (run / 'cases/presentation/1/cases.xlsx').write_bytes(b'workbook')
            ready = publisher.precheck(run, '审批驳回后重新发起')
            self.assertEqual(ready['status'], 'OK', ready)
            self.assertEqual(ready['version'], 'V0.3')
            self.assertEqual(ready['deliveryName'], '审批驳回后重新发起用例(V0.3).xlsx')

    def _binary_run(self, run, name, data):
        (run / 'cases/sources').mkdir(parents=True)
        source = run / 'cases/sources' / name
        source.write_bytes(data)
        impact = {'sources': [{'sourceId': 'PRD', 'kind': 'prd', 'sourceRef': f'run://cases/sources/{name}',
                               'sourceHash': hashlib.sha256(data).hexdigest()}]}
        (run / 'cases/impact-analysis.json').write_text(json.dumps(impact), encoding='utf-8')

    def test_docx_snapshot_reads_version_history_and_keeps_raw_hash(self):
        import io
        import zipfile
        w = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
        row = lambda *cells: '<w:tr>' + ''.join(f'<w:tc><w:p><w:r><w:t>{c}</w:t></w:r></w:p></w:tc>' for c in cells) + '</w:tr>'
        xml = (f'<w:document xmlns:w="{w}"><w:body><w:p><w:r><w:t>变更历史</w:t></w:r></w:p><w:tbl>'
               + row('版本', '日期') + row('V0.1', '2026-10-26') + row('V0.3', '2026-11-09')
               + '</w:tbl></w:body></w:document>')
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as archive:
            archive.writestr('word/document.xml', xml)
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            self._binary_run(run, 'prd.docx', buffer.getvalue())
            status = publisher.version_status(run, None)
            self.assertEqual((status['reason'], status['version']), ('ok', 'V0.3'))

    def test_pdf_snapshot_reads_layout_version_history(self):
        layout = ('审批驳回后重新发起​\n1. 变更历史​\n'
                  '版本​        日期​           变更人​   变更内容​      任务​\n'
                  'V0.1​      2026-10-26​   张三​   创建流程模型开    YFXT-1​\n'
                  '                                关、驳回后重审。​\n'
                  'V0.3​      2026-11-09​   张三​   明确新增节点驳回   YFXT-1​\n'
                  '​          ​                    后是否需要重审。\n\f')
        done = subprocess.CompletedProcess([], 0, stdout=layout.encode('utf-8'))
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            self._binary_run(run, 'prd.pdf', b'%PDF-1.7\n\xff\xfe binary')
            with patch('source_inputs.subprocess.run', return_value=done):
                status = publisher.version_status(run, None)
            self.assertEqual((status['reason'], status['version']), ('ok', 'V0.3'))
            with patch('source_inputs.subprocess.run', side_effect=FileNotFoundError('pdftotext')):
                self.assertEqual(publisher.version_status(run, None)['reason'], 'binary')


if __name__ == '__main__':
    unittest.main()
