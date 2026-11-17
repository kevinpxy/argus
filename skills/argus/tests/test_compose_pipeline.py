import json
from pathlib import Path
import subprocess
import sys

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/compose_pipeline.py'


def test_compose_pipeline_scopes_presentation_dependencies(tmp_path):
    generation = {'schemaVersion': 1, 'inputHash': 'a' * 64,
                  'generationConcurrency': 2, 'tasks': [
                      {'taskId': 'g1', 'platform': 'shared', 'kind': 'generation', 'taskType': 'cases',
                       'caseIds': ['C1'], 'dependsOn': [], 'outputs': ['g1.json']},
                      {'taskId': 'g2', 'platform': 'shared', 'kind': 'generation', 'taskType': 'cases',
                       'caseIds': ['C2'], 'dependsOn': [], 'outputs': ['g2.json']}]}
    presentation = {'schemaVersion': 1, 'inputHash': 'b' * 64,
                    'executionConcurrency': 1, 'tasks': [
                        {'taskId': 'p1', 'platform': 'shared', 'kind': 'generation', 'taskType': 'presentation',
                         'caseIds': ['C1'], 'dependsOn': [], 'outputs': ['p1.json']},
                        {'taskId': 'notes', 'platform': 'shared', 'kind': 'generation', 'taskType': 'presentation',
                         'caseIds': [], 'dependsOn': [], 'outputs': ['notes.json']}]}
    g = tmp_path / 'g.json'; p = tmp_path / 'p.json'; out = tmp_path / 'out.json'
    g.write_text(json.dumps(generation)); p.write_text(json.dumps(presentation))
    result = subprocess.run([sys.executable, str(SCRIPT), '--generation', str(g),
                             '--presentation', str(p), '--run-id', 'r', '--out', str(out)],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    tasks = {row['taskId']: row for row in json.loads(out.read_text())['tasks']}
    assert tasks['presentation:p1']['dependsOn'] == ['generation:g1']
    assert set(tasks['presentation:notes']['dependsOn']) == {'generation:g1', 'generation:g2'}
