#!/usr/bin/env python3
"""Compare up to three Argus run timing/quality summaries.

Only values recorded in manifests, timing metrics and reports are emitted;
missing measurements stay ``unknown``. This is a comparison helper, not a
claim that a faster run is better when quality gates changed.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8')) if path.is_file() else None


def read_jsonl(path):
    if not path.is_file():
        return 'unknown'
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]


def number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def run_summary(run):
    manifest = read_json(run / 'manifest.json') or {}
    timing = manifest.get('timing') or {}
    stages = {}
    for name, slot in timing.items():
        if isinstance(slot, dict):
            stages[name] = slot.get('wallMs', 'unknown') if number(slot.get('wallMs')) is not None else 'unknown'
    quality = {}
    for name in ('cases', 'report'):
        report = read_json(run / f'{name}.json') or read_json(run / f'cases/{name}.json')
        if isinstance(report, dict):
            quality[name] = {key: report.get(key) for key in
                             ('status', 'caseCount', 'scenarioCount', 'assertionCount', 'missingIds', 'gaps')
                             if key in report}
    metrics = read_json(run / 'timing.metrics.json')
    if metrics is None:
        metrics = read_jsonl(run / 'timing.metrics.jsonl')
    return {'run': str(run), 'runId': manifest.get('runId', 'unknown'),
            'stages': stages, 'quality': quality,
            'timingMetrics': metrics if metrics is not None else 'unknown'}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('runs', nargs='+', type=Path)
    parser.add_argument('--out', type=Path)
    args = parser.parse_args()
    if len(args.runs) < 2 or len(args.runs) > 3:
        parser.error('需要 2 到 3 个 run 目录')
    result = {'schemaVersion': 1, 'runs': [run_summary(path.resolve()) for path in args.runs],
              'comparison': {'qualityMustBeReviewedBeforeSpeed': True,
                             'speedup': 'unknown',
                             'note': '只比较同输入、同模型、同环境和同质量门禁；缺失值不推断。'}}
    first, last = result['runs'][0], result['runs'][-1]
    total_names = ('input', 'exploration', 'generation', 'presentation', 'designTotal')
    for name in total_names:
        before = first['stages'].get(name)
        after = last['stages'].get(name)
        if number(before) is not None and number(after) is not None and after > 0:
            result['comparison'].setdefault('stageRatios', {})[name] = round(before / after, 4)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
