import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
SKILLS = SCRIPTS.parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SKILLS / 'argus/scripts'))

import phase_gate  # noqa: E402
import render_review_table as module  # noqa: E402

MISSING = ('deliverables/ 应有且只有一个「功能名称用例(V版本).xlsx」：'
           '运行 prd-to-cases/scripts/publish_review.py 发布并清理旧版本')
ARTIFACTS = ('cases.json', 'scenarios.json', 'acs.json', 'impact-analysis.json')


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_run(root):
    """写一个能通过展示门禁的运行目录，返回本轮目录与命名交付物路径。"""
    round_dir = root / 'cases/presentation/1'
    round_dir.mkdir(parents=True)
    written = {f'cases/{name}': ({} if name == 'impact-analysis.json' else []) for name in ARTIFACTS}
    for ref, value in written.items():
        (root / ref).write_text(json.dumps(value), encoding='utf-8')
    (root / 'cases/exploration').mkdir(parents=True, exist_ok=True)
    (root / 'cases/exploration/evidence-check.json').write_text(
        json.dumps({'status': 'PASSED', 'failed': 0, 'failures': []}), encoding='utf-8')
    (root / 'cases/cases.xlsx').write_bytes(b'workbook')
    round_files = {'content.json': json.dumps({'cases': []}), 'cases.xlsx': b'workbook',
                   'cases.md': '正文', 'mapping.json': '{}'}
    for name, value in round_files.items():
        target = round_dir / name
        target.write_bytes(value if isinstance(value, bytes) else value.encode('utf-8'))
    receipt = {'agentId': 'agent', 'model': 'model', 'effort': 'medium', 'isolation': 'separate-session',
               'promptHash': hashlib.sha256(module.prompt_text().encode('utf-8')).hexdigest(),
               'artifactHashes': {**{ref: digest(root / ref) for ref in written},
                                  **{f'cases/presentation/1/{name}': digest(round_dir / name)
                                     for name in round_files}}}
    (round_dir / 'receipt.json').write_text(json.dumps(receipt), encoding='utf-8')
    (root / 'manifest.json').write_text(json.dumps({'presentation': {'round': 1}}), encoding='utf-8')
    return round_dir, root / 'deliverables'


class PresentationDeliveryTest(unittest.TestCase):
    def gaps(self, root):
        gate = phase_gate.Gate(root)
        gate.presentation_delivery()
        return gate.gaps

    def test_blocked_formal_route_must_be_rendered_in_review_workbook(self):
        import verify_all
        from openpyxl import load_workbook

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            round_dir, deliverables = build_run(root)
            deliverables.mkdir()
            delivery = deliverables / '审批用例.xlsx'
            delivery.write_bytes((root / 'cases/cases.xlsx').read_bytes())
            manifest = root / 'manifest.json'
            manifest.write_text(json.dumps({'gates': {'formalVerification': {'status': 'BLOCKED'}}}))
            self.assertTrue(any('未进入待确认事项' in gap for gap in self.gaps(root)))

            note = {'category': '驳回后重新提交', 'question': '两人同时处理时如何保留记录？',
                    'action': '确认后补查记录是否重复', 'sourceRefs': ['evidence/formal-routing.md']}
            notes_path = root / 'cases/notes.json'
            notes_path.write_text(json.dumps({'notes': [dict(note, disposition='unknown')]}))
            self.assertIn('形式化路由 BLOCKED 必须在待确认事项工作表中可见', self.gaps(root))
            self.assertTrue(verify_all.mapping_gaps(root, '1'))

            case = {'caseId': 'C1', 'scenarioIds': ['S'], 'suite': 'ui', 'priority': 'P1',
                    'fixtures': ['申请待审批'], 'steps': [{'id': 'S1', 'action': '审批通过'}],
                    'assertions': [{'stepId': 'S1', 'expected': '显示审批已完成'}]}
            (root / 'cases/cases.json').write_text(json.dumps([case]))
            (root / 'cases/scenarios.json').write_text(json.dumps([{'scenarioId': 'S', 'acIds': []}]))
            row = {'caseId': 'C1', 'group': '审批', 'title': '完成审批', 'fixtures': ['申请待审批'],
                   'steps': ['审批通过'], 'expected': ['显示审批已完成']}
            (round_dir / 'content.json').write_text(json.dumps({
                'title': '审批用例', 'cases': [row], 'notes': [note],
            }))
            rendered = subprocess.run([sys.executable, str(SCRIPTS / 'render_review_table.py'),
                                       str(root)], capture_output=True, text=True)
            self.assertEqual(rendered.returncode, 0, rendered.stderr)
            module.fill_receipt(root, '1')
            delivery.write_bytes((root / 'cases/cases.xlsx').read_bytes())
            book = load_workbook(delivery)
            self.assertEqual(book['待确认事项']['B2'].value, note['question'])
            book.close()
            self.assertEqual(self.gaps(root), [])
            self.assertEqual(verify_all.mapping_gaps(root, '1'), [])

    def test_dedup_report_is_bound_to_presentation_receipt(self):
        import verify_all
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            round_dir, _ = build_run(root)
            report_path = root / 'cases/dedup-report.json'
            self.assertNotIn('cases/dedup-report.json', module.artifact_refs('1', root))
            report = {'schemaVersion': 3, 'status': 'APPLIED', 'sourceCases': [],
                      'mergedInto': {}, 'decisions': [],
                      'finalHash': hashlib.sha256(b'[]').hexdigest()}
            report_path.write_text(json.dumps(report))
            (round_dir / 'mapping.json').write_text(json.dumps({'dedupReportHash': digest(report_path)}))
            self.assertIn('cases/dedup-report.json', module.artifact_refs('1', root))
            module.fill_receipt(root, '1')
            receipt = json.loads((round_dir / 'receipt.json').read_text())
            self.assertEqual(receipt['artifactHashes']['cases/dedup-report.json'], digest(report_path))
            self.assertEqual(module.load_run(root)['sourceArtifacts']['cases/dedup-report.json'], digest(report_path))
            self.assertEqual(verify_all.hash_section(root, '1')['status'], 'PASSED')
            self.assertFalse(any('dedup-report' in gap for gap in self.gaps(root)))
            report_path.write_text(json.dumps(report, indent=2))
            self.assertIn('哈希不一致 cases/dedup-report.json', verify_all.hash_section(root, '1')['gaps'])
            self.assertTrue(any('dedup-report' in gap for gap in self.gaps(root)))
            module.fill_receipt(root, '1')
            self.assertEqual(verify_all.hash_section(root, '1')['status'], 'PASSED')
            self.assertIn('去重报告与渲染时不一致，重新生成评审表', self.gaps(root))
            self.assertIn('去重报告与渲染时不一致，重新生成评审表', verify_all.mapping_gaps(root, '1'))
            (root / 'cases/dedup').mkdir()
            (root / 'cases/dedup/plan.json').write_text('{}')
            report_path.unlink()
            self.assertIn('cases/dedup-report.json', module.artifact_refs('1', root))
            self.assertIn('缺少 cases/dedup-report.json', verify_all.hash_section(root, '1')['gaps'])

    def test_named_delivery_is_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertTrue(self.gaps(root))
            _, deliverables = build_run(root)
            self.assertEqual(self.gaps(root), [MISSING])

            # 内部文件名或错误版本的交付物都视为未发布
            deliverables.mkdir()
            (deliverables / 'cases.xlsx').write_bytes(b'workbook')
            self.assertEqual(self.gaps(root), [MISSING])
            (deliverables / 'cases.xlsx').rename(deliverables / '审批用例(V0.3).xlsx')
            (deliverables / '审批用例(V0.3).xlsx').write_bytes(b'other')
            self.assertIn('命名交付物与 cases/cases.xlsx 不一致', self.gaps(root)[0])

            (deliverables / '审批用例(V0.3).xlsx').write_bytes(b'workbook')
            self.assertEqual(self.gaps(root), [])
            (deliverables / '审批用例.xlsx').write_bytes(b'workbook')
            self.assertEqual(self.gaps(root), [MISSING])


if __name__ == '__main__':
    unittest.main()
