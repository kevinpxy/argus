import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import review  # noqa: E402


def _git(root, *args):
    subprocess.run(['git', '-C', str(root), '-c', 'user.name=t', '-c', 'user.email=t@t', *args],
                   check=True, capture_output=True, env=review.ENV)


def test_changed_skills_covers_modified_and_untracked_files(tmp_path):
    for rel in ('skills/a/SKILL.md', 'skills/b/SKILL.md', 'README.md'):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text('v1', encoding='utf-8')
    _git(tmp_path, 'init', '-q')
    _git(tmp_path, 'add', '.')
    _git(tmp_path, 'commit', '-qm', 'init')
    assert review.changed_skills(tmp_path, 'HEAD') == []
    (tmp_path / 'skills/a/SKILL.md').write_text('v2', encoding='utf-8')
    (tmp_path / 'skills/c/tests').mkdir(parents=True)
    (tmp_path / 'skills/c/tests/test_x.py').write_text('', encoding='utf-8')
    (tmp_path / '.agents/skills/skill-review').mkdir(parents=True)
    (tmp_path / '.agents/skills/skill-review/SKILL.md').write_text('v1', encoding='utf-8')
    (tmp_path / 'README.md').write_text('v2', encoding='utf-8')
    assert review.changed_skills(tmp_path, 'HEAD') == [
        '.agents/skills/skill-review',
        'skills/a',
        'skills/c',
    ]


def test_changed_skill_tests_run_with_pytest_and_fixed_groups_with_unittest(monkeypatch):
    monkeypatch.setattr(
        review,
        'changed_skills',
        lambda root, base: ['skills/prd-to-cases', 'skills/argus', '.agents/skills/skill-review'],
    )
    names = [name for name, _, _ in review.steps(review.ROOT, 'HEAD')]
    assert names[:2] == ['文档门禁', '标识保留']
    assert 'pytest skills/prd-to-cases/tests' in names
    assert 'pytest .agents/skills/skill-review/tests' in names
    assert 'pytest skills/argus/tests' not in names
    assert sum(n.startswith('unittest ') for n in names) == len(review.UNITTEST_DIRS)
