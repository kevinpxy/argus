import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/explore_parallel.py'

class ExploreParallelTest(unittest.TestCase):
    def test_plan_workers_and_merge_have_one_coordinator_writer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'src'; out=Path(tmp)/'out'; receipts=Path(tmp)/'receipts'; root.mkdir(); receipts.mkdir()
            (root/'Page.vue').write_text("api.post('/x')\n", encoding='utf-8')
            (root/'Controller.java').write_text('@PostMapping("/x")\npublic void x(Req req) {}\n', encoding='utf-8')
            subprocess.run([sys.executable,str(SCRIPT),'plan',str(root),'--out',str(out),'--workers','3'],check=True)
            manifest=json.loads((out/'exploration-plan.json').read_text())
            self.assertEqual(manifest['parallelism']['actual'],3)
            self.assertTrue(all(task['taskType'] == 'impact-exploration' for task in manifest['tasks']))
            for task in manifest['tasks']:
                subprocess.run([sys.executable,str(SCRIPT),'worker',str(root),str(out/'exploration-plan.json'),task['taskId'],'--out',str(receipts/task['output'])],check=True)
            final=Path(tmp)/'final'; subprocess.run([sys.executable,str(SCRIPT),'merge',str(root),str(receipts),'--out',str(final)],check=True)
            self.assertTrue((final/'frontend-evidence.json').is_file())
            self.assertTrue((final/'backend-evidence.json').is_file())
            self.assertTrue((final/'path-matrix.json').is_file())
            self.assertTrue((final/'exploration-receipt.json').is_file())

    def command(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True)

    def test_plan_fingerprints_source_content_and_rejects_stale_worker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "src"; out = Path(tmp) / "out"; root.mkdir()
            page = root / "Page.vue"; page.write_text("api.post('/x')")
            self.assertEqual(self.command("plan", root, "--out", out).returncode, 0)
            first = json.loads((out / "exploration-plan.json").read_text())
            page.write_text("api.post('/y')")
            stale = self.command("worker", root, out / "exploration-plan.json", first["tasks"][0]["taskId"], "--out", Path(tmp) / "worker.json")
            self.assertNotEqual(stale.returncode, 0)
            self.assertIn("sources changed", stale.stderr)
            self.assertEqual(self.command("plan", root, "--out", out).returncode, 0)
            second = json.loads((out / "exploration-plan.json").read_text())
            self.assertNotEqual(first["inputHash"], second["inputHash"])

    def test_merge_reuses_bundle_and_rejects_changed_sources_or_missing_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "src"; out = Path(tmp) / "out"; receipts = Path(tmp) / "receipts"
            root.mkdir(); receipts.mkdir()
            (root / "Page.vue").write_text("api.post('/x')")
            (root / "Controller.java").write_text('@PostMapping("/x") public void x(Req req) {}')
            self.assertEqual(self.command("plan", root, "--out", out).returncode, 0)
            manifest = json.loads((out / "exploration-plan.json").read_text())
            for task in manifest["tasks"]:
                self.assertEqual(self.command("worker", root, out / "exploration-plan.json", task["taskId"], "--out", receipts / task["output"]).returncode, 0)
            final = Path(tmp) / "final"
            self.assertEqual(self.command("merge", root, receipts, "--out", final).returncode, 0)
            bundle = final / "evidence-bundle.json"; modified = bundle.stat().st_mtime_ns
            self.assertEqual(self.command("merge", root, receipts, "--out", final).returncode, 0)
            self.assertEqual(bundle.stat().st_mtime_ns, modified)
            backend = next(task for task in manifest["tasks"] if task["lane"] == "backend")
            receipt = receipts / backend["output"]; content = receipt.read_text(); receipt.unlink()
            missing = self.command("merge", root, receipts, "--out", final)
            self.assertNotEqual(missing.returncode, 0)
            self.assertIn("incomplete exploration", missing.stderr)
            receipt.write_text(content)
            (root / "Page.vue").write_text("api.post('/changed')")
            stale = self.command("merge", root, receipts, "--out", final)
            self.assertNotEqual(stale.returncode, 0)
            self.assertIn("stale exploration", stale.stderr)

if __name__=='__main__': unittest.main()
