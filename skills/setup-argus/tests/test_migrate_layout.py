import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = str(Path(__file__).resolve().parents[1] / "scripts" / "migrate_layout.py")


def run(project_dir, *extra):
    result = subprocess.run([sys.executable, SCRIPT, str(project_dir), *extra], capture_output=True, text=True)
    return json.loads(result.stdout)


def make_run(project_dir, run_id, feature=None, reused_from=None):
    run_dir = project_dir / "runs" / run_id
    (run_dir / "cases").mkdir(parents=True)
    if feature:
        (run_dir / "cases" / "cases.json").write_text(json.dumps({"feature": feature}))
    (run_dir / "manifest.json").write_text(json.dumps({"source": {"reusedFrom": reused_from}}))
    return run_dir


class MigrateLayoutTests(unittest.TestCase):
    def test_moves_flat_runs_into_suites_keeping_reuse_chains_together(self):
        with tempfile.TemporaryDirectory() as directory:
            project_dir = Path(directory) / "app"
            make_run(project_dir, "a", "登录")
            make_run(project_dir, "b", "登录 v2", reused_from="a")
            make_run(project_dir, "c")
            (project_dir / "deliverables").mkdir()

            preview = run(project_dir)
            self.assertEqual(preview["status"], "PLAN")
            self.assertEqual({m["runId"]: m["suite"] for m in preview["moves"]}, {"a": "登录", "b": "登录", "c": "未归类"})
            self.assertTrue((project_dir / "runs" / "a").is_dir())

            report = run(project_dir, "--apply")
            self.assertEqual(report["status"], "MIGRATED")
            self.assertEqual(sorted(p.name for p in (project_dir / "suites" / "登录" / "runs").iterdir()), ["a", "b"])
            self.assertTrue((project_dir / "suites" / "未归类" / "runs" / "c").is_dir())
            self.assertFalse((project_dir / "runs").exists())
            self.assertEqual(report["strayEntries"], ["deliverables"])
            self.assertEqual(run(project_dir, "--apply")["moves"], [])


if __name__ == "__main__":
    unittest.main()
