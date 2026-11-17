import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'scripts' / f'{name}.py')
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module); return module

class EvidenceReuseTest(unittest.TestCase):
    def test_merge_creates_fingerprinted_bundle_and_retains_partial(self):
        merger = load('merge_source_evidence')
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / 'frontend-evidence.json').write_text(json.dumps([{
                'apiRef': 'Page.vue:1', 'api': 'POST /orders', 'status': 'confirmed'}]), encoding='utf-8')
            (directory / 'backend-evidence.json').write_text(json.dumps([]), encoding='utf-8')
            (directory / 'path-matrix.json').write_text(json.dumps([{
                'capability': 'submit', 'frontendRefs': ['Page.vue:1'], 'backendRefs': [], 'status': 'partial'}]), encoding='utf-8')
            (directory / 'code-variants.json').write_text('[]', encoding='utf-8')
            bundle = merger.merge(directory, directory / 'evidence-bundle.json', baseline_sha='abc', input_hash='input')
            self.assertEqual(bundle['baselineSha'], 'abc')
            self.assertEqual(bundle['inputHash'], 'input')
            self.assertTrue(bundle['unresolved'])
            self.assertTrue(bundle['frontend'][0]['evidenceId'])

    def test_coverage_reports_empty_cells_and_unconsumed_evidence(self):
        coverage = load('impact_coverage')
        result = coverage.check({'frontend': [{'evidenceId': 'E1'}], 'backend': [], 'pathMatrix': [], 'variants': []},
                                [{'objectId': 'O1'}], [])
        self.assertEqual(result['status'], 'BLOCKED')
        self.assertEqual(len(result['gaps']), 6)
        self.assertEqual(result['unconsumedEvidence'], ['E1'])

    def test_parallel_merge_writes_bundle(self):
        script = ROOT / 'scripts' / 'explore_parallel.py'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'src'; out = Path(tmp) / 'out'; receipts = Path(tmp) / 'receipts'
            root.mkdir(); receipts.mkdir()
            (root / 'Page.vue').write_text("api.post('/x')\n", encoding='utf-8')
            (root / 'Controller.java').write_text('@PostMapping("/x")\npublic void x(Req req) {}\n', encoding='utf-8')
            subprocess.run([sys.executable, str(script), 'plan', str(root), '--out', str(out), '--workers', '3'], check=True)
            plan = json.loads((out / 'exploration-plan.json').read_text())
            for task in plan['tasks']:
                subprocess.run([sys.executable, str(script), 'worker', str(root), str(out / 'exploration-plan.json'), task['taskId'], '--out', str(receipts / task['output'])], check=True)
            subprocess.run([sys.executable, str(script), 'merge', str(root), str(receipts), '--out', str(out)], check=True)
            self.assertTrue((out / 'evidence-bundle.json').is_file())

if __name__ == '__main__':
    unittest.main()
