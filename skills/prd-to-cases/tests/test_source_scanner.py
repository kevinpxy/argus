import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'scripts' / f'{name}.py')
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); return mod


class SourceScannerTest(unittest.TestCase):
    def test_scans_frontend_backend_and_variants_without_inventing_result(self):
        scanner = load('source_scanner')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'page.vue').write_text("const submit = () => api.post('/orders/submit')\nconst mode = 'before'\n", encoding='utf-8')
            (root / 'OrderController.java').write_text('@PostMapping("/orders/submit")\npublic void submit(SubmitReq req) {}\n', encoding='utf-8')
            frontend, backend, paths, variants = scanner.scan(root)
        self.assertEqual(len(frontend), 1)
        self.assertEqual(len(backend), 1)
        self.assertEqual(paths[0]['status'], 'confirmed')
        self.assertEqual(variants[0]['value'], 'before')
        self.assertEqual(backend[0]['stateChange'], 'unknown')


class DecisionVariantsTest(unittest.TestCase):
    def test_variant_values_are_added_to_decision_table(self):
        script = ROOT / 'scripts/decision_variants.py'
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp); cases = run / 'cases'; cases.mkdir()
            (cases / 'code-variants.json').write_text(json.dumps([{'value':'before','sourceRef':'x:1'}, {'value':'after','sourceRef':'x:2'}]), encoding='utf-8')
            (cases / 'decision-table.json').write_text(json.dumps({'schemaVersion':1,'dimensions':[],'rows':[]}), encoding='utf-8')
            import subprocess, sys
            result = subprocess.run([sys.executable, str(script), str(run)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            table = json.loads((cases / 'decision-table.json').read_text(encoding='utf-8'))
        self.assertEqual(table['dimensions'][0]['values'], ['before', 'after'])


if __name__ == '__main__': unittest.main()
