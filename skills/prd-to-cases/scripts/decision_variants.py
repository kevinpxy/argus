#!/usr/bin/env python3
"""Retain discovered code variants as evidence proposals, never inferred axes."""
import argparse
import json
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', type=Path)
    parser.add_argument('--dimension', help='Legacy discovery label; does not admit an axis')
    args = parser.parse_args()
    cases = args.run / 'cases'
    variants_path = cases / 'code-variants.json'
    try:
        variants = json.loads(variants_path.read_text(encoding='utf-8')) if variants_path.is_file() else []
        if not isinstance(variants, list) or any(not isinstance(row, dict) for row in variants):
            raise ValueError('code variants must be an observation object array')
        table_path = cases / 'decision-table.json'
        updated = False
        if table_path.is_file() and variants:
            table = json.loads(table_path.read_text(encoding='utf-8'))
            observations = table.setdefault('codeVariantObservations', [])
            if not isinstance(observations, list):
                raise ValueError('codeVariantObservations must be an array')
            for row in variants:
                if row not in observations:
                    observations.append(row)
                    updated = True
            if updated:
                table_path.write_text(json.dumps(table, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print(json.dumps({'variants': len(variants), 'updated': updated, 'status': 'PROPOSAL_ONLY',
                          'axesUpdated': False}, ensure_ascii=False))
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        parser.exit(2, f'BLOCKED: {exc}\n')


if __name__ == '__main__':
    main()
