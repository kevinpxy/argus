"""Scenario-first decision models; evidence selects axes, executable assertions cover rules.

Predicates have three-valued semantics: an absent fact is unknown, never false.
This module validates supplied classifications; it does not infer business semantics.
"""
import hashlib
import json
import math
from pathlib import Path


AXIS_CLASSES = ('global_axis', 'conditional_axis')
CLASSES = AXIS_CLASSES + ('precondition', 'action', 'data', 'assertion', 'unresolved')
REFS = ('ruleRefs', 'stateRefs', 'transitionRefs', 'assertionRefs')
METRICS = dict(zip(REFS, ('rules', 'states', 'transitions', 'assertions')))
THRESHOLDS = json.loads((Path(__file__).resolve().parents[1] / 'references/axis-questions.json').read_text())['thresholds']


def is_v2(table):
    return isinstance(table, dict) and type(table.get('schemaVersion')) is int and table['schemaVersion'] == 2


def axes_of(table):
    candidates = table.get('candidateDimensions', []) if isinstance(table, dict) else []
    return [{**row, 'name': row.get('key')} for row in candidates
            if isinstance(row, dict) and row.get('classification') in AXIS_CLASSES] if isinstance(candidates, list) else []


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _strings(value, nonempty=False):
    return isinstance(value, list) and (bool(value) or not nonempty) and all(_text(x) for x in value)


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'))


def _issue(report, classification, action, scenario=None, dimension=None, stage=None,
           values=None, refs=None, blocking=False, **extra):
    item = {'classification': classification, 'scenarioId': scenario, 'dimension': dimension,
            'stageId': stage, 'values': values or [], 'sourceRefs': refs or [], 'action': action, **extra}
    if item not in report['issues']:
        report['issues'].append(item)
    if blocking and action not in report['errors']:
        report['errors'].append(action)


def _predicate_refs(predicate, candidates, label, errors, depth=0):
    if isinstance(predicate, bool):
        return set()
    if depth > 40 or not isinstance(predicate, dict):
        errors.append(f'{label}: invalid predicate (expected structured AST, depth <= 40)')
        return set()
    keys = set(predicate)
    if keys in ({'axis', 'in'}, {'context', 'in'}):
        kind = 'axis' if 'axis' in predicate else 'context'
        key, values = predicate[kind], predicate['in']
        if (not _text(key) or not isinstance(values, list) or not values
                or any(not isinstance(x, (str, bool, int, float)) or
                       isinstance(x, float) and not math.isfinite(x) for x in values)):
            errors.append(f'{label}: invalid predicate key or values')
            return set()
        if kind == 'axis':
            if key not in candidates or candidates[key].get('classification') not in AXIS_CLASSES:
                errors.append(f'{label}: unknown axis {key}')
            elif not _strings(candidates[key].get('values')) or any(x not in candidates[key]['values'] for x in values):
                errors.append(f'{label}: predicate values outside axis {key}')
            return {key}
        return set()
    if keys == {'not'}:
        return _predicate_refs(predicate['not'], candidates, label, errors, depth + 1)
    if keys in ({'all'}, {'any'}):
        children = predicate[next(iter(keys))]
        if not isinstance(children, list) or not children:
            errors.append(f'{label}: all/any needs a nonempty predicate array')
            return set()
        found = set()
        for child in children:
            found.update(_predicate_refs(child, candidates, label, errors, depth + 1))
        return found
    errors.append(f'{label}: unsupported predicate shape')
    return set()


_INACTIVE = object()


def _evaluate(predicate, configuration, context, inactive=()):
    if isinstance(predicate, bool):
        return predicate
    if 'axis' in predicate or 'context' in predicate:
        kind = 'axis' if 'axis' in predicate else 'context'
        source = configuration if kind == 'axis' else context
        key = predicate[kind]
        if kind == 'axis' and key in inactive:
            return _INACTIVE
        return source[key] in predicate['in'] if key in source and source[key] is not None else None
    if 'not' in predicate:
        value = _evaluate(predicate['not'], configuration, context, inactive)
        return value if value is None or value is _INACTIVE else not value
    operator = 'all' if 'all' in predicate else 'any'
    results = [_evaluate(child, configuration, context, inactive) for child in predicate[operator]]
    if operator == 'all':
        return False if False in results else _INACTIVE if _INACTIVE in results else None if None in results else True
    return True if True in results else None if None in results else _INACTIVE if _INACTIVE in results else False


def _condition(predicate, configuration, context, inactive):
    value = _evaluate(predicate, configuration, context, inactive)
    return False if value is _INACTIVE else value


def _metric(required, covered):
    required, covered = set(required), set(covered)
    return {'total': len(required), 'covered': len(required & covered),
            'missing': sorted(required - covered)}


def _inventory(table, source_scenarios, errors):
    required = {'scenarioIds': set(), **{key: set() for key in REFS}}
    declared = table.get('required', {})
    if not isinstance(declared, dict):
        errors.append('required must be an object')
        declared = {}
    for key in required:
        values = declared.get(key, [])
        if not _strings(values):
            errors.append(f'required.{key} must be a string array')
        else:
            required[key].update(values)
    rows = table.get('scenarios', [])
    if isinstance(source_scenarios, dict):
        source_scenarios = source_scenarios.get('scenarios')
    if source_scenarios is not None and not isinstance(source_scenarios, list):
        errors.append('source_scenarios must be an array or {scenarios: [...]}')
        source_scenarios = []
    for row in (rows if isinstance(rows, list) else []) + (source_scenarios or []):
        if not isinstance(row, dict) or not _text(row.get('scenarioId')):
            errors.append('scenario requires scenarioId')
            continue
        required['scenarioIds'].add(row['scenarioId'])
        for key in REFS:
            if not _strings(row.get(key, [])):
                errors.append(f'{row["scenarioId"]}.{key} must be a string array')
            else:
                required[key].update(row.get(key, []))
    return required, source_scenarios or []


def _validate(table, source_scenarios, report):
    errors, candidates = report['errors'], {}
    rows = table.get('candidateDimensions')
    if not isinstance(rows, list):
        errors.append('candidateDimensions must be an array (zero axes is valid)')
        rows = []
    for row in rows:
        if not isinstance(row, dict) or not _text(row.get('key')):
            errors.append('candidate dimension requires key')
            continue
        key = row['key']
        if key in candidates:
            errors.append(f'duplicate candidate dimension: {key}')
        candidates[key] = row
        classification, confidence = row.get('classification'), row.get('confidence')
        minimum = max(THRESHOLDS['classification'], THRESHOLDS['yes']) if classification in AXIS_CLASSES else THRESHOLDS['classification']
        if classification not in CLASSES:
            errors.append(f'{key}: invalid classification')
        if (classification == 'unresolved' or not _text(row.get('reason'))
                or not _strings(row.get('sourceRefs'), True)
                or type(confidence) not in (float, int) or not 0 <= confidence <= 1
                or not math.isfinite(confidence) or confidence < minimum):
            _issue(report, 'INSUFFICIENT_EVIDENCE', f'{key}: classification needs evidence and confidence >= {minimum}',
                   dimension=key, refs=row.get('sourceRefs') if _strings(row.get('sourceRefs')) else [], blocking=True)
        values = row.get('values', [])
        if not _strings(values) or len(values) != len(set(values)):
            errors.append(f'{key}: values must be distinct nonempty strings')
        elif classification in AXIS_CLASSES and len(values) < 2:
            errors.append(f'{key}: selected axis needs at least two values')
        if classification in AXIS_CLASSES:
            admission = row.get('admission')
            if not isinstance(admission, dict) or any(admission.get(k) is not True for k in ('input', 'changesBehavior', 'discrete')):
                _issue(report, 'INSUFFICIENT_EVIDENCE', f'{key}: selected axis needs input/changesBehavior/discrete admission evidence',
                       dimension=key, refs=row.get('sourceRefs', []), blocking=True)
            if classification == 'conditional_axis' and not isinstance(row.get('appliesIf'), dict):
                errors.append(f'{key}: conditional axis requires structured appliesIf')
            if classification == 'global_axis' and row.get('appliesIf', True) is not True:
                errors.append(f'{key}: scoped axis must be classified conditional_axis')
        if not _strings(row.get('dependsOn', [])):
            errors.append(f'{key}: dependsOn must be a string array')
    required, baseline = _inventory(table, source_scenarios, errors)
    dependencies = {}
    for key, row in candidates.items():
        deps = _predicate_refs(row.get('appliesIf', True), candidates, key, errors)
        declared = row.get('dependsOn', [])
        if _strings(declared):
            deps.update(declared)
        if row.get('classification') in AXIS_CLASSES:
            dependencies[key] = deps
            if any(dep not in candidates or candidates[dep].get('classification') not in AXIS_CLASSES for dep in deps):
                errors.append(f'{key}: dependsOn references an undeclared or non-axis candidate')
        equivalent = row.get('equivalentTo')
        if equivalent is not None:
            if not _text(equivalent) or equivalent not in candidates or equivalent == key:
                errors.append(f'{key}: invalid equivalentTo reference')
            else:
                _issue(report, 'OVERLAPPING_OR_REDUNDANT_AXES', 'Review equivalent axes; no dimension or requirement was removed',
                       dimension=key, values=[key, equivalent], refs=row.get('sourceRefs', []))
    ordered = []
    pending = dict(dependencies)
    while pending:
        ready = sorted(key for key, deps in pending.items() if deps <= set(ordered))
        if not ready:
            errors.append('axis dependency cycle or unresolved dependency: ' + ', '.join(sorted(pending)))
            break
        ordered.extend(ready)
        for key in ready:
            del pending[key]
    constraints = table.get('constraints', [])
    if not isinstance(constraints, list):
        errors.append('constraints must be an array')
        constraints = []
    seen = set()
    for constraint in constraints:
        if not isinstance(constraint, dict) or not _text(constraint.get('constraintId')):
            errors.append('constraint requires constraintId')
            continue
        ident = constraint['constraintId']
        if ident in seen:
            errors.append(f'duplicate constraintId: {ident}')
        seen.add(ident)
        if not _text(constraint.get('reason')) or not _strings(constraint.get('sourceRefs'), True):
            errors.append(f'{ident}: constraint needs reason/sourceRefs')
        if ('requires' in constraint) == ('excludes' in constraint):
            errors.append(f'{ident}: specify exactly one of requires/excludes')
        for key in ('when', 'requires', 'excludes'):
            if key in constraint:
                _predicate_refs(constraint[key], candidates, ident, errors)
    scenarios = table.get('scenarios')
    if not isinstance(scenarios, list) or not scenarios:
        errors.append('scenarios must be a nonempty array')
        scenarios = []
    scenario_map, stages = {}, {}
    for row in scenarios:
        if not isinstance(row, dict) or not _text(row.get('scenarioId')):
            continue
        ident = row['scenarioId']
        if ident in scenario_map:
            errors.append(f'duplicate scenarioId: {ident}')
        scenario_map[ident] = row
        if not _strings(row.get('sourceRefs'), True):
            errors.append(f'{ident}: scenario requires sourceRefs')
        for key in ('fixtureClasses', 'pathRefs'):
            if not _strings(row.get(key, [])):
                errors.append(f'{ident}.{key} must be a string array')
        context = row.get('context', {})
        if not isinstance(context, dict) or any(not _text(k) or not (v is None or isinstance(v, (str, bool, int, float)))
                                                 or isinstance(v, float) and not math.isfinite(v) for k, v in context.items()):
            errors.append(f'{ident}: context must contain scalar facts')
        domains = row.get('axisConstraints', {})
        if not isinstance(domains, dict):
            errors.append(f'{ident}: axisConstraints must be an object')
            domains = {}
        for key, values in domains.items():
            if (key not in dependencies or not _strings(values, True)
                    or not _strings(candidates[key].get('values')) or any(v not in candidates[key]['values'] for v in values)):
                errors.append(f'{ident}: invalid axisConstraints for {key}')
        stage_rows = row.get('stages', [])
        if not isinstance(stage_rows, list):
            errors.append(f'{ident}: stages must be an array')
            stage_rows = []
        stages[ident], history = {}, {}
        for stage in stage_rows:
            if not isinstance(stage, dict) or not _text(stage.get('stageId')) or not isinstance(stage.get('assignments'), list):
                errors.append(f'{ident}: stage requires stageId and assignments')
                continue
            stage_id = stage['stageId']
            if stage_id in stages[ident]:
                errors.append(f'{ident}: duplicate stageId {stage_id}')
            assignments = stages[ident][stage_id] = {}
            for assignment in stage['assignments']:
                if not isinstance(assignment, dict) or not _text(assignment.get('key')):
                    errors.append(f'{ident}/{stage_id}: invalid assignment')
                    continue
                key, value = assignment['key'], assignment.get('value')
                if (key not in candidates or not _text(value) or not _strings(candidates[key].get('values'))
                        or value not in candidates[key]['values']):
                    errors.append(f'{ident}/{stage_id}: undeclared assignment {key}={value}')
                    continue
                refs = assignment.get('sourceRefs')
                if not _strings(refs, True):
                    errors.append(f'{ident}/{stage_id}: assignment requires sourceRefs')
                    refs = []
                if key in assignments and assignments[key] != value:
                    _issue(report, 'TRUE_CONFLICT', f'{ident}/{stage_id}: incompatible simultaneous values for {key}',
                           ident, key, stage_id, [assignments[key], value], refs, blocking=True)
                assignments[key] = value
                history.setdefault(key, set()).add(value)
        for key, values in history.items():
            if len(values) > 1 and not any(issue['classification'] == 'TRUE_CONFLICT' and issue['scenarioId'] == ident
                                         and issue['dimension'] == key for issue in report['issues']):
                _issue(report, 'SEQUENTIAL_VALUE_CHANGE', 'Keep values in their execution stages', ident, key,
                       values=sorted(values), refs=row.get('sourceRefs', []))
    for row in baseline:
        if not isinstance(row, dict) or not _text(row.get('scenarioId')) or row['scenarioId'] not in scenario_map:
            continue
        current = scenario_map[row['scenarioId']]
        for key in ('expected', 'preconditions', 'acIds', 'steps', 'stages', 'context', 'axisConstraints'):
            if key in row and current.get(key) != row[key]:
                errors.append(f'{row["scenarioId"]}: baseline {key} changed; preserve the original scenario')
        for key in ('sourceRefs',) + REFS:
            old, new = row.get(key, []), current.get(key, [])
            if _strings(old) and _strings(new) and not set(old) <= set(new):
                errors.append(f'{row["scenarioId"]}: baseline {key} removed: {sorted(set(old) - set(new))}')
    missing = required['scenarioIds'] - set(scenario_map)
    if missing:
        errors.append(f'baseline/required scenarios missing: {sorted(missing)}')
    for key in REFS:
        mapped = {ref for row in scenarios if isinstance(row, dict) and _strings(row.get(key, [])) for ref in row.get(key, [])}
        if required[key] - mapped:
            errors.append(f'required {key} not mapped to scenarios: {sorted(required[key] - mapped)}')
    budget = table.get('budget', {})
    if not isinstance(budget, dict):
        errors.append('budget must be an object')
        budget = {}
    for key, default in (('maxInstances', 400), ('maxCandidates', 10000)):
        if type(budget.get(key, default)) is not int or budget.get(key, default) < 1:
            errors.append(f'budget.{key} must be a positive integer')
    return candidates, ordered, constraints, scenarios, stages, required, budget


def _instance(scenario, configuration, inactive, stages):
    identity = {'scenarioId': scenario['scenarioId'], 'configuration': configuration,
                'stageConfigurations': stages, 'stageOrder': list(stages),
                'fixtureClasses': sorted(set(scenario.get('fixtureClasses', []))),
                'pathRefs': list(scenario.get('pathRefs', []))}
    return {'instanceId': 'INS-' + hashlib.sha256(_canonical(identity).encode()).hexdigest()[:24],
            **identity, 'notApplicableAxes': sorted(inactive),
            **{key: sorted(set(scenario.get(key, []))) for key in ('sourceRefs',) + REFS}}


def compile_model(table, source_scenarios=None):
    report = {'status': 'BLOCKED', 'errors': [], 'issues': [], 'instances': [], 'cells': [],
              'counts': {'scenarios': 0, 'axes': 0, 'candidateCombinations': 0, 'legalCombinations': None,
                         'instances': 0, 'enumerationComplete': False},
              'coverage': {}, 'unselected': [], 'enumerationComplete': False}
    if not is_v2(table):
        report['errors'].append('schemaVersion must be 2')
        return report
    candidates, ordered, constraints, scenarios, stages, required, budget = _validate(table, source_scenarios, report)
    report['required'] = {key: sorted(values) for key, values in required.items()}
    report['counts'].update(scenarios=len(scenarios), axes=len(ordered))
    report['coverage'] = {'scenarios': _metric(required['scenarioIds'], []),
                          **{METRICS[key]: _metric(required[key], []) for key in REFS}}
    if report['errors']:
        return report
    max_candidates, max_instances = budget.get('maxCandidates', 10000), budget.get('maxInstances', 400)
    legal, complete, uncertain, examined, visited = [], True, False, 0, 0
    node_budget = max_candidates * (len(ordered) + 1)
    for scenario in scenarios:
        ident, start = scenario['scenarioId'], len(legal)
        context = scenario.get('context', {})
        pending = [(0, {}, [])]
        while pending:
            index, config, inactive = pending.pop()
            if visited >= node_budget or (index == len(ordered) and examined >= max_candidates):
                complete = False
                break
            visited += 1
            if index < len(ordered):
                key = ordered[index]
                axis = candidates[key]
                applies = _condition(axis.get('appliesIf', True), config, context, inactive)
                if applies is None:
                    uncertain = True
                    _issue(report, 'INSUFFICIENT_EVIDENCE', f'{ident}: unknown scope for {key}', ident, key,
                           refs=axis['sourceRefs'], blocking=True, configuration=config)
                elif applies is False:
                    _issue(report, 'OUT_OF_SCOPE', 'Omit inactive axis; do not substitute UNKNOWN or an arbitrary value',
                           ident, key, refs=axis['sourceRefs'], configuration=config)
                    pending.append((index + 1, config, inactive + [key]))
                else:
                    values = scenario.get('axisConstraints', {}).get(key, axis['values'])
                    pending.extend((index + 1, {**config, key: value}, inactive) for value in reversed(sorted(set(values))))
                continue
            examined += 1
            valid = True
            for constraint in constraints:
                when = _condition(constraint.get('when', True), config, context, inactive)
                if when is False:
                    continue
                kind = 'requires' if 'requires' in constraint else 'excludes'
                outcome = _condition(constraint[kind], config, context, inactive)
                if when is None or outcome is None:
                    uncertain = True
                    _issue(report, 'INSUFFICIENT_EVIDENCE', f'{ident}: unknown constraint {constraint["constraintId"]}',
                           ident, refs=constraint['sourceRefs'], blocking=True, configuration=config)
                    valid = False
                elif (kind == 'requires' and not outcome) or (kind == 'excludes' and outcome):
                    _issue(report, 'INVALID_COMBINATION', constraint['reason'], ident, refs=constraint['sourceRefs'],
                           configuration=config, constraintId=constraint['constraintId'])
                    valid = False
            if valid:
                for stage_id, assignments in stages[ident].items():
                    for key, value in assignments.items():
                        if key in inactive:
                            _issue(report, 'TRUE_CONFLICT',
                                   f'{ident}/{stage_id}: stage assigns inactive axis {key}',
                                   ident, key, stage_id, [value], scenario['sourceRefs'],
                                   blocking=True, configuration=config)
                            valid = False
                        elif key in config and config[key] != value:
                            _issue(report, 'TRUE_CONFLICT',
                                   f'{ident}/{stage_id}: stage {key}={value} conflicts with fixed instance input {config[key]}',
                                   ident, key, stage_id, [config[key], value], scenario['sourceRefs'],
                                   blocking=True, configuration=config)
                            valid = False
            if valid:
                legal.append(_instance(scenario, config, inactive, stages[ident]))
        if len(legal) == start:
            report['errors'].append(f'{ident}: no proven legal configuration; scenario coverage gap')
        elif len(legal) - start > 1:
            _issue(report, 'VALID_MULTI_CONFIG', 'Expand this scenario into distinct executable instances', ident,
                   refs=scenario['sourceRefs'], instanceIds=[item['instanceId'] for item in legal[start:]])
        if not complete:
            break
    if not complete:
        report['errors'].append('maxCandidates search budget exhausted; enumeration incomplete, legal total unknown')
    complete = complete and not uncertain
    representatives, remaining, seen = [], [], set()
    for item in legal:
        if item['scenarioId'] in seen:
            remaining.append(item)
        else:
            representatives.append(item)
            seen.add(item['scenarioId'])
    ranked = representatives + remaining
    selected, unselected = ranked[:max_instances], ranked[max_instances:]
    if unselected:
        report['errors'].append(f'maxInstances budget leaves {len(unselected)} legal instances uncovered')
    report['instances'], report['unselected'] = selected, unselected
    cells = {}
    for item in selected:
        key = _canonical(item['configuration'])
        cell = cells.setdefault(key, {'values': item['configuration'], 'status': 'covered',
                                      'scenarioIds': [], 'instanceIds': [], 'sourceRefs': []})
        for field, values in (('scenarioIds', [item['scenarioId']]), ('instanceIds', [item['instanceId']]),
                              ('sourceRefs', item['sourceRefs'])):
            cell[field] = sorted(set(cell[field]) | set(values))
    report['cells'] = list(cells.values())
    report['enumerationComplete'] = complete
    report['counts'].update(candidateCombinations=examined, legalCombinations=len(legal) if complete else None,
                            legalCombinationsLowerBound=len(legal), instances=len(selected), enumerationComplete=complete)
    selected_ids = {item['instanceId'] for item in selected}
    report['coverage']['scenarios'] = _metric(required['scenarioIds'], [item['scenarioId'] for item in selected])
    report['coverage']['combinations'] = {**_metric([item['instanceId'] for item in legal], selected_ids),
                                          'total': len(legal) if complete else None, 'knownTotal': len(legal),
                                          'strategy': 'exhaustive' if complete and not unselected else 'budgeted'}
    report['coverage']['instances'] = _metric(selected_ids, [])
    report['coverage']['axisValues'] = _metric(
        [_canonical([key, value]) for item in legal for key, value in item['configuration'].items()],
        [_canonical([key, value]) for item in selected for key, value in item['configuration'].items()])
    for ident in report['coverage']['scenarios']['missing']:
        report['errors'].append(f'{ident}: scenario has no selected instance')
    report['status'] = 'BLOCKED' if report['errors'] else 'PASSED'
    return report


def audit(table, cases, source_scenarios=None, execution_results=None):
    report = compile_model(table, source_scenarios)
    if 'required' not in report:
        return report
    errors, required = report['errors'], report['required']
    instances = {row['instanceId']: row for row in report['instances']}
    covered, case_ids, verified_cases = set(), set(), set()
    covered_refs = {key: set() for key in REFS}
    instance_refs = {ident: {key: set() for key in REFS} for ident in instances}
    if isinstance(cases, dict):
        cases = cases.get('cases')
    if not isinstance(cases, list):
        errors.append('cases must be an array')
        cases = []
    for case in cases:
        if not isinstance(case, dict) or not _text(case.get('caseId')):
            errors.append('case requires caseId')
            continue
        ident, before = case['caseId'], len(errors)
        if ident in case_ids:
            errors.append(f'duplicate caseId: {ident}')
        case_ids.add(ident)
        bindings, scenarios = case.get('instanceIds'), case.get('scenarioIds')
        if not _strings(bindings, True) or not _strings(scenarios, True):
            errors.append(f'{ident}: nonempty instanceIds and scenarioIds required')
            continue
        unknown = set(bindings) - set(instances)
        if unknown:
            errors.append(f'{ident}: unknown/unselected instanceIds {sorted(unknown)}')
        bound = [instances[key] for key in bindings if key in instances]
        if 'fixtures' in case and not isinstance(case['fixtures'], list):
            errors.append(f'{ident}: fixtures must be an array')
        if set(scenarios) != {row['scenarioId'] for row in bound}:
            errors.append(f'{ident}: scenarioIds do not match bound instances')
        for row in bound:
            for key in ('configuration', 'stageConfigurations', 'stageOrder', 'fixtureClasses', 'pathRefs'):
                if (key == 'configuration' or row[key] or key in case) and case.get(key) != row[key]:
                    errors.append(f'{ident}: {key} does not match {row["instanceId"]}')
        steps, assertions = case.get('steps'), case.get('assertions')
        step_ids = set()
        if not isinstance(steps, list) or not steps:
            errors.append(f'{ident}: missing steps')
        else:
            for step in steps:
                if not isinstance(step, dict) or not _text(step.get('id')) or not _text(step.get('action')):
                    errors.append(f'{ident}: invalid step')
                elif step['id'] in step_ids:
                    errors.append(f'{ident}: duplicate step id')
                else:
                    step_ids.add(step['id'])
        assertion_refs = {key: set() for key in REFS}
        if not isinstance(assertions, list) or not assertions:
            errors.append(f'{ident}: missing assertions')
        else:
            for assertion in assertions:
                if (not isinstance(assertion, dict) or not _text(assertion.get('stepId'))
                        or assertion['stepId'] not in step_ids or not _text(assertion.get('expected'))):
                    errors.append(f'{ident}: assertion must have expected text and a valid stepId')
                    continue
                for key in REFS:
                    refs = assertion.get(key, [])
                    if not _strings(refs):
                        errors.append(f'{ident}: assertion {key} must be a string array')
                    elif set(refs) - {ref for row in bound for ref in row[key]}:
                        errors.append(f'{ident}: assertion {key} not traced to bound instance')
                    else:
                        assertion_refs[key].update(refs)
        if len(errors) == before:
            covered.update(bindings)
            verified_cases.add(ident)
            for key in REFS:
                covered_refs[key].update(assertion_refs[key])
                for row in bound:
                    instance_refs[row['instanceId']][key].update(assertion_refs[key] & set(row[key]))
    for ident in list(covered):
        for key in REFS:
            missing = set(instances[ident][key]) - instance_refs[ident][key]
            if missing:
                errors.append(f'{ident}: instance {key} assertions missing: {sorted(missing)}')
                covered.discard(ident)
    for key in REFS:
        report['coverage'][METRICS[key]] = _metric(required[key], covered_refs[key])
    report['coverage']['scenarios'] = _metric(required['scenarioIds'], [instances[key]['scenarioId'] for key in covered])
    report['coverage']['instances'] = _metric(instances, covered)
    all_known = report['instances'] + report['unselected']
    report['coverage']['axisValues'] = _metric(
        [_canonical([key, value]) for row in all_known for key, value in row['configuration'].items()],
        [_canonical([key, value]) for ident in covered for key, value in instances[ident]['configuration'].items()])
    combination = report['coverage'].get('combinations', {})
    report['coverage']['combinations'] = {**combination, 'covered': len(covered),
                                          'missing': sorted({row['instanceId'] for row in all_known} - covered)}
    for name in ('scenarios', 'rules', 'states', 'transitions', 'assertions', 'instances'):
        missing = report['coverage'][name]['missing']
        if missing:
            errors.append(f'{name} coverage missing: {missing}')
    execution = {'executed': 0, 'passed': 0, 'failed': 0, 'blocked': 0, 'unknown': 0}
    if execution_results is not None:
        if not isinstance(execution_results, list):
            errors.append('execution_results must be an array')
        else:
            executed = set()
            for row in execution_results:
                if not isinstance(row, dict) or not _text(row.get('caseId')) or row['caseId'] not in verified_cases:
                    errors.append('execution result references an unknown or invalid case')
                    continue
                if row['caseId'] in executed:
                    errors.append(f'duplicate execution result: {row["caseId"]}')
                    continue
                executed.add(row['caseId'])
                status = str(row.get('status', '')).lower()
                status = {'pass': 'passed', 'fail': 'failed'}.get(status, status)
                execution[status if status in ('passed', 'failed', 'blocked') else 'unknown'] += 1
            execution['executed'] = len(executed)
    report['coverage']['execution'] = execution
    report['status'] = 'BLOCKED' if errors else 'PASSED'
    return report
