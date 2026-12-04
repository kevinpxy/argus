#!/usr/bin/env python3
"""按 lessons.md 流程一次跑完 Skill 改动的全部检查：文档门禁、标识保留、五组 unittest、改动技能的 pytest。

用法：python3 -B .agents/skills/skill-review/scripts/review.py [--base 提交，默认 HEAD]
退出码：0 = 全部通过，1 = 有失败项。
"""
import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
UNITTEST_DIRS = (
    'skills/setup-argus/tests',
    'skills/argus/tests',
    'skills/bug-reporter/tests',
    'skills/formal-verification/tests',
    'scripts',
)
ENV = {**os.environ, 'GIT_CONFIG_GLOBAL': '/dev/null', 'PYTHONDONTWRITEBYTECODE': '1'}


def _git(root, *args):
    return subprocess.run(['git', '-C', str(root), '-c', 'core.quotepath=false', *args],
                          capture_output=True, text=True, env=ENV).stdout


def changed_skills(root, base):
    """相对 base 有改动（含未跟踪文件）的技能目录路径（如 skills/argus、.agents/skills/skill-review）。"""
    paths = (_git(root, 'diff', '--name-only', base, '--', 'skills', '.agents/skills')
             + _git(root, 'ls-files', '--others', '--exclude-standard', '--', 'skills', '.agents/skills')).split()
    found = set()
    for p in paths:
        parts = p.split('/')
        if parts[0] == 'skills' and len(parts) >= 3:
            found.add(f'skills/{parts[1]}')
        elif parts[:2] == ['.agents', 'skills'] and len(parts) >= 4:
            found.add(f'.agents/skills/{parts[2]}')
    return sorted(found)


def changed_skill_docs(root, base):
    """相对 base 有改动的 Skill Markdown 文档列表。"""
    paths = (_git(root, 'diff', '--name-only', base, '--', 'skills/**/*.md', '.agents/skills/**/*.md')
             + _git(root, 'ls-files', '--others', '--exclude-standard', '--', 'skills/**/*.md', '.agents/skills/**/*.md')).split()
    return sorted(set(paths))


def steps(root, base):
    py = [sys.executable, '-B']
    yield '文档门禁', py + ['scripts/check_skill_docs.py', str(root), '--base', base], True
    yield '标识保留', py + ['scripts/check_kept_terms.py', str(root), base], True
    for d in UNITTEST_DIRS:
        yield f'unittest {d}', py + ['-m', 'unittest', 'discover', '-s', d, '-p', 'test_*.py'], False
    pytest = shutil.which('pytest')
    for skill_dir in changed_skills(root, base):
        tests = f'{skill_dir}/tests'
        if (root / tests).is_dir() and tests not in UNITTEST_DIRS:
            yield f'pytest {tests}', ([pytest, '-q', '-p', 'no:cacheprovider', tests] if pytest
                                      else py + ['-c', 'raise SystemExit("未找到 pytest")']), False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--base', default='HEAD', help='对比基线；审整条分支时传 git merge-base HEAD main 的结果')
    args = parser.parse_args(argv)
    failed = []
    for name, cmd, show in steps(ROOT, args.base):
        result = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, env=ENV)
        output = (result.stdout + result.stderr).strip()
        print(f"{'PASS' if result.returncode == 0 else 'FAIL'}  {name}")
        if show or result.returncode:
            print('\n'.join('    ' + line for line in output.splitlines()[-40:]))
        if result.returncode:
            failed.append(name)
    for cache in ROOT.rglob('__pycache__'):
        if '.git' not in cache.parts:
            shutil.rmtree(cache, ignore_errors=True)
    if not failed and changed_skill_docs(ROOT, args.base):
        print('NEXT  已改动 Skill 文档，须派全新只读子 Agent 按 lessons.md 完成第 2 步原则审查并输出第 3 步四栏汇报')
    print('ALL PASSED' if not failed else f"FAILED：{'、'.join(failed)}")
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
