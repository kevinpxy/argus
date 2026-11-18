import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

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

    def frozen_run(self, directory):
        cases = directory / "cases"; cases.mkdir()
        data = {
            "frontend-evidence.json": [{"businessObject": "order", "pageRef": "p:1", "action": "submit", "handlerRef": "h:1", "apiRef": "a:1", "observableRef": "o:1", "status": "confirmed"}],
            "backend-evidence.json": [{"api": "POST /x", "controllerRef": "c:1", "requestType": "Req", "serviceRef": "s:1", "stateChange": "x", "observableRef": "o:2", "status": "confirmed"}],
            "path-matrix.json": [{"capability": "submit", "variant": "normal", "frontendRefs": ["a:1"], "backendRefs": ["c:1"], "status": "confirmed"}],
            "evidence-scope.json": {"scenarios": [{"scenarioId": "S", "requiredEvidence": ["frontend", "backend", "path"], "notApplicable": []}]}}
        for name, value in data.items(): (cases / name).write_text(json.dumps(value))
        return cases

    def test_frozen_bundle_reuses_unchanged_bytes(self):
        merger = load('merge_source_evidence')
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp); cases = self.frozen_run(run)
            first = merger.freeze(run, baseline_sha="base", input_hash="input")
            before = {name: (cases / name).stat().st_mtime_ns for name in ("evidence-bundle.json", "evidence-freeze.json")}
            self.assertEqual(merger.require_frozen(run, baseline_sha="base", input_hash="input"), first)
            merger.freeze(run, baseline_sha="base", input_hash="input")
            self.assertEqual(before, {name: (cases / name).stat().st_mtime_ns for name in before})
            (cases / "cases.json").write_text("[]")
            self.assertEqual(merger.require_frozen(run), first)

    def test_changed_inputs_and_tampered_receipt_fail(self):
        merger = load('merge_source_evidence')
        for changed in ("frontend-evidence.json", "evidence-scope.json", "code-variants.json", "evidence-bundle.json", "evidence-freeze.json", "baseline", "input", "policy"):
            with self.subTest(changed=changed), tempfile.TemporaryDirectory() as tmp:
                run = Path(tmp); cases = self.frozen_run(run)
                merger.freeze(run, baseline_sha="base", input_hash="input")
                kwargs = {"baseline_sha": "base", "input_hash": "input"}
                if changed == "baseline": kwargs["baseline_sha"] = "new"
                elif changed == "input": kwargs["input_hash"] = "new"
                elif changed == "policy":
                    path = cases / "evidence-freeze.json"; value = json.loads(path.read_text()); value["policyHash"] = "old"; path.write_text(json.dumps(value))
                else:
                    path = cases / changed
                    if changed == "evidence-freeze.json":
                        value = json.loads(path.read_text()); value["sourceHashes"]["frontend-evidence.json"] = "forged"; path.write_text(json.dumps(value))
                    elif changed == "evidence-bundle.json":
                        value = json.loads(path.read_text()); value["frontend"][0]["action"] = "forged"; path.write_text(json.dumps(value))
                    else: path.write_text(path.read_text() + " " if path.exists() else "[]")
                with self.assertRaises((ValueError, KeyError)): merger.require_frozen(run, **kwargs)

    def test_required_surface_cannot_be_exempted_by_raw_na_row(self):
        merger = load('merge_source_evidence')
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp); cases = self.frozen_run(run)
            (cases / "frontend-evidence.json").write_text(json.dumps([{"status": "not_applicable", "reason": "skip"}]))
            with self.assertRaisesRegex(ValueError, "freeze blocked"): merger.freeze(run)

    def test_forged_receipt_cannot_skip_raw_validation(self):
        merger = load('merge_source_evidence')
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp); cases = self.frozen_run(run)
            (cases / "frontend-evidence.json").write_text("[]")
            bundle = merger.merge(cases, cases / "evidence-bundle.json", baseline_sha="base", input_hash="input")
            merger.write_json(cases / "evidence-freeze.json", {"schemaVersion": 1, "status": "PASSED", "sourceHashes": merger.source_hashes(cases), "policyHash": merger.policy_hash(), "baselineSha": "base", "inputHash": "input", "bundleHash": merger.digest(bundle)})
            with self.assertRaisesRegex(ValueError, "freeze blocked"): merger.require_frozen(run)

if __name__ == '__main__':
    unittest.main()
