import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/axis_candidates.py'
spec = importlib.util.spec_from_file_location('axis_candidates', SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class AxisCandidateTests(unittest.TestCase):
    def candidate(self, **changes):
        return {'key': 'channel', 'values': ['web', 'app'], 'reason': 'Source defines different limits',
                'sourceRefs': ['run://sources/prd.txt:2-2'],
                'sourceExcerpt': 'Web orders allow 5 items; app orders allow 8 items.', **changes}

    def receipt(self, data, classification='global_axis', class_probability=.9, **admissions):
        answers = {}
        for candidate in data['candidateDimensions']:
            ident = mod.candidate_id(candidate)
            options = mod.DEFINITIONS['questions']['classification']['criteria']
            probs = {option: (1 - class_probability) / (len(options) - 1) for option in options}
            probs[classification] = class_probability
            answers[ident + '.classification'] = {'choice': classification, 'probabilities': probs,
                                                  'probabilityKind': 'calibrated', 'confidence': 1}
            for name in ('input', 'changesBehavior', 'discrete'):
                answers[ident + '.' + name] = {'noul': admissions.get(name, .95), 'probabilityKind': 'calibrated'}
        return {'schemaVersion': 1, 'answers': answers}

    def test_one_batch_binds_full_evidence_and_preserves_conflicting_versions(self):
        first = self.candidate()
        second = self.candidate(values=['kiosk', 'phone'], sourceRefs=['run://sources/prd.txt:8-8'])
        data = {'candidateDimensions': [first, second]}
        payload = mod.questions(data)
        self.assertEqual(len(payload['questions']), 8)
        self.assertEqual(list(payload['state']['candidates'].values()), [first, second])
        self.assertEqual(set(payload), {'state', 'questions'})
        reordered = mod.questions({'candidateDimensions': [second, first]})
        self.assertEqual(set(payload['questions']), set(reordered['questions']))
        for question in payload['questions'].values():
            self.assertIn('state.candidates[', question['instructions'])
        result = mod.apply(data, self.receipt(data))
        self.assertEqual([row['values'] for row in result['candidateDimensions']], [first['values'], second['values']])

    def test_axis_requires_all_independent_admission_answers(self):
        data = {'candidateDimensions': [self.candidate()], 'scenarios': [{'scenarioId': 'SCN-1'}]}
        result = mod.apply(data, self.receipt(data))
        row = result['candidateDimensions'][0]
        self.assertEqual(result['schemaVersion'], 2)
        self.assertEqual(row['classification'], 'global_axis')
        self.assertEqual(row['admission'], {'input': True, 'changesBehavior': True, 'discrete': True})
        self.assertAlmostEqual(row['confidence'], .9)
        self.assertEqual(result['scenarios'], data['scenarios'])
        for fact in ('input', 'changesBehavior', 'discrete'):
            with self.subTest(fact=fact):
                row = mod.apply(data, self.receipt(data, **{fact: .51}))['candidateDimensions'][0]
                self.assertEqual(row['classification'], 'unresolved')
                self.assertIsNone(row['admission'][fact])
                self.assertEqual(row['sourceRefs'], data['candidateDimensions'][0]['sourceRefs'])
                self.assertIn(data['candidateDimensions'][0]['reason'], row['reason'])

    def test_direct_confidence_does_not_override_class_probability(self):
        data = {'candidateDimensions': [self.candidate()]}
        row = mod.apply(data, self.receipt(data, class_probability=.79))['candidateDimensions'][0]
        self.assertEqual(row['classification'], 'unresolved')
        self.assertEqual(row['confidence'], .79)

    def test_missing_or_uncalibrated_answers_stay_unresolved(self):
        data = {'candidateDimensions': [self.candidate()]}
        self.assertEqual(mod.apply(data, {'schemaVersion': 1, 'answers': {}})['candidateDimensions'][0]['classification'], 'unresolved')
        for kind in ('classification', 'input'):
            with self.subTest(kind=kind):
                receipt = self.receipt(data)
                answer = receipt['answers'][mod.candidate_id(data['candidateDimensions'][0]) + '.' + kind]
                answer.pop('probabilityKind')
                answer['confidence'] = 1
                self.assertEqual(mod.apply(data, receipt)['candidateDimensions'][0]['classification'], 'unresolved')

    def test_nonaxis_roles_and_local_scope_are_preserved(self):
        actor = self.candidate(key='operator', values=['operator-1'], sourceExcerpt='The operator clicks Submit.')
        data = {'candidateDimensions': [actor]}
        row = mod.apply(data, self.receipt(data, classification='data', changesBehavior=.1))['candidateDimensions'][0]
        self.assertEqual(row['classification'], 'data')
        self.assertFalse(row['admission']['changesBehavior'])
        scope = {'context': 'hasDiscount', 'in': [True]}
        local = self.candidate(appliesIf=scope, dependsOn=['discountEnabled'])
        data = {'candidateDimensions': [local]}
        row = mod.apply(data, self.receipt(data, classification='conditional_axis'))['candidateDimensions'][0]
        self.assertEqual(row['classification'], 'conditional_axis')
        self.assertEqual(row['appliesIf'], scope)
        self.assertEqual(row['dependsOn'], ['discountEnabled'])
        data['candidateDimensions'][0].pop('appliesIf')
        self.assertEqual(mod.apply(data, self.receipt(data, classification='conditional_axis'))['candidateDimensions'][0]['classification'], 'unresolved')
        data['candidateDimensions'][0]['appliesIf'] = 'hasDiscount == true'
        self.assertEqual(mod.apply(data, self.receipt(data, classification='conditional_axis'))['candidateDimensions'][0]['classification'], 'unresolved')
        data['candidateDimensions'][0]['appliesIf'] = scope
        self.assertEqual(mod.apply(data, self.receipt(data))['candidateDimensions'][0]['classification'], 'unresolved')

    def test_changed_evidence_rejects_stale_receipt(self):
        data = {'candidateDimensions': [self.candidate()]}
        receipt = self.receipt(data)
        data['candidateDimensions'][0]['sourceExcerpt'] += ' Changed.'
        with self.assertRaisesRegex(ValueError, 'stale'):
            mod.apply(data, receipt)

    def test_invalid_calibrated_answers_are_rejected(self):
        data = {'candidateDimensions': [self.candidate()]}
        ident = mod.candidate_id(data['candidateDimensions'][0])
        corruptions = [
            ('input', {'noul': True}),
            ('input', {'noul': float('nan')}),
            ('input', {'noul': 1.2}),
            ('classification', {'probabilities': {'global_axis': 1}}),
            ('classification', {'choice': 'action'}),
            ('classification', {'confidence': float('inf')})]
        for name, fields in corruptions:
            with self.subTest(fields=fields):
                receipt = self.receipt(data)
                receipt['answers'][ident + '.' + name].update(fields)
                with self.assertRaises(ValueError):
                    mod.apply(data, receipt)
        receipt = self.receipt(data)
        receipt['answers'][ident + '.classification']['probabilities']['action'] += .1
        with self.assertRaisesRegex(ValueError, 'sum'):
            mod.apply(data, receipt)

    def test_actual_source_text_is_required_and_zero_candidates_work(self):
        with self.assertRaisesRegex(ValueError, 'sourceExcerpt'):
            mod.questions({'candidateDimensions': [self.candidate(sourceExcerpt='')]})
        data = {'candidateDimensions': [], 'scenarios': [{'scenarioId': 'linear'}]}
        self.assertEqual(mod.questions(data)['questions'], {})
        self.assertEqual(mod.apply(data, {'schemaVersion': 1, 'answers': {}})['scenarios'], data['scenarios'])

    def test_cli_questions_and_apply_use_same_ids(self):
        data = {'candidateDimensions': [self.candidate()]}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, answers, output = (root / name for name in ('input.json', 'answers.json', 'out.json'))
            source.write_text(json.dumps(data))
            answers.write_text(json.dumps(self.receipt(data)))
            proc = subprocess.run([sys.executable, str(SCRIPT), 'questions', str(source)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(proc.stdout), mod.questions(data))
            proc = subprocess.run([sys.executable, str(SCRIPT), 'apply', str(source), '--answers', str(answers), '--out', str(output)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(output.read_text())['candidateDimensions'][0]['classification'], 'global_axis')


if __name__ == '__main__':
    unittest.main()
