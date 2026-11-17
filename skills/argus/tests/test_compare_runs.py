import json
from pathlib import Path
import subprocess
import sys

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/compare_runs.py'


def test_compare_runs_keeps_missing_values_unknown(tmp_path):
    runs = []
    for name, generation in [('baseline', 1000), ('first', 800), ('stable', 700)]:
        run = tmp_path / name
        run.mkdir()
        (run / 'manifest.json').write_text(json.dumps({'runId': name, 'timing': {
            'generation': {'wallMs': generation}}}))
        runs.append(run)
    result = subprocess.run([sys.executable, str(SCRIPT), *map(str, runs)],
                            capture_output=True, text=True)
    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload['comparison']['stageRatios']['generation'] == round(1000 / 700, 4)
    assert payload['comparison']['speedup'] == 'unknown'
