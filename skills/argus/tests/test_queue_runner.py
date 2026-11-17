import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/queue_runner.py'
SCHEDULER = ROOT / 'scripts/scheduler.py'


def test_queue_runner_finishes_one_slice_and_keeps_failed_slice_targeted(tmp_path):
    plan = {
        'schemaVersion': 1, 'runId': 'r', 'inputHash': 'a' * 64,
        'generationConcurrency': 2, 'executionConcurrency': 1,
        'tasks': [
            {'taskId': 'ok', 'platform': 'shared', 'kind': 'generation', 'taskType': 'presentation',
             'dependsOn': [], 'priority': 2, 'outputs': ['ok.json'], 'checkCommand': 'true',
             'retrySafe': True, 'maxAttempts': 2},
            {'taskId': 'bad', 'platform': 'shared', 'kind': 'generation', 'taskType': 'presentation',
             'dependsOn': [], 'priority': 0, 'outputs': ['bad.json'], 'checkCommand': 'false',
             'retrySafe': True, 'maxAttempts': 2},
        ]}
    plan_path = tmp_path / 'plan.json'
    plan_path.write_text(json.dumps(plan))
    state = tmp_path / 'state.json'
    leases = tmp_path / 'leases.json'
    command = [sys.executable, str(SCRIPT), str(plan_path), str(state),
               '--leases', str(leases), '--worker', 'w1']
    first = subprocess.run(command, capture_output=True, text=True)
    assert first.returncode == 0
    assert json.loads(first.stdout)['taskId'] == 'ok'
    second = subprocess.run(command, capture_output=True, text=True)
    assert second.returncode == 2
    assert json.loads(second.stdout)['taskId'] == 'bad'
    snapshot = subprocess.run([sys.executable, str(SCHEDULER), str(plan_path), str(state),
                               'status', '--leases', str(leases)], capture_output=True, text=True)
    rows = json.loads(snapshot.stdout)['tasks']
    assert rows['ok']['status'] == 'completed'
    assert rows['bad']['status'] == 'failed'
    assert rows['bad']['attempt'] == 1
