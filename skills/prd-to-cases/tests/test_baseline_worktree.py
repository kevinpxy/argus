import importlib.util
import subprocess
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "baseline_worktree", Path(__file__).resolve().parents[1] / "scripts/baseline_worktree.py")
worktree = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worktree)


def git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)


class BaselineWorktreeTest(unittest.TestCase):
    def test_adds_once_and_rejects_a_different_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            git(repo, "init")
            git(repo, "config", "user.email", "t@example.com")
            git(repo, "config", "user.name", "t")
            (repo / "A.java").write_text("class A {}\n", encoding="utf-8")
            git(repo, "add", "A.java")
            git(repo, "commit", "-m", "base")
            sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
            dest = root / "baseline"
            first = worktree.add(repo, sha, dest, "main")
            second = worktree.add(repo, sha, dest, "main")
            self.assertTrue(first["created"])
            self.assertFalse(second["created"])
            self.assertEqual((dest / "A.java").read_text(encoding="utf-8"), "class A {}\n")
            (repo / "A.java").write_text("class A { int x; }\n", encoding="utf-8")
            git(repo, "commit", "-am", "next")
            other = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
            with self.assertRaises(ValueError):
                worktree.add(repo, other, dest, "main")

    def test_explores_main_from_a_development_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            git(repo, "init", "-b", "main")
            git(repo, "config", "user.email", "t@example.com")
            git(repo, "config", "user.name", "t")
            (repo / "A.java").write_text("class A {}\n", encoding="utf-8")
            git(repo, "add", "A.java")
            git(repo, "commit", "-m", "base")
            git(repo, "checkout", "-b", "dev")
            (repo / "DevelopmentOnly.java").write_text("class DevelopmentOnly {}\n", encoding="utf-8")
            git(repo, "add", "DevelopmentOnly.java")
            git(repo, "commit", "-m", "dev only")
            resolved = worktree.resolve_baseline(repo)
            self.assertEqual(resolved["ref"], "main")
            self.assertFalse(resolved["explicit"])
            self.assertEqual(len(resolved["sha"]), 40)
            explicit = worktree.resolve_baseline(repo, "main")
            self.assertTrue(explicit["explicit"])
            self.assertEqual(explicit["sha"], resolved["sha"])
            dest = root / "baseline"
            worktree.add(repo, resolved["sha"], dest, resolved["ref"])
            self.assertTrue((dest / "A.java").is_file())
            self.assertFalse((dest / "DevelopmentOnly.java").exists())
            with self.assertRaisesRegex(ValueError, "source baseline must be"):
                worktree.resolve_baseline(repo, "dev")
            git(repo, "tag", "main")
            git(repo, "branch", "-D", "main")
            with self.assertRaises(ValueError):
                worktree.resolve_baseline(repo)

    def test_shared_root_reuses_one_worktree_via_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            git(repo, "init", "-b", "main")
            git(repo, "config", "user.email", "t@example.com")
            git(repo, "config", "user.name", "t")
            (repo / "A.java").write_text("class A {}\n", encoding="utf-8")
            git(repo, "add", "A.java")
            git(repo, "commit", "-m", "base")
            sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
            shared = root / "baselines"
            d1 = root / "runs/r1/baseline"
            d2 = root / "runs/r2/baseline"
            r1 = worktree.add(repo, sha, d1, "main", shared_root=shared)
            r2 = worktree.add(repo, sha, d2, "main", shared_root=shared)
            self.assertTrue(r1["created"] and r1["shared"])
            self.assertFalse(r2["created"])
            self.assertTrue(r2["shared"])
            self.assertTrue(d1.is_symlink() and d2.is_symlink())
            self.assertEqual(d1.resolve(), d2.resolve())
            self.assertEqual((d2 / "A.java").read_text(encoding="utf-8"), "class A {}\n")


if __name__ == "__main__":
    unittest.main()
