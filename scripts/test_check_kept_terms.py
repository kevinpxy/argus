import subprocess
import tempfile
import unittest
from pathlib import Path

from check_kept_terms import missing_terms


def git(root, *args):
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                   check=True, capture_output=True)


class CheckKeptTermsTest(unittest.TestCase):
    def test_lists_only_terms_gone_from_the_whole_repo(self):
        root = Path(tempfile.mkdtemp())
        doc = root / "skills/demo/references/a.md"
        doc.parent.mkdir(parents=True)
        doc.write_text("写入 `alpha_field` 和 `beta_field`。\n", encoding="utf-8")
        (root / "skills/demo/scripts").mkdir()
        (root / "skills/demo/scripts/x.py").write_text('KEYS = {"beta_field"}\n', encoding="utf-8")
        git(root, "init", "-q")
        git(root, "add", "-A")
        git(root, "commit", "-qm", "base")
        doc.write_text("字段以脚本为准。\n", encoding="utf-8")
        self.assertEqual(missing_terms(root), {"skills/demo/references/a.md": ["alpha_field"]})


if __name__ == "__main__":
    unittest.main()
