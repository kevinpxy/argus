"""Synthetic fixtures exercise model-to-case handoffs, not a production PRD replay."""
import copy
import csv
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS.parents[1] / 'argus/scripts'))
import decision_model
import decision_table
import coverage_check
import emit_cases
import generation
import lifecycle
import slice_inputs


def model():
    return {'schemaVersion': 2, 'candidateDimensions': [
        {'key': 'membership', 'classification': 'global_axis', 'values': ['basic', 'premium'],
         'reason': 'The supplied membership rule changes access.', 'sourceRefs': ['prd.md:1'],
         'confidence': .98, 'admission': {'input': True, 'changesBehavior': True, 'discrete': True}}],
        'constraints': [], 'scenarios': [
            {'scenarioId': 'ACCESS', 'sourceRefs': ['prd.md:1'], 'acIds': ['AC-1'],
             'expected': 'Access follows the membership rule.',
             'ruleRefs': ['R1'], 'stateRefs': ['ACTIVE'], 'transitionRefs': ['ENTER'],
             'assertionRefs': ['A1']}],
        'required': {'scenarioIds': ['ACCESS'], 'ruleRefs': ['R1'], 'stateRefs': ['ACTIVE'],
                     'transitionRefs': ['ENTER'], 'assertionRefs': ['A1']}}


def cases_for(table):
    return [{'schemaVersion': 1, 'caseId': f'C{index}', 'title': f'Access {index}',
             'scenarioIds': [instance['scenarioId']], 'instanceIds': [instance['instanceId']],
             **{key: instance[key] for key in ('configuration', 'stageConfigurations', 'stageOrder', 'fixtureClasses', 'pathRefs')},
             'suite': 'ui', 'priority': 'P0', 'reviewStatus': 'draft',
             'fixtures': [json.dumps(instance['configuration'])],
             'steps': [{'id': 'enter', 'action': 'Enter the members area.'}],
             'assertions': [{'stepId': 'enter', 'expected': 'Access follows the rule.',
                             'ruleRefs': ['R1'], 'stateRefs': ['ACTIVE'],
                             'transitionRefs': ['ENTER'], 'assertionRefs': ['A1']}]}
            for index, instance in enumerate(decision_model.compile_model(table)['instances'], 1)]


class DecisionPipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.run = Path(self.temp.name)
        (self.run / 'cases').mkdir()
        self.table = model()

    def write(self, name, value):
        path = self.run / 'cases' / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding='utf-8')
        return path

    def build(self):
        self.write('scenarios.json', self.table['scenarios'])
        self.write('decision-model.json', self.table)
        result = subprocess.run([sys.executable, str(SCRIPTS / 'decision_table.py'),
                                 'build', str(self.run)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return decision_table.load(self.run, decision_table.TABLE)

    def test_build_expand_and_audit_use_precise_instance_bindings(self):
        table = self.build()
        cases = cases_for(table)
        self.write('cases.json', cases)
        self.assertEqual(decision_table.command_expand(self.run), 0)
        matrix = decision_table.load(self.run, decision_table.MATRIX)
        self.assertEqual(len(matrix['cells']), 2)
        self.assertEqual([cell['caseIds'] for cell in matrix['cells']], [['C1'], ['C2']])
        gaps = []
        stats = coverage_check.matrix_report(self.run / 'cases', cases, gaps, [], False)
        self.assertEqual(gaps, [])
        self.assertEqual(stats['covered'], stats['total'])
        cases[0].pop('instanceIds')
        self.write('cases.json', cases)
        gaps = []
        coverage_check.matrix_report(self.run / 'cases', cases, gaps, [], False)
        self.assertTrue(gaps)

    def test_zero_axis_build_keeps_original_scenario(self):
        self.table['candidateDimensions'] = []
        table = self.build()
        self.write('cases.json', cases_for(table))
        self.assertEqual(decision_table.command_expand(self.run), 0)
        matrix = decision_table.load(self.run, decision_table.MATRIX)
        self.assertEqual(matrix['dimensions'], [])
        self.assertEqual(matrix['instances'][0]['configuration'], {})
        gaps = []
        coverage_check.matrix_report(self.run / 'cases', cases_for(table), gaps, [], False)
        self.assertEqual(gaps, [])

    def test_matrix_drift_and_original_scenario_edits_block(self):
        table = self.build()
        cases = cases_for(table)
        self.write('cases.json', cases)
        decision_table.command_expand(self.run)
        matrix = decision_table.load(self.run, decision_table.MATRIX)
        matrix['cells'][0]['caseIds'] = ['C2']
        self.write('coverage-matrix.json', matrix)
        gaps = []
        coverage_check.matrix_report(self.run / 'cases', cases, gaps, [], False)
        self.assertTrue(any('不一致' in gap for gap in gaps))
        self.write('scenarios.json', [])
        self.assertTrue(any('指纹' in gap for gap in decision_table.blocking(table, self.run)))

    def test_generation_packets_only_include_owned_instances(self):
        table = self.build()
        instances = decision_model.compile_model(table)['instances']
        self.write('acs.json', [{'acId': 'AC-1'}])
        self.write('impact-analysis.json', {'obligations': [], 'sourceUnits': []})
        task = {'taskId': 'G1', 'scenarioIds': ['ACCESS'], 'caseIds': ['C1'],
                'instanceIds': [instances[0]['instanceId']]}
        plan = self.write('generation/plan.json', {'tasks': [task]})
        slice_inputs.build(self.run, plan)
        packet = (plan.parent / 'inputs/G1.md').read_text()
        self.assertIn(instances[0]['instanceId'], packet)
        self.assertNotIn(instances[1]['instanceId'], packet)
        self.assertIn('ENTER', packet)
        self.assertIn('prd.md:1', packet)

    def test_instance_ownership_allows_shared_scenario_without_borrowing(self):
        table = self.build()
        instances = decision_model.compile_model(table)['instances']
        ids = [item['instanceId'] for item in instances]
        frozen = self.write('generation/frozen/decision-table.json', table)
        frozen.write_bytes((self.run / 'cases/decision-table.json').read_bytes())
        root = frozen.parents[1]
        plan = {'schemaVersion': 1, 'phase': 'cases', 'runId': 'r', 'inputHash': 'a' * 64, 'baselineHash': 'b' * 64,
                'scenarioIds': ['ACCESS'], 'instanceIds': ids,
                'inputArtifacts': {'frozen/decision-table.json': generation.file_hash(frozen)},
                'tasks': [{'taskId': f'G{i}', 'scenarioIds': ['ACCESS'], 'instanceIds': [ident],
                           'caseIds': [f'C{i}'], 'outputFiles': ['cases.json'], 'dependsOn': []}
                          for i, ident in enumerate(ids, 1)]}
        tasks, _ = generation.validate_plan(plan)
        generation.instance_model(plan, root, tasks)
        state = {'schemaVersion': 1, 'planHash': generation.digest(plan),
                 'attempts': {'G1': 1, 'G2': 1}, 'running': [], 'failed': []}
        cases = cases_for(table)
        for index, case in enumerate(cases, 1):
            self.write(f'generation/G{index}/1/cases.json', [case])
            generation.seal(plan, state, root, f'G{index}', [])
        self.assertEqual(generation.evaluate(plan, state, root)['status'], 'PASSED')
        invalid = copy.deepcopy(cases[0])
        invalid['configuration'] = cases[1]['configuration']
        state['attempts']['G1'] = 2
        self.write('generation/G1/2/cases.json', [invalid])
        generation.seal(plan, state, root, 'G1', [])
        with self.assertRaisesRegex(ValueError, 'configuration does not match'):
            generation.evaluate(plan, state, root)
        case = cases_for(table)[0]
        generation.validate_case(case, tasks['G1'], 'draft')
        case['instanceIds'] = [ids[1]]
        with self.assertRaisesRegex(ValueError, 'instance scope'):
            generation.validate_case(case, tasks['G1'], 'draft')
        plan['tasks'][1]['instanceIds'] = [ids[0]]
        with self.assertRaisesRegex(ValueError, 'instance ownership'):
            generation.validate_plan(plan)

    def test_step_tsv_preserves_instance_and_assertion_trace(self):
        stream = io.StringIO()
        columns = [*emit_cases.HEADERS, *emit_cases.MODEL_COLUMNS]
        writer = csv.DictWriter(stream, columns, delimiter='\t')
        writer.writeheader()
        writer.writerow({'caseId': 'C1', 'scenarioId': 'ACCESS', 'instanceIds': 'I1',
                         'title': 'Member access', 'priority': 'P0', 'suite': 'ui',
                         'stepId': 'enter', 'action': 'Enter', 'expected': 'Access permitted',
                         'configuration': '{"membership":"basic"}',
                         'ruleRefs': 'R1', 'stateRefs': 'ACTIVE', 'transitionRefs': 'ENTER',
                         'assertionRefs': 'A1'})
        case = emit_cases.convert(stream.getvalue())[0]
        self.assertEqual(case['instanceIds'], ['I1'])
        self.assertEqual(case['configuration'], {'membership': 'basic'})
        self.assertEqual(case['assertions'][0]['transitionRefs'], ['ENTER'])

    def test_web_and_mobile_binding_preserves_instances_and_sources(self):
        cases = cases_for(self.table)
        for spec_file in ('membership.spec.ts', 'test_membership.py'):
            plan = {'tasks': [{'taskId': 'G1', 'specFile': spec_file,
                               'caseIds': [case['caseId'] for case in cases]}]}
            receipt = {'discoveredTitles': {case['caseId']: case['title'] for case in cases}}
            def read(_run, name):
                return plan if name.endswith('plan.json') else receipt if name.endswith('result.json') else {}
            with patch.object(lifecycle, 'read', side_effect=read), \
                    patch.object(lifecycle, 'approved_cases', return_value=copy.deepcopy(cases)), \
                    patch.object(lifecycle, 'publication_inputs'), patch.object(lifecycle, 'published_hash'):
                bound = lifecycle.execution_cases(self.run)
            self.assertEqual(bound[0]['instanceIds'], cases[0]['instanceIds'])
            self.assertEqual(bound[0]['assertions'], cases[0]['assertions'])
            self.assertIn(spec_file, bound[0]['automationRef'])

    def test_synthetic_approval_regression_keeps_local_path_and_stage_actor(self):
        base = self.table['candidateDimensions'][0]
        self.table['candidateDimensions'] = [
            {**base, 'key': '重新处理方式', 'values': ['重新发起', '继续处理']},
            {**base, 'key': '原节点路径', 'values': ['仍可定位', '定义已替换'],
             'classification': 'conditional_axis',
             'appliesIf': {'context': '经过原节点', 'in': [True]}},
            {**base, 'key': '执行人', 'values': ['原处理人', '接手人'], 'classification': 'data'}]
        original = self.table['scenarios'][0]
        self.table['scenarios'] = [
            {**original, 'scenarioId': 'REACH', 'context': {'经过原节点': True},
             'stages': [{'stageId': 'before', 'assignments': [
                 {'key': '执行人', 'value': '原处理人', 'sourceRefs': ['synthetic-approval.md:1']}]},
                        {'stageId': 'after', 'assignments': [
                 {'key': '执行人', 'value': '接手人', 'sourceRefs': ['synthetic-approval.md:2']}]}]},
            {**original, 'scenarioId': 'BYPASS', 'context': {'经过原节点': False}}]
        self.table['required']['scenarioIds'] = ['REACH', 'BYPASS']
        table = self.build()
        report = decision_model.audit(table, cases_for(table), self.table['scenarios'])
        self.assertEqual(report['errors'], [])
        self.assertEqual(report['counts']['legalCombinations'], 6)
        self.assertEqual(report['coverage']['scenarios']['covered'], 2)
        bypass = [item for item in report['instances'] if item['scenarioId'] == 'BYPASS']
        self.assertTrue(all('原节点路径' not in item['configuration'] for item in bypass))
        self.assertIn('SEQUENTIAL_VALUE_CHANGE', {issue['classification'] for issue in report['issues']})


if __name__ == '__main__':
    unittest.main()
