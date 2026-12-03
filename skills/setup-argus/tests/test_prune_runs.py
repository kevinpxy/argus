import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from prune_runs import prune_state_root


def set_old(path, hours_ago):
    ts = time.time() - hours_ago * 3600.0
    os.utime(path, (ts, ts))
    if path.is_dir():
        for root, dirs, files in os.walk(path, followlinks=False):
            for name in dirs + files:
                os.utime(Path(root) / name, (ts, ts))


class PruneRunsTests(unittest.TestCase):
    def test_dry_run_and_apply_preserve_valuable_and_recent_runs(self):
        with tempfile.TemporaryDirectory() as directory:
            state_dir = Path(directory)
            proj = state_dir / "projects" / "demo"
            runs = proj / "runs"
            sessions = proj / ".sessions"
            runs.mkdir(parents=True)
            sessions.mkdir(parents=True)

            # Project-level files must never be touched
            (proj / "mysql-private.json").write_text("{}")
            (proj / "bugs.csv").write_text("id\n")

            # 1. Old empty setup run -> prunable + bound session
            empty_old = runs / "empty-old"
            empty_old.mkdir()
            (empty_old / "argus-model.json").write_text("{}")
            (empty_old / "harness").mkdir()
            (empty_old / "harness" / "pkg.json").write_text("{}")
            set_old(empty_old, 48)
            s_old = sessions / "aaa.json"
            s_old.write_text(json.dumps({"schemaVersion": 1, "runId": "empty-old"}))
            s_old_lock = sessions / "aaa.lock"
            s_old_lock.write_text("")
            set_old(s_old, 48)
            set_old(s_old_lock, 48)

            # 2. Recent empty setup run -> kept (within 24h)
            empty_recent = runs / "empty-recent"
            empty_recent.mkdir()
            (empty_recent / "argus-model.json").write_text("{}")

            # 3. Old run with cases/ -> kept
            with_cases = runs / "with-cases"
            (with_cases / "cases").mkdir(parents=True)
            (with_cases / "cases" / "cases.json").write_text("[]")
            (with_cases / "manifest.json").write_text(json.dumps({"state": "design_completed"}))
            set_old(with_cases, 100)

            # 4. Old run awaiting review -> kept
            awaiting = runs / "awaiting-review"
            awaiting.mkdir()
            (awaiting / "manifest.json").write_text(json.dumps({"state": "awaiting_case_review"}))
            set_old(awaiting, 100)

            # 5. Old aborted empty run -> prunable
            aborted = runs / "aborted-empty"
            aborted.mkdir()
            (aborted / "manifest.json").write_text(json.dumps({"state": "aborted"}))
            set_old(aborted, 48)

            # 6. Orphaned session pointing to nonexistent run -> prunable
            orphan = sessions / "bbb.json"
            orphan.write_text(json.dumps({"schemaVersion": 1, "runId": "missing-run"}))
            set_old(orphan, 48)

            # Dry-run first
            dry = prune_state_root(state_dir=state_dir, older_than_hours=24.0, apply=False)
            self.assertEqual(dry["mode"], "dry-run")
            self.assertEqual(dry["totalPrunedRuns"], 2)
            self.assertEqual(dry["totalPrunedSessions"], 2)
            self.assertGreater(dry["totalBytesReclaimable"], 0)
            self.assertEqual(dry["totalBytesFreed"], 0)
            self.assertTrue(empty_old.exists())
            self.assertTrue(s_old.exists())

            # Apply
            applied = prune_state_root(state_dir=state_dir, older_than_hours=24.0, apply=True)
            self.assertEqual(applied["mode"], "apply")
            self.assertEqual(applied["totalPrunedRuns"], 2)
            self.assertEqual(applied["totalPrunedSessions"], 2)
            self.assertGreater(applied["totalBytesFreed"], 0)

            self.assertFalse(empty_old.exists())
            self.assertFalse(aborted.exists())
            self.assertFalse(s_old.exists())
            self.assertFalse(s_old_lock.exists())
            self.assertFalse(orphan.exists())

            self.assertTrue(empty_recent.exists())
            self.assertTrue(with_cases.exists())
            self.assertTrue(awaiting.exists())
            self.assertTrue((proj / "mysql-private.json").exists())
            self.assertTrue((proj / "bugs.csv").exists())

            # Idempotent second run
            second = prune_state_root(state_dir=state_dir, older_than_hours=24.0, apply=True)
            self.assertEqual(second["totalPrunedRuns"], 0)
            self.assertEqual(second["totalPrunedSessions"], 0)

    def test_symlinks_are_skipped(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state_dir = root / "state"
            target = root / "outside"
            target.mkdir()
            (target / "keep.txt").write_text("important")

            runs = state_dir / "projects" / "demo" / "runs"
            runs.mkdir(parents=True)
            (runs / "linked-run").symlink_to(target)

            res = prune_state_root(state_dir=state_dir, older_than_hours=0.0, apply=True)
            self.assertEqual(res["totalPrunedRuns"], 0)
            self.assertTrue((target / "keep.txt").exists())

    def test_empty_project_shell_is_pruned_while_configured_project_is_kept(self):
        with tempfile.TemporaryDirectory() as directory:
            state_dir = Path(directory)
            empty_proj = state_dir / "projects" / "empty-shell"
            (empty_proj / "runs" / "setup-only").mkdir(parents=True)
            (empty_proj / "runs" / "setup-only" / "argus-model.json").write_text("{}")
            (empty_proj / ".project-id").write_text("empty-shell")
            set_old(empty_proj, 48)

            configured_proj = state_dir / "projects" / "configured-empty"
            (configured_proj / "runs").mkdir(parents=True)
            (configured_proj / ".project-id").write_text("configured-empty")
            (configured_proj / "mysql-private.json").write_text("{}")
            set_old(configured_proj, 48)

            dry = prune_state_root(state_dir=state_dir, older_than_hours=24.0, apply=False)
            self.assertEqual(dry["totalPrunedProjects"], 1)
            self.assertFalse((empty_proj / ".prune.lock").exists())

            applied = prune_state_root(state_dir=state_dir, older_than_hours=24.0, apply=True)
            self.assertEqual(applied["totalPrunedProjects"], 1)
            self.assertFalse(empty_proj.exists())
            self.assertTrue(configured_proj.exists())


if __name__ == "__main__":
    unittest.main()
