"""Synthetic domains only: these fixtures are not a historical PRD reproduction."""
import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from decision_model import audit, axes_of, compile_model, is_v2


def dimension(key, values, classification='global_axis', **extra):
    return {'key': key, 'classification': classification, 'values': values,
            'reason': 'Synthetic source defines distinct behavior', 'sourceRefs': ['synthetic:1'],
            'confidence': 0.95, 'admission': {'input': True, 'changesBehavior': True, 'discrete': True}, **extra}


def scenario(ident='SCN-1', **extra):
    return {'scenarioId': ident, 'sourceRefs': ['synthetic:2'],
            'ruleRefs': ['RULE-1'], 'stateRefs': ['STATE-1'], 'transitionRefs': ['TRANS-1'],
            'assertionRefs': ['ASSERT-1'], **extra}


def model(dimensions=(), scenarios=None, **extra):
    return {'schemaVersion': 2, 'candidateDimensions': list(dimensions),
            'scenarios': [scenario()] if scenarios is None else scenarios, **extra}


def cases_for(report):
    return [{'caseId': 'CASE-' + row['instanceId'], 'instanceIds': [row['instanceId']],
             'scenarioIds': [row['scenarioId']], 'configuration': row['configuration'],
             **{key: row[key] for key in ('stageConfigurations', 'stageOrder', 'fixtureClasses', 'pathRefs')},
             'steps': [{'id': 'step-1', 'action': 'Perform synthetic domain action'}],
             'assertions': [{'stepId': 'step-1', 'expected': 'Observe synthetic source outcome',
                             **{key: row[key] for key in ('ruleRefs', 'stateRefs', 'transitionRefs', 'assertionRefs')}}]}
            for row in report['instances']]


class DecisionModelTest(unittest.TestCase):
    def test_nested_conditional_axes_inherit_inapplicability(self):
        table = model([dimension('coupon', ['used', 'absent']),
                       dimension('kind', ['fixed', 'percent'], 'conditional_axis',
                                 appliesIf={'axis': 'coupon', 'in': ['used']}),
                       dimension('fixed-kind', ['standard', 'promotion'], 'conditional_axis',
                                 appliesIf={'axis': 'kind', 'in': ['fixed']})])
        report = self.assert_passes(table)
        self.assertEqual(report['counts']['legalCombinations'], 4)
        absent = next(row for row in report['instances'] if row['configuration']['coupon'] == 'absent')
        self.assertEqual(absent['configuration'], {'coupon': 'absent'})
        self.assertEqual(absent['notApplicableAxes'], ['fixed-kind', 'kind'])
        table['candidateDimensions'][-1]['appliesIf'] = {'not': {'axis': 'kind', 'in': ['fixed']}}
        absent = next(row for row in self.assert_passes(table)['instances'] if row['configuration']['coupon'] == 'absent')
        self.assertNotIn('fixed-kind', absent['configuration'])

    def test_generic_case_cannot_borrow_multiple_configurations(self):
        table = model([dimension('tier', ['basic', 'paid'])])
        report = compile_model(table)
        case = cases_for(report)[0]
        case.pop('configuration')
        case['instanceIds'] = [item['instanceId'] for item in report['instances']]
        case['fixtures'] = ['tier=basic']
        self.assertEqual(audit(table, [case])['status'], 'BLOCKED')

    def test_inactive_axis_cannot_be_assigned_by_a_stage(self):
        table = model([dimension('coupon', ['used', 'absent']),
                       dimension('kind', ['fixed', 'percent'], 'conditional_axis',
                                 appliesIf={'axis': 'coupon', 'in': ['used']})],
                      [scenario(axisConstraints={'coupon': ['absent']}, stages=[
                          {'stageId': 'apply', 'assignments': [
                              {'key': 'kind', 'value': 'fixed', 'sourceRefs': ['synthetic:3']}]}])])
        report = compile_model(table)
        self.assertEqual(report['status'], 'BLOCKED')
        self.assertIn('TRUE_CONFLICT', {item['classification'] for item in report['issues']})

    def test_stage_order_is_part_of_instance_identity(self):
        table = model([dimension('actor', ['owner', 'guest'], 'data')], [scenario(stages=[
            {'stageId': 'before', 'assignments': [{'key': 'actor', 'value': 'owner', 'sourceRefs': ['synthetic:3']}]},
            {'stageId': 'after', 'assignments': [{'key': 'actor', 'value': 'guest', 'sourceRefs': ['synthetic:4']}]}])])
        first = compile_model(table)['instances'][0]['instanceId']
        table['scenarios'][0]['stages'].reverse()
        second = compile_model(table)['instances'][0]['instanceId']
        self.assertNotEqual(first, second)

    def assert_passes(self, table):
        report = compile_model(table)
        self.assertEqual(report['status'], 'PASSED', report['errors'])
        result = audit(table, cases_for(report))
        self.assertEqual(result['status'], 'PASSED', result['errors'])
        return report

    def test_three_synthetic_domains_use_evidence_not_field_names(self):
        domains = [('order-channel', ['web', 'shop']), ('membership-tier', ['basic', 'paid']),
                   ('booking-slot', ['morning', 'evening'])]
        for key, values in domains:
            with self.subTest(domain=key):
                report = self.assert_passes(model([dimension(key, values)]))
                self.assertEqual(report['counts']['axes'], 1)
                self.assertEqual({row['configuration'][key] for row in report['instances']}, set(values))

    def test_zero_axes_still_preserves_scenarios_and_assertions(self):
        report = self.assert_passes(model(scenarios=[scenario(), scenario('SCN-2')]))
        self.assertEqual(len(report['instances']), 2)
        self.assertEqual(report['instances'][0]['configuration'], {})
        self.assertEqual(report['cells'][0]['scenarioIds'], ['SCN-1', 'SCN-2'])
        self.assertEqual(len(report['cells'][0]['instanceIds']), 2)

    def test_same_field_can_be_axis_or_actor_data(self):
        for classification, count in [('global_axis', 2), ('data', 1), ('action', 1), ('assertion', 1)]:
            table = model([dimension('actor', ['owner', 'guest'], classification)])
            self.assertEqual(len(self.assert_passes(table)['instances']), count)
            self.assertEqual(len(axes_of(table)), int(classification == 'global_axis'))

    def test_conditional_axis_omitted_when_inactive(self):
        table = model([dimension('coupon', ['used', 'absent']),
                       dimension('coupon-kind', ['fixed', 'percent'], 'conditional_axis',
                                 appliesIf={'axis': 'coupon', 'in': ['used']})])
        report = self.assert_passes(table)
        self.assertEqual(len(report['instances']), 3)
        inactive = next(row for row in report['instances'] if row['configuration']['coupon'] == 'absent')
        self.assertNotIn('coupon-kind', inactive['configuration'])
        self.assertEqual(inactive['notApplicableAxes'], ['coupon-kind'])
        self.assertIn('OUT_OF_SCOPE', {issue['classification'] for issue in report['issues']})

    def test_unknown_is_not_inactive_and_missing_fact_cannot_pass(self):
        table = model([dimension('refund-reason', ['late', 'fault'], 'conditional_axis',
                                 appliesIf={'context': 'refund', 'in': [True]})])
        report = compile_model(table)
        self.assertEqual(report['status'], 'BLOCKED')
        self.assertFalse(report['enumerationComplete'])
        self.assertIsNone(report['counts']['legalCombinations'])
        self.assertIn('INSUFFICIENT_EVIDENCE', {issue['classification'] for issue in report['issues']})
        self.assertNotIn('OUT_OF_SCOPE', {issue['classification'] for issue in report['issues']})
        table['scenarios'][0]['context'] = {'refund': False}
        self.assertEqual(self.assert_passes(table)['instances'][0]['configuration'], {})

    def test_requires_and_excludes_filter_with_source_evidence(self):
        table = model([dimension('channel', ['web', 'shop']), dimension('payment', ['cash', 'card'])],
                      constraints=[{'constraintId': 'web-cash', 'when': {'axis': 'channel', 'in': ['web']},
                                    'requires': {'axis': 'payment', 'in': ['card']},
                                    'reason': 'Synthetic web requires card', 'sourceRefs': ['synthetic:3']},
                                   {'constraintId': 'shop-card', 'when': {'axis': 'channel', 'in': ['shop']},
                                    'excludes': {'axis': 'payment', 'in': ['card']},
                                    'reason': 'Synthetic shop excludes card', 'sourceRefs': ['synthetic:4']}])
        report = self.assert_passes(table)
        self.assertEqual(report['counts']['candidateCombinations'], 4)
        self.assertEqual(report['counts']['legalCombinations'], 2)
        excluded = [issue for issue in report['issues'] if issue['classification'] == 'INVALID_COMBINATION']
        self.assertEqual(len(excluded), 2)
        self.assertTrue(all(issue['sourceRefs'] and issue['constraintId'] for issue in excluded))

    def test_no_legal_configuration_is_scenario_gap(self):
        table = model(constraints=[{'constraintId': 'impossible', 'requires': False,
                                    'reason': 'Synthetic impossible precondition', 'sourceRefs': ['synthetic:3']}])
        report = compile_model(table)
        self.assertEqual(report['status'], 'BLOCKED')
        self.assertEqual(report['coverage']['scenarios']['missing'], ['SCN-1'])

    def test_multi_config_is_valid_and_stage_changes_not_simultaneous_conflicts(self):
        stages = [{'stageId': 'before', 'assignments': [{'key': 'actor', 'value': 'owner', 'sourceRefs': ['synthetic:4']}]},
                  {'stageId': 'after', 'assignments': [{'key': 'actor', 'value': 'guest', 'sourceRefs': ['synthetic:5']}]}]
        table = model([dimension('channel', ['web', 'shop']), dimension('actor', ['owner', 'guest'], 'data')],
                      [scenario(stages=stages)])
        report = self.assert_passes(table)
        self.assertEqual(report['instances'][0]['stageConfigurations'], {'before': {'actor': 'owner'}, 'after': {'actor': 'guest'}})
        self.assertEqual({issue['classification'] for issue in report['issues']}, {'VALID_MULTI_CONFIG', 'SEQUENTIAL_VALUE_CHANGE'})

    def test_true_conflict_blocks_in_same_stage(self):
        table = model([dimension('actor', ['owner', 'guest'], 'action')],
                      [scenario(stages=[{'stageId': 'same', 'assignments': [
                          {'key': 'actor', 'value': 'owner', 'sourceRefs': ['synthetic:4']},
                          {'key': 'actor', 'value': 'guest', 'sourceRefs': ['synthetic:5']}]}])])
        report = compile_model(table)
        self.assertEqual(report['status'], 'BLOCKED')
        issue = next(issue for issue in report['issues'] if issue['classification'] == 'TRUE_CONFLICT')
        self.assertEqual(issue['stageId'], 'same')
        self.assertEqual(set(issue['values']), {'owner', 'guest'})

    def test_stage_cannot_change_fixed_instance_axis(self):
        table = model([dimension('tier', ['basic', 'paid'])], [scenario(stages=[
            {'stageId': 'check', 'assignments': [{'key': 'tier', 'value': 'paid', 'sourceRefs': ['synthetic:3']}]}])])
        report = compile_model(table)
        self.assertEqual(report['status'], 'BLOCKED')
        self.assertEqual(len(report['instances']), 1)
        self.assertEqual(report['instances'][0]['configuration']['tier'], 'paid')
        self.assertIn('TRUE_CONFLICT', {row['classification'] for row in report['issues']})
        table['scenarios'][0]['axisConstraints'] = {'tier': ['paid']}
        self.assert_passes(table)

    def test_equivalence_hint_never_deletes_dimensions(self):
        table = model([dimension('a', ['x', 'y'], equivalentTo='b'), dimension('b', ['x', 'y'])])
        report = self.assert_passes(table)
        self.assertEqual(report['counts']['axes'], 2)
        self.assertEqual(len(report['instances']), 4)
        self.assertIn('OVERLAPPING_OR_REDUNDANT_AXES', {issue['classification'] for issue in report['issues']})

    def test_output_budget_preserves_representative_of_each_scenario(self):
        table = model([dimension('tier', ['basic', 'paid'])], [scenario(), scenario('SCN-2')],
                      budget={'maxInstances': 2, 'maxCandidates': 20})
        report = compile_model(table)
        self.assertEqual(report['status'], 'BLOCKED')
        self.assertEqual({row['scenarioId'] for row in report['instances']}, {'SCN-1', 'SCN-2'})
        self.assertEqual(len(report['unselected']), 2)
        self.assertTrue(report['enumerationComplete'])
        self.assertEqual(report['coverage']['combinations']['total'], 4)
        self.assertEqual(report['coverage']['combinations']['strategy'], 'budgeted')

    def test_search_budget_does_not_claim_exact_legal_total(self):
        table = model([dimension('axis-' + str(i), ['x', 'y']) for i in range(20)],
                      budget={'maxInstances': 4, 'maxCandidates': 7})
        report = compile_model(table)
        self.assertEqual(report['status'], 'BLOCKED')
        self.assertFalse(report['enumerationComplete'])
        self.assertIsNone(report['counts']['legalCombinations'])
        self.assertIsNone(report['coverage']['combinations']['total'])
        self.assertLessEqual(report['counts']['candidateCombinations'], 7)
        self.assertLessEqual(len(report['instances']), 4)

    def test_stable_ids_ignore_candidate_and_value_order(self):
        table = model([dimension('a', ['x', 'y']), dimension('b', ['p', 'q'])],
                      [scenario(fixtureClasses=['large', 'small'], pathRefs=['p2', 'p1'], axisConstraints={'a': ['x', 'x', 'y']})])
        first = self.assert_passes(table)
        changed = copy.deepcopy(table)
        changed['candidateDimensions'].reverse()
        changed['candidateDimensions'][0]['values'].reverse()
        changed['scenarios'][0]['fixtureClasses'].reverse()
        second = self.assert_passes(changed)
        self.assertEqual({row['instanceId'] for row in first['instances']}, {row['instanceId'] for row in second['instances']})
        self.assertEqual(len(first['instances']), 4)
        changed['scenarios'][0]['pathRefs'].append('new-path')
        self.assertNotEqual(first['instances'][0]['instanceId'], compile_model(changed)['instances'][0]['instanceId'])
        changed = copy.deepcopy(table)
        changed['scenarios'][0]['pathRefs'].reverse()
        self.assertNotEqual(first['instances'][0]['instanceId'], compile_model(changed)['instances'][0]['instanceId'])

    def test_malformed_ast_and_cycle_fail_without_evaluation(self):
        for predicate in ['__import__("os").system("false")', {'all': []}, {'axis': 'unknown', 'in': ['x']},
                          {'context': 'a', 'in': [{}]}, {'not': {}}, {'any': 'wrong'}, {'axis': [], 'in': ['x']}]:
            with self.subTest(predicate=predicate):
                table = model([dimension('a', ['x', 'y'], 'conditional_axis', appliesIf=predicate)])
                self.assertEqual(compile_model(table)['status'], 'BLOCKED')
        cycle = model([dimension('a', ['x', 'y'], dependsOn=['b']), dimension('b', ['x', 'y'], dependsOn=['a'])])
        self.assertTrue(any('cycle' in error for error in compile_model(cycle)['errors']))

    def test_missing_evidence_never_silently_drops_candidate(self):
        for field, value in [('confidence', float('nan')), ('confidence', 0.5), ('confidence', True),
                             ('sourceRefs', []), ('reason', ''), ('classification', 'unresolved'), ('admission', {})]:
            table = model([dimension('a', ['x', 'y'])])
            table['candidateDimensions'][0][field] = value
            report = compile_model(table)
            self.assertEqual(report['status'], 'BLOCKED', (field, value))
            self.assertIn('INSUFFICIENT_EVIDENCE', {issue['classification'] for issue in report['issues']})

    def test_baseline_scenario_and_all_reference_kinds_preserved(self):
        baseline = [scenario(), scenario('SCN-2', ruleRefs=['RULE-2'])]
        report = compile_model(model(), baseline)
        self.assertEqual(report['status'], 'BLOCKED')
        self.assertEqual(report['coverage']['scenarios']['total'], 2)
        for field in ('ruleRefs', 'stateRefs', 'transitionRefs', 'assertionRefs', 'sourceRefs'):
            table = model()
            table['scenarios'][0][field] = ['replacement']
            report = compile_model(table, [scenario()])
            self.assertEqual(report['status'], 'BLOCKED', field)
            self.assertTrue(any('baseline ' + field in error for error in report['errors']))

    def test_original_expected_conditions_and_ordered_flow_cannot_be_replaced(self):
        table = model([dimension('tier', ['basic', 'paid'])], [scenario(
            expected='The original outcome', preconditions=['Original entry condition'],
            axisConstraints={'tier': ['basic', 'paid']}, context={'ready': True},
            steps=['First action', 'Second action'])])
        baseline = copy.deepcopy(table['scenarios'])
        for field in ('expected', 'preconditions', 'axisConstraints', 'context', 'steps'):
            changed = copy.deepcopy(table)
            changed['scenarios'][0].pop(field)
            self.assertEqual(compile_model(changed, baseline)['status'], 'BLOCKED', field)

    def test_required_inventory_cannot_be_reduced_by_axis_selection(self):
        for field in ('ruleRefs', 'stateRefs', 'transitionRefs', 'assertionRefs'):
            report = compile_model(model(required={field: ['UNMAPPED']}))
            self.assertEqual(report['status'], 'BLOCKED')
            self.assertTrue(any('not mapped' in error for error in report['errors']))

    def test_case_must_bind_exact_instance_not_borrow_scenario_coverage(self):
        table = model([dimension('tier', ['basic', 'paid'])])
        cases = cases_for(compile_model(table))
        report = audit(table, cases[:1])
        self.assertEqual(report['coverage']['instances']['covered'], 1)
        self.assertEqual(report['status'], 'BLOCKED')
        cases[1]['instanceIds'] = ['UNKNOWN']
        self.assertTrue(any('unknown/unselected' in error for error in audit(table, cases)['errors']))
        del cases[0]['instanceIds']
        self.assertTrue(any('instanceIds' in error for error in audit(table, cases)['errors']))

    def test_case_wrong_scenario_and_fixture_configuration_rejected(self):
        table = model([dimension('tier', ['basic', 'paid'])])
        cases = cases_for(compile_model(table))
        cases[0]['scenarioIds'] = ['SCN-other']
        self.assertEqual(audit(table, cases)['status'], 'BLOCKED')
        cases = cases_for(compile_model(table))
        cases[0]['fixtures'] = {'configuration': {'tier': 'other'}}
        self.assertTrue(any('fixtures must be an array' in error for error in audit(table, cases)['errors']))

    def test_metadata_alone_does_not_cover_mandatory_assertion_targets(self):
        table = model()
        cases = cases_for(compile_model(table))
        for field in ('ruleRefs', 'stateRefs', 'transitionRefs', 'assertionRefs'):
            cases[0][field] = cases[0]['assertions'][0].pop(field)
        report = audit(table, cases)
        self.assertEqual(report['status'], 'BLOCKED')
        self.assertEqual(report['coverage']['rules']['covered'], 0)
        self.assertEqual(report['coverage']['transitions']['covered'], 0)
        cases[0]['assertions'][0]['stepId'] = 'nonexistent'
        self.assertEqual(audit(table, cases)['coverage']['instances']['covered'], 0)

    def test_instances_cannot_borrow_each_others_assertion_coverage(self):
        table = model([dimension('tier', ['basic', 'paid'])])
        cases = cases_for(compile_model(table))
        cases[0]['assertions'][0].pop('ruleRefs')
        report = audit(table, cases)
        self.assertEqual(report['status'], 'BLOCKED')
        self.assertEqual(report['coverage']['rules']['covered'], 1)
        self.assertEqual(report['coverage']['instances']['covered'], 1)
        self.assertTrue(any('instance ruleRefs assertions missing' in error for error in report['errors']))
        supplementary = copy.deepcopy(cases[0])
        supplementary['caseId'] += '-supplementary'
        supplementary['assertions'][0]['ruleRefs'] = ['RULE-1']
        self.assertEqual(audit(table, cases + [supplementary])['status'], 'PASSED')

    def test_execution_is_separate_from_designed_coverage(self):
        table = model()
        cases = cases_for(compile_model(table))
        report = audit(table, cases, execution_results=[{'caseId': cases[0]['caseId'], 'status': 'FAILED'}])
        self.assertEqual(report['status'], 'PASSED')
        self.assertEqual(report['coverage']['rules']['covered'], 1)
        self.assertEqual(report['coverage']['execution']['failed'], 1)
        self.assertEqual(report['coverage']['execution']['executed'], 1)

    def test_malformed_json_shapes_report_errors_not_exceptions(self):
        for value in [None, False, 0, 'wrong', [], {}, [None], {'bad': []}]:
            for field in ('candidateDimensions', 'constraints', 'scenarios', 'budget', 'required'):
                table = model()
                table[field] = value
                report = compile_model(table)
                self.assertIsInstance(report['errors'], list)
                self.assertIsInstance(audit(table, [])['errors'], list)
            for field in ('values', 'dependsOn', 'sourceRefs', 'appliesIf', 'equivalentTo'):
                table = model([dimension('a', ['x', 'y'])])
                table['candidateDimensions'][0][field] = value
                self.assertIsInstance(compile_model(table)['errors'], list)
            table = model()
            for field in ('axisConstraints', 'context', 'stages', 'ruleRefs', 'fixtureClasses'):
                changed = copy.deepcopy(table)
                changed['scenarios'][0][field] = value
                self.assertIsInstance(compile_model(changed)['errors'], list)
            self.assertIsInstance(audit(model(), value)['errors'], list)
        self.assertFalse(is_v2(None))
        self.assertEqual(audit([], [])['status'], 'BLOCKED')
        self.assertEqual(axes_of({'candidateDimensions': None}), [])


if __name__ == '__main__':
    unittest.main()
