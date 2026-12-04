"""Shared structural checks; semantic sufficiency still needs source review."""
from pathlib import Path
import re
import sys

from common import run_layout, safe_path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'prd-to-cases/scripts'))
from cases_tool import (RENDERERS, _norm as norm_text, deliverable_name, lint, review_matches, source_digest,  # noqa: E402
                        summary, vague_expected, verify_survey)

CASES = 'cases/cases.json'
IMPORT_BASELINE = 'cases/import-baseline.json'
DB_CHECKS = 'cases/db-checks.json'
DB_REVIEW = 'cases/db-review.json'


DEFENSIVE_EXPECTATION_RE = re.compile(
    r'(?:^|[；;。\n])\s*(?:待确认|待澄清|待定|未决)\s*[：:]'
    r'|(?:待确认|暂不确定|争议未决)[^「」"\n]{0,16}(?:前不|暂不|不作|只核对|不采用|不生成)'
    r'|确认前(?:不|暂不|仅|只)(?:采用|生成|假定|作为|给出|确定|核对|观察)'
    r'|不以.{1,40}(?:作|做)?为?(?:通过|验收|判定)条件'
    r'|不采用(?:唯一|单一)\S{0,8}(?:预期|结论|口径|规则|策略|方案)'
    r'|(?:暂不|尚未)(?:作为|采用)(?:唯一|最终)?(?:预期|结论|判定)'
    r'|只(?:核对|观察|验证).{1,30}[，,;；]?\s*不(?:编造|假定|采用|指定)'
    r'|(?:仅验证|只验证)能?(?:到达|进入)(?:该|此)?(?:冲突|待确认)'
    r'|不编造(?:预期|结果|结论|规则)'
)


def defensive_expectation_match(text):
    """Return matched defensive meta-disclaimer if an expected outcome refuses to assert."""
    match = DEFENSIVE_EXPECTATION_RE.search(str(text or ''))
    return match.group() if match else None


def validate_steps(steps, assertions):
    if not isinstance(steps, list) or not steps:
        raise ValueError('missing steps')
    ids = set()
    for step in steps:
        if (not isinstance(step, dict) or not isinstance(step.get('id'), str)
                or not step['id'].strip() or step['id'] in ids
                or not isinstance(step.get('action'), str) or not step['action'].strip()):
            raise ValueError('invalid or duplicate step')
        ids.add(step['id'])
        if step.get('kind', 'action') not in ('action', 'setup', 'cleanup'):
            raise ValueError('invalid step kind: ' + step['id'])
    if not isinstance(assertions, list) or not assertions:
        raise ValueError('missing assertions')
    bound = set()
    for assertion in assertions:
        if (not isinstance(assertion, dict) or not isinstance(assertion.get('stepId'), str)
                or assertion['stepId'] not in ids
                or not isinstance(assertion.get('expected'), str) or not assertion['expected'].strip()):
            raise ValueError('missing or unbound assertions')
        bound.add(assertion['stepId'])
    for step in steps:
        if step['id'] not in bound:
            reason = step.get('assertionExemption')
            if (step.get('kind', 'action') == 'action'
                    or not isinstance(reason, str) or not reason.strip()):
                raise ValueError(step['id'] + ': missing assertion or explained setup/cleanup exemption')


def load_cases_file(path, label=CASES):
    """Parse and lint a cases.json file at a specific path."""
    import json
    doc = json.loads(Path(path).read_text(encoding='utf-8'))
    if not isinstance(doc, dict):
        raise ValueError(label + ' 必须是 prd-to-cases 的用例文档对象')
    errors, _ = lint(doc)
    if errors:
        raise ValueError(label + ' 未通过 lint：' + '; '.join(errors[:5]))
    return doc


def load_cases(run_dir):
    """Parse the reviewed cases.json at the boundary; everything downstream trusts the result."""
    return load_cases_file(Path(run_dir) / CASES, CASES)


def render_review_artifact(run_dir, doc):
    """Render the review deliverable matching the run's frozen caseFormat."""
    fmt = case_format(run_dir)
    rel = 'cases/' + deliverable_name(doc, fmt)
    target = safe_path(Path(run_dir), rel)
    target.parent.mkdir(parents=True, exist_ok=True)
    RENDERERS[fmt](doc, target)
    return rel


def require_judgeable(doc):
    """派发评审与记录修订时核对预期措辞；已审批用例的下游读取只走 load_cases。"""
    errors = vague_expected(doc)
    if errors:
        raise ValueError(CASES + ' 预期无法直判：' + '; '.join(errors[:5]))


def case_format(run_dir):
    """评审文件格式取 run 冻结配置的 caseFormat，旧 run 缺省 xlsx。"""
    import json
    path = run_layout.path(run_dir, 'config')
    if not path.is_file():
        return 'xlsx'
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return 'xlsx'
    config = raw.get('config') if isinstance(raw, dict) else None
    fmt = config.get('caseFormat', 'xlsx') if isinstance(config, dict) else 'xlsx'
    return fmt if fmt in RENDERERS else 'xlsx'


def review_artifacts(run_dir, doc):
    """The two files frozen for review and approval: cases.json and the rendered review deliverable."""
    return [CASES, 'cases/' + deliverable_name(doc, case_format(run_dir))]


def review_artifact_matches(run_dir, doc):
    fmt = case_format(run_dir)
    rel = 'cases/' + deliverable_name(doc, fmt)
    try:
        path = safe_path(Path(run_dir), rel)
    except ValueError:
        return False
    return review_matches(path, doc, fmt)


def execution_cases(doc):
    """Runner-facing shape: numbered steps, every expected outcome checked after the last step."""
    result = []
    for case in doc['cases']:
        steps = [{'id': f'S{i}', 'action': text} for i, text in enumerate(case['steps'], 1)]
        item = {
            'caseId': case['id'], 'title': case['title'], 'group': case['group'],
            'priority': case['priority'], 'suite': case.get('suite', 'ui'),
            'ruleIds': case['rules'], 'fixtures': case['preconditions'], 'steps': steps,
            'assertions': [{'stepId': steps[-1]['id'], 'expected': text} for text in case['expected']],
        }
        if case.get('actors'):
            item['actors'] = [{'alias': a['alias'], 'role': a['role'],
                               **({'tenant': a['tenant']} if a.get('tenant') else {})}
                              for a in case['actors']]
        result.append(item)
    return result
