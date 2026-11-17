#!/usr/bin/env python3
"""Compose generation and presentation queues into one dependency pipeline.

Presentation tasks depend on all generation tasks by default, so a completed
case shard can be validated before review workers are claimed without allowing
review output to race the final cases merge. This only composes frozen plans;
it does not start workers or alter either source plan.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from scheduler import digest, validate, require


def load(path):
    return json.loads(path.read_text(encoding='utf-8'))


def compose(generation, presentation, run_id):
    require(generation.get('schemaVersion') == 1 and presentation.get('schemaVersion') == 1,
            'source plans must use schemaVersion 1')
    gen_ids = {row['taskId'] for row in generation.get('tasks', [])}
    require(gen_ids and presentation.get('tasks'), 'both plans need tasks')
    tasks = []
    for row in generation['tasks']:
        tasks.append({**row, 'taskId': 'generation:' + row['taskId'],
                      'dependsOn': ['generation:' + dep for dep in row.get('dependsOn', [])]})
    generation_rows = generation['tasks']
    for row in presentation['tasks']:
        assigned = set(row.get('caseIds', []))
        relevant = [source['taskId'] for source in generation_rows
                    if assigned and assigned.intersection(source.get('caseIds', []))]
        # A notes slice or a legacy plan without case ownership must wait for
        # the complete merge; case-owned slices can start as soon as their
        # generation shards are accepted.
        dependencies = relevant or list(gen_ids)
        tasks.append({**row, 'taskId': 'presentation:' + row['taskId'],
                      'dependsOn': ['generation:' + dep for dep in dependencies] +
                                   ['presentation:' + dep for dep in row.get('dependsOn', [])]})
    plan = {'schemaVersion': 1, 'runId': run_id,
            'inputHash': digest({'generation': generation.get('inputHash'),
                                 'presentation': presentation.get('inputHash')}),
            'generationConcurrency': generation.get('generationConcurrency', 1),
            'executionConcurrency': presentation.get('executionConcurrency', 1),
            'tasks': tasks}
    validate(plan)
    return plan


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--generation', type=Path, required=True)
    parser.add_argument('--presentation', type=Path, required=True)
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    plan = compose(load(args.generation), load(args.presentation), args.run_id)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'status': 'READY', 'tasks': len(plan['tasks']),
                      'generation': len(load(args.generation)['tasks']),
                      'presentation': len(load(args.presentation)['tasks'])}, ensure_ascii=False))


if __name__ == '__main__':
    main()
