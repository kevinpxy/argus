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
            for task in manifest['tasks']:
                subprocess.run([sys.executable,str(SCRIPT),'worker',str(root),str(out/'exploration-plan.json'),task['taskId'],'--out',str(receipts/task['output'])],check=True)
            final=Path(tmp)/'final'; subprocess.run([sys.executable,str(SCRIPT),'merge',str(root),str(receipts),'--out',str(final)],check=True)
            self.assertTrue((final/'frontend-evidence.json').is_file())
            self.assertTrue((final/'backend-evidence.json').is_file())
            self.assertTrue((final/'path-matrix.json').is_file())
            self.assertTrue((final/'exploration-receipt.json').is_file())

if __name__=='__main__': unittest.main()
