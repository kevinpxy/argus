import tempfile
import unittest
from pathlib import Path

from check_skill_docs import check

GOOD_SKILL = "---\nname: demo\ndescription: Does a thing. Use when someone wants it.\n---\n\n# Demo\n\n## 1. 步骤\n"


def make_repo(files):
    root = Path(tempfile.mkdtemp())
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


class CheckSkillDocsTest(unittest.TestCase):
    def test_clean_repo_passes(self):
        root = make_repo({"skills/demo/SKILL.md": GOOD_SKILL + "见 [规则](references/a.md#规则)。\n",
                          "skills/demo/references/a.md": "# A\n\n## 规则\n"})
        self.assertEqual(check(root)[0], [])

    def test_broken_anchor_in_markdown_and_python(self):
        root = make_repo({"skills/demo/SKILL.md": GOOD_SKILL + "见 [规则](references/a.md#不存在)。\n",
                          "skills/demo/references/a.md": "# A\n",
                          "skills/demo/scripts/x.py": 'GUIDE = "skills/demo/references/a.md#旧锚点"\n'})
        errors = check(root)[0]
        self.assertTrue(any("SKILL.md" in e and "不存在" in e for e in errors))
        self.assertTrue(any("x.py" in e and "旧锚点" in e for e in errors))

    def test_description_without_trigger_fails(self):
        root = make_repo({"skills/demo/SKILL.md": GOOD_SKILL.replace(" Use when someone wants it.", "")})
        self.assertTrue(any("触发句" in e for e in check(root)[0]))

    def test_upfront_read_fails_but_step_local_read_passes(self):
        upfront = GOOD_SKILL.replace("# Demo\n", "# Demo\n\n先读 [A](references/a.md)。\n")
        in_step = GOOD_SKILL + "先读 [A](references/a.md)，照着写。\n"
        ref = {"skills/demo/references/a.md": "# A\n"}
        self.assertTrue(any("先读" in e for e in check(make_repo({"skills/demo/SKILL.md": upfront, **ref}))[0]))
        self.assertEqual(check(make_repo({"skills/demo/SKILL.md": in_step, **ref}))[0], [])

    def test_negations_are_counted_not_blocking(self):
        root = make_repo({"skills/demo/SKILL.md": GOOD_SKILL + "凭据不得进入聊天。工具不可用时降级。\n"})
        errors, negations = check(root)
        self.assertEqual(errors, [])
        self.assertEqual(negations, [(1, "skills/demo/SKILL.md")])


if __name__ == "__main__":
    unittest.main()
