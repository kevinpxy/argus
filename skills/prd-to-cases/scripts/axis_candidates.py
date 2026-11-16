#!/usr/bin/env python3
"""Prepare one native Jev batch and apply calibrated candidate classifications."""
import argparse
import hashlib
import json
import math
from pathlib import Path

DEFINITIONS = json.loads((Path(__file__).resolve().parents[1] / 'references/axis-questions.json').read_text())


def validate_candidate(candidate, require_evidence=True):
    if not isinstance(candidate, dict) or any(not isinstance(candidate.get(key), str) or not candidate[key].strip() for key in ('key', 'reason')):
        raise ValueError('candidate requires nonempty key and reason')
    if not isinstance(candidate.get('values', []), list):
        raise ValueError('candidate values must be an array')
    if 'classification' in candidate and (not isinstance(candidate['classification'], str) or
            candidate['classification'] not in DEFINITIONS['questions']['classification']['criteria']):
        raise ValueError('unknown candidate classification')
    if require_evidence and (not isinstance(candidate.get('sourceRefs'), list) or not candidate['sourceRefs'] or
            any(not isinstance(ref, str) or not ref.strip() for ref in candidate['sourceRefs']) or
            not isinstance(candidate.get('sourceExcerpt'), str) or not candidate['sourceExcerpt'].strip()):
        raise ValueError('candidate requires sourceRefs and actual sourceExcerpt')


def candidates(data):
    rows = data.get('candidateDimensions') if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ValueError('input requires candidateDimensions array')
    for row in rows:
        validate_candidate(row)
    return rows


def candidate_id(candidate):
    payload = json.dumps(candidate, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    return candidate['key'] + '@' + hashlib.sha256(payload.encode()).hexdigest()[:16]


def questions(data):
    state, batch = {}, {}
    for candidate in candidates(data):
        ident = candidate_id(candidate)
        state[ident] = candidate
        for name, definition in DEFINITIONS['questions'].items():
            batch[ident + '.' + name] = {**definition, 'instructions': definition['instructions'] +
                '\nCandidate and original evidence: state.candidates[' + json.dumps(ident) + ']'}
    return {'state': {'candidates': state}, 'questions': batch}


def probability(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 1:
        raise ValueError('invalid calibrated probability')
    return value


def calibrated(answer, kind):
    if answer is None:
        return None
    if not isinstance(answer, dict):
        raise ValueError('answer must be an object')
    if answer.get('probabilityKind') != 'calibrated':
        return None
    if 'confidence' in answer:
        probability(answer['confidence'])
    if kind != 'classification':
        return probability(answer.get('noul'))
    probs = answer.get('probabilities')
    options = DEFINITIONS['questions']['classification']['criteria']
    if not isinstance(probs, dict) or set(probs) != set(options):
        raise ValueError('classification option set mismatch')
    if abs(sum(probability(value) for value in probs.values()) - 1) > DEFINITIONS['thresholds']['sumTolerance']:
        raise ValueError('classification probabilities do not sum to 1')
    choice = answer.get('choice')
    if choice not in probs or probs[choice] != max(probs.values()):
        raise ValueError('choice disagrees with calibrated distribution')
    return choice, probs[choice]


def apply(data, receipt):
    rows = candidates(data)
    if not isinstance(receipt, dict) or receipt.get('schemaVersion') != 1 or not isinstance(receipt.get('answers'), dict):
        raise ValueError('receipt requires schemaVersion 1 and answers object')
    expected = set(questions(data)['questions'])
    if set(receipt['answers']) - expected:
        raise ValueError('receipt contains unknown or stale candidate question IDs')
    thresholds = DEFINITIONS['thresholds']
    resolved = []
    for candidate in rows:
        ident = candidate_id(candidate)
        answers = {name: calibrated(receipt['answers'].get(ident + '.' + name), name)
                   for name in DEFINITIONS['questions']}
        selected = answers['classification']
        classification, confidence = selected if selected else ('unresolved', 0)
        reasons = []
        if selected is None or confidence < thresholds['classification']:
            classification = 'unresolved'
            reasons.append('classification lacks a calibrated probability at the required threshold')
        admission = {}
        for name in ('input', 'changesBehavior', 'discrete'):
            value = answers[name]
            admission[name] = (True if value >= thresholds['yes'] else False if value <= thresholds['no'] else None) if value is not None else None
        if classification in ('global_axis', 'conditional_axis'):
            confidence = min([confidence] + [answers[name] if answers[name] is not None else 0 for name in admission])
            if any(value is not True for value in admission.values()) or not candidate.get('values'):
                classification = 'unresolved'
                reasons.append('axis admission lacks evidenced input, behavioral distinction or discrete values')
            elif classification == 'conditional_axis' and not isinstance(candidate.get('appliesIf'), dict):
                classification = 'unresolved'
                reasons.append('conditional axis requires an evidenced structured scope predicate')
            elif classification == 'global_axis' and candidate.get('appliesIf', True) is not True:
                classification = 'unresolved'
                reasons.append('global axis conflicts with a restricted applicability predicate')
        row = {**candidate, 'classification': classification, 'confidence': confidence, 'admission': admission,
               'decisionEvidence': {'questionSetVersion': DEFINITIONS['questionSetVersion'], 'questionPrefix': ident,
                                    'classificationProbability': selected[1] if selected else None,
                                    'admissionProbabilities': {name: answers[name] for name in admission}}}
        if reasons:
            row['reason'] += '; ' + '; '.join(reasons)
        resolved.append(row)
    return {**data, 'schemaVersion': 2, 'candidateDimensions': resolved}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    command = commands.add_parser('questions')
    command.add_argument('input', type=Path)
    command = commands.add_parser('apply')
    command.add_argument('input', type=Path)
    command.add_argument('--answers', type=Path, required=True)
    command.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    try:
        data = json.loads(args.input.read_text(encoding='utf-8'))
        result = questions(data) if args.command == 'questions' else apply(data, json.loads(args.answers.read_text(encoding='utf-8')))
        encoded = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
        if args.command == 'apply':
            args.out.write_text(encoded, encoding='utf-8')
        else:
            print(encoded, end='')
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(2, f'BLOCKED: {exc}\n')


if __name__ == '__main__':
    main()
