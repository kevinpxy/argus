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
    def test_unrelated_variants_are_observations_without_axis_promotion(self):
        script = ROOT / 'scripts/decision_variants.py'
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp); cases = run / 'cases'; cases.mkdir()
            variants = [{'value': 'before', 'sourceRef': 'order.ts:1'}, {'value': 'after', 'sourceRef': 'unrelated.ts:2'}]
            (cases / 'code-variants.json').write_text(json.dumps(variants), encoding='utf-8')
            original = {'schemaVersion': 1, 'dimensions': [{'name': 'existing', 'values': ['x']}], 'rows': [{'scenarioIds': ['SCN-1']}]}
            (cases / 'decision-table.json').write_text(json.dumps(original), encoding='utf-8')
            import subprocess, sys
            result = subprocess.run([sys.executable, str(script), str(run), '--dimension', 'invented-axis'], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            table = json.loads((cases / 'decision-table.json').read_text(encoding='utf-8'))
            again = subprocess.run([sys.executable, str(script), str(run)], capture_output=True, text=True)
            self.assertFalse(json.loads(again.stdout)['updated'])
        self.assertEqual(table['dimensions'], original['dimensions'])
        self.assertEqual(table['rows'], original['rows'])
        self.assertEqual(table['codeVariantObservations'], variants)
        self.assertFalse(json.loads(result.stdout)['axesUpdated'])

    def test_single_variant_and_missing_table_never_create_an_axis(self):
        script = ROOT / 'scripts/decision_variants.py'
        import subprocess, sys
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp); cases = run / 'cases'; cases.mkdir()
            (cases / 'code-variants.json').write_text(json.dumps([{'value': 'before', 'sourceRef': 'x:1'}]))
            result = subprocess.run([sys.executable, str(script), str(run)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)['status'], 'PROPOSAL_ONLY')
            self.assertFalse((cases / 'decision-table.json').exists())
            (cases / 'decision-table.json').write_text(json.dumps({'schemaVersion': 2, 'axes': [], 'instances': []}))
            result = subprocess.run([sys.executable, str(script), str(run)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            table = json.loads((cases / 'decision-table.json').read_text())
            self.assertEqual(table['axes'], [])
            self.assertEqual(table['instances'], [])
            self.assertNotIn('dimensions', table)


if __name__ == '__main__': unittest.main()
