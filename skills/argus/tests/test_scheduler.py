import concurrent.futures
import json
from pathlib import Path
import sys
import tempfile
import subprocess
from unittest.mock import patch
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import scheduler
from scheduler import Queue, performance, validate


def task(tid, platform='web', kind='generation', **extra):
    extra.setdefault('outputs', [tid + '.py'] if kind == 'generation' else [])
    return dict(taskId=tid, platform=platform, kind=kind, taskType='script' if kind == 'generation' else 'test', **extra)


class SchedulerTests(unittest.TestCase):
    def test_unset_limits_dispatch_all_tasks_up_to_default_cap(self):
        rows = lambda n: {"slices": [{"name": str(i), "output": f"s/{i}/content.json"} for i in range(n)]}
        self.assertEqual(scheduler.design_plan(rows(9), "r")["generationConcurrency"], 9)
        self.assertEqual(scheduler.design_plan(rows(15), "r")["generationConcurrency"],
                         scheduler.DEFAULT_DESIGN_CONCURRENCY)

    def test_finish_separates_worker_time_from_batch_wait(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan = scheduler.design_plan({"tasks": [{"name": "A", "output": "A/cases.json", "outputFiles": ["cases.json"]}]}, "r", 1)
            path = root / "plan.json"
            path.write_text(json.dumps(plan))
            queue = Queue(path, root / "state.json", root / "leases.json")
            claim = queue.operate("claim", worker="w")
            (root / "A").mkdir()
            (root / "A/cases.json").write_text("[]")
            (root / "A/result.json").write_text("{}")
            written = (root / "A/cases.json").stat().st_mtime
            done = queue.operate("finish", task_id=claim["taskId"], token=claim["token"], outcome="completed",
                                 stopped=True, evidence=str(root / "A/result.json"), now=written + 30)
            usage = done["usage"]
            self.assertAlmostEqual(usage["agentIdleSeconds"], 30, delta=0.01)
            self.assertAlmostEqual(usage["workerSeconds"] + usage["agentIdleSeconds"], written + 30 - claim["startedAt"], delta=0.01)

    def test_review_queue_refills_before_slowest_slice_finishes(self):
        source = {"slices": [{"name": str(i), "output": f"slices/{i}/content.json"}
                             for i in range(3)]}
        plan = scheduler.design_plan(source, "review", 2)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "plan.json"
            plan.update(timingRun=str(root), timingStage="presentation")
            (root / "manifest.json").write_text('{}')
            path.write_text(json.dumps(plan))
            queue = Queue(path, root / "state.json", root / "leases.json")
            first = queue.operate("claim", worker="a")
            second = queue.operate("claim", worker="b")
            self.assertIsNone(queue.operate("claim", worker="c"))
            queue.operate("finish", task_id=first["taskId"], token=first["token"],
                          outcome="completed", stopped=True, evidence="receipt")
            third = queue.operate("claim", worker="a")
            self.assertIsNotNone(third)
            slot = json.loads((root / "manifest.json").read_text())["timing"]["presentation"]
            self.assertIn("queueStateRef", slot)
            self.assertNotIn("endedAt", slot)
            self.assertNotEqual(third["taskId"], second["taskId"])
            self.assertEqual(queue.operate("status")["tasks"][second["taskId"]]["status"], "running")

    def test_exploration_uses_dynamic_limits_and_refills_ready_tasks(self):
        source = {"tasks": [{"taskId": f"E{i}", "attempt": 1, "objectIds": [f"O{i}"],
                             "dependsOn": ["E0"] if i == 5 else []}
                            for i in range(6)]}
        plan = scheduler.design_plan(source, "explore", host_slots=5, budget_concurrency=4)
        self.assertEqual(plan["generationConcurrency"], 4)
        self.assertEqual(plan["tasks"][0]["taskType"], "impact-exploration")
        self.assertEqual(plan["tasks"][0]["outputs"], ["E0/1.json"])
        self.assertEqual(scheduler.design_plan(source, "explore", host_slots=2,
                                             budget_concurrency=6)["generationConcurrency"], 2)
        path = self.root / "explore.json"
        path.write_text(json.dumps(plan))
        queue = Queue(path, self.root / "state.json", self.leases)
        claims = [queue.operate("claim", worker=f"W{i}") for i in range(4)]
        self.assertTrue(all(claims))
        self.assertNotIn("E5", {claim["taskId"] for claim in claims})
        self.assertIsNone(queue.operate("claim", worker="extra"))
        first = claims[0]
        self.finish(queue, first)
        self.assertIsNotNone(queue.operate("claim", worker=first["worker"]))
        self.assertEqual(sum(row["status"] == "running"
                             for row in queue.operate("status")["tasks"].values()), 4)
        for limit in (0, -1, True):
            with self.assertRaises(ValueError):
                scheduler.design_plan(source, "explore", host_slots=limit)

    def test_source_extraction_prepare_preserves_packet_and_real_input_timing(self):
        (self.root / "manifest.json").write_text(json.dumps({
            'timing': {'input': {'startedAt': '2026-11-12T00:00:00+00:00'}}}))
        source = self.root / "source-plan.json"
        source.write_text(json.dumps({"tasks": [
            {"taskId": f"S{i}", "blockIds": [f"B{i}"], "dependsOn": [],
             "packet": f"packets/S{i}.json", "result": f"results/S{i}.json"}
            for i in range(5)]}))
        plan_path = self.root / "queue.json"
        result = subprocess.run([sys.executable, '-B', str(Path(scheduler.__file__)),
                                 str(plan_path), str(self.root / "state.json"), "prepare",
                                 "--leases", str(self.leases), "--source", str(source),
                                 "--run-id", "r", "--host-slots", "5", "--budget-concurrency", "3"],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        plan = json.loads(plan_path.read_text())
        self.assertEqual(plan['generationConcurrency'], 3)
        self.assertEqual(plan['timingStage'], 'input')
        self.assertEqual(plan['tasks'][0]['outputs'], ['results/S0.json'])
        self.assertEqual(plan['tasks'][0]['inputs'], ['packets/S0.json'])
        self.assertEqual(plan['tasks'][0]['taskType'], 'source-extraction')
        queue = Queue(plan_path, self.root / 'state.json', self.leases)
        claim = queue.operate('claim', worker='source-worker')
        self.finish(queue, claim)
        timing = json.loads((self.root / 'manifest.json').read_text())['timing']['input']
        self.assertEqual(timing['startedAt'], '2026-11-12T00:00:00+00:00')
        self.assertNotIn('endedAt', timing)
        self.assertIn(str(plan_path.resolve()), timing['queues'])

    def test_timing_keeps_failed_attempt_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = {"slices": [{"name": "one", "output": "one.json"}]}
            plan = scheduler.design_plan(source, "run", 1)
            plan.update(timingRun=str(root), timingStage="generation")
            (root / "manifest.json").write_text('{}')
            path = root / "plan.json"
            path.write_text(json.dumps(plan))
            queue = Queue(path, root / "state.json", root / "leases.json")
            first = queue.operate("claim", worker="a", now=100.1234567)
            queue.operate("finish", task_id="one", token=first["token"], outcome="failed",
                          stopped=True, evidence="failure", now=101)
            queue.operate("retry", task_id="one", token=first["token"], now=102)
            second = queue.operate("claim", worker="a", now=103)
            queue.operate("finish", task_id="one", token=second["token"], outcome="completed",
                          stopped=True, evidence="success", now=104.1234567)
            from datetime import datetime
            slot = json.loads((root / "manifest.json").read_text())["timing"]["generation"]
            self.assertAlmostEqual(datetime.fromisoformat(slot["startedAt"]).timestamp(), 100.1234567, places=6)
            self.assertAlmostEqual(datetime.fromisoformat(slot["endedAt"]).timestamp(), 104.1234567, places=6)
            from timing import gaps, summary
            manifest = json.loads((root / 'manifest.json').read_text())
            self.assertEqual(gaps(root, manifest)[0], [])
            timing = next(row for row in summary(root, manifest)['stages'] if row['stage'] == 'generation')
            self.assertEqual(timing['status'], 'measured')
            self.assertEqual(timing['tasks'], 1)
            self.assertEqual(timing['attempts'], 2)
            self.assertEqual(timing['retries'], 1)
            self.assertEqual(timing['failures'], 1)
            self.assertGreater(timing['observedMs'], 0)

    def test_timing_keeps_stamped_start_and_every_queue_round(self):
        import timing
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = root / "manifest.json"
            manifest.write_text("{}")
            timing.stamp(manifest, "generation", "start")
            stamped = json.loads(manifest.read_text())["timing"]["generation"]["startedAt"]
            for name, base in (("first", 1000), ("second", 5000)):
                plan = scheduler.design_plan({"slices": [{"name": "one", "output": "one.json"}]}, "run", 1)
                plan.update(timingRun=str(root), timingStage="generation")
                path = root / f"{name}.json"
                path.write_text(json.dumps(plan))
                queue = Queue(path, root / f"{name}.state.json", root / f"{name}.leases.json")
                claim = queue.operate("claim", worker="a", now=base)
                queue.operate("finish", task_id="one", token=claim["token"], outcome="completed",
                              stopped=True, evidence="ok", now=base + 10)
            timing.stamp(manifest, "generation", "end")
            slot = json.loads(manifest.read_text())["timing"]["generation"]
            self.assertEqual(slot["startedAt"], "1970-01-01T00:16:40+00:00", "最早开始必须保留")
            queues = [seg for seg in slot["segments"] if seg["key"].startswith("queue:")]
            self.assertEqual(len(queues), 2, "两轮队列都要留下区间")
            self.assertNotEqual(stamped, slot["startedAt"])
            self.assertEqual(slot["source"], "timing.py")
            self.assertIn("endedAt", slot)
            self.assertNotIn("progress", slot)

    def test_queue_wait_is_measured_from_enqueue(self):
        queue = self.queue([task('one'), task('two')], generation=1)
        first = queue.operate('claim', worker='a', now=100)
        queue.operate('finish', task_id=first['taskId'], token=first['token'], outcome='completed',
                      stopped=True, evidence='receipt', now=102)
        second = queue.operate('claim', worker='a', now=105)
        result = queue.operate('finish', task_id=second['taskId'], token=second['token'], outcome='completed',
                               stopped=True, evidence='receipt', now=106)
        self.assertEqual(result['usage']['queueSeconds'], 5)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.leases = self.root / 'leases.json'

    def queue(self, tasks, name='run', generation=2, execution=2):
        plan = dict(schemaVersion=1, runId=name, generationConcurrency=generation,
                    executionConcurrency=execution, inputHash="a" * 64, tasks=tasks)
        path = self.root / (name + '.plan.json')
        path.write_text(json.dumps(plan))
        return Queue(path, self.root / (name + '.state.json'), self.leases)

    def finish(self, q, claim, outcome='completed', now=None):
        return q.operate('finish', task_id=claim['taskId'], token=claim['token'], outcome=outcome,
                         stopped=True, evidence='receipt.json', now=now)

    def test_longest_ready_first_and_immediate_refill_with_dependency(self):
        q = self.queue([task('short', estimatedSeconds=1), task('long', estimatedSeconds=10),
                        task('next', dependsOn=['short'], estimatedSeconds=3)])
        a = q.operate('claim', worker='A', now=0)
        b = q.operate('claim', worker='B', now=0)
        self.assertEqual(a['taskId'], 'long')
        self.assertEqual(b['taskId'], 'short')
        self.assertIsNone(q.operate('claim', worker='C', now=1))
        self.finish(q, b, now=2)
        self.assertEqual(q.operate('claim', worker='B', now=2)['taskId'], 'next')

    def test_generation_independent_of_single_device_execution(self):
        q = self.queue([task('g1', 'mobile'), task('g2', 'mobile'),
                        task('e1', 'mobile', 'execution', resources=['device:A']),
                        task('e2', 'mobile', 'execution', resources=['device:A'])], execution=1)
        claims = [q.operate('claim', worker=str(i)) for i in range(3)]
        self.assertEqual({c['taskId'] for c in claims}, {'g1', 'g2', 'e1'})
        self.assertIsNone(q.operate('claim', worker='4'))

    def test_ready_script_overlaps_next_page_exploration(self):
        q = self.queue([
            {**task('page-orders', kind='execution', resources=['browser:one'], priority=2), 'taskType': 'exploration'},
            {**task('page-users', kind='execution', resources=['browser:one']), 'taskType': 'exploration'},
            task('script-orders', dependsOn=['page-orders']),
            task('script-users', dependsOn=['page-users'])], execution=1)
        page = q.operate('claim', worker='explorer')
        self.assertEqual(page['taskId'], 'page-orders')
        self.assertIsNone(q.operate('claim', worker='writer'))
        self.finish(q, page)
        claims = [q.operate('claim', worker=w) for w in ('explorer', 'writer')]
        self.assertEqual({c['taskId'] for c in claims}, {'page-users', 'script-orders'})
        self.assertIsNone(q.operate('claim', worker='other'))

    def test_cross_run_device_and_port_conflicts_multi_device_release(self):
        q = self.queue([task('one', 'mobile', 'execution', resources=['device:A', 'port:host:8200']),
                        task('two', 'mobile', 'execution', resources=['device:B', 'port:host:8201'])])
        a = q.operate('claim', worker='A')
        b = q.operate('claim', worker='B')
        self.assertIsNotNone(b)
        other = self.queue([task('three', 'mobile', 'execution', resources=['device:A'])], name='other')
        self.assertIsNone(other.operate('claim', worker='C'))
        port = self.queue([task('four', 'mobile', 'execution', resources=['device:C', 'port:host:8200'])], name='port')
        self.assertIsNone(port.operate('claim', worker='D'))
        self.finish(q, a)
        self.assertIsNotNone(other.operate('claim', worker='C'))
        self.assertIsNotNone(port.operate('claim', worker='D'))

    def test_timeout_keeps_lease_until_confirmed_stopped_and_retry_is_fenced(self):
        q = self.queue([task('one', 'mobile', 'execution', resources=['device:A'], timeoutSeconds=1,
                             retrySafe=True, maxAttempts=2)])
        a = q.operate('claim', worker='A', now=0)
        self.assertEqual(q.operate('status', now=2)['overdue'], ['one'])
        with self.assertRaises(ValueError):
            q.operate('finish', task_id='one', token=a['token'], outcome='failed', evidence='error')
        self.finish(q, a, 'failed', now=3)
        q.operate('retry', task_id='one', token=a['token'])
        b = q.operate('claim', worker='B', now=4)
        with self.assertRaises(ValueError):
            self.finish(q, a)
        self.assertEqual(b['attempt'], 2)
        self.finish(q, b, 'failed', now=5)
        with self.assertRaises(ValueError):
            q.operate('retry', task_id='one', token=b['token'])

    def test_no_automatic_retry_for_business_side_effects(self):
        q = self.queue([task('one')])
        a = q.operate('claim', worker='A')
        self.finish(q, a, 'failed')
        with self.assertRaises(ValueError):
            q.operate('retry', task_id='one', token=a['token'])

    def test_concurrent_claims_and_resume_do_not_duplicate(self):
        q = self.queue([task(str(i)) for i in range(8)])
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            claims = list(pool.map(lambda i: q.operate('claim', worker=str(i)), range(8)))
        self.assertEqual(len([c for c in claims if c]), 2)
        resumed = Queue(self.root / 'run.plan.json', self.root / 'run.state.json', self.leases)
        self.assertIsNone(resumed.operate('claim', worker='new'))
        self.assertEqual(len({c['token'] for c in claims if c}), 2)

    def test_cycles_conflicts_invalid_budget_and_stale_plan(self):
        base = self.queue([task('a')]).plan
        bad_tasks = [[task('a', dependsOn=['b']), task('b', dependsOn=['a'])],
                     [task('a', outputs=['Page.py']), task('b', outputs=['page.py'])],
                     [task('a', 'mobile', 'execution')], [task('a', timeoutSeconds=float('nan'))]]
        for tasks in bad_tasks:
            with self.subTest(tasks=tasks), self.assertRaises(ValueError):
                validate({**base, 'tasks': tasks})
        q = self.queue([task('a')])
        q.operate('status')
        changed = self.queue([task('b')])
        with self.assertRaises(ValueError):
            changed.operate('claim', worker='A')

    def test_metrics_separate_platforms_and_keep_unknown_costs(self):
        q = self.queue([task('web'), task('mobile', 'mobile')])
        a = q.operate('claim', worker='A', now=0)
        self.finish(q, a, now=4)
        report = performance(q.plan, q.operate('status', now=5))
        row = report['platforms'][a['platform']]['generation']
        self.assertEqual(row['occupiedSeconds'], 4)
        self.assertEqual(row['totalTokens'], 'unknown')
        self.assertEqual(row['completed'], 1)

    def test_crash_during_claim_retains_device_reservation(self):
        q = self.queue([task('one', 'mobile', 'execution', resources=['device:A'])])
        original = scheduler.save
        def fail_state(path, value):
            if path == q.state_path:
                raise OSError('simulated interruption')
            original(path, value)
        with patch.object(scheduler, 'save', side_effect=fail_state), self.assertRaises(OSError):
            q.operate('claim', worker='A')
        other = self.queue([task('other', 'mobile', 'execution', resources=['device:A'])], name='other')
        self.assertIsNone(other.operate('claim', worker='B'))

    def test_queue_paths_cannot_overwrite_plan_or_registry(self):
        q = self.queue([task('one')])
        plan = self.root / 'run.plan.json'
        with self.assertRaises(ValueError):
            Queue(plan, plan, self.leases)
        with self.assertRaises(ValueError):
            Queue(plan, q.state_path, q.state_path)

    def test_cli_processes_obey_limit_and_report(self):
        q = self.queue([task(str(i)) for i in range(5)])
        command = [sys.executable, '-B', str(Path(scheduler.__file__)),
                   str(self.root / 'run.plan.json'), str(q.state_path)]
        def claim(i):
            result = subprocess.run(command + ['claim', '--leases', str(self.leases), '--worker', str(i)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            return json.loads(result.stdout)
        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
            claims = list(pool.map(claim, range(5)))
        self.assertEqual(sum(c is not None for c in claims), 2)
        result = subprocess.run(command + ['report', '--leases', str(self.leases)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['platforms']['web']['generation']['completed'], 0)

    def test_finish_rejects_plan_json_as_completed_evidence(self):
        q = self.queue([task('one')])
        claim = q.operate('claim', worker='w1')
        with self.assertRaisesRegex(ValueError, 'plan.json'):
            q.operate('finish', task_id='one', token=claim['token'], outcome='completed',
                      stopped=True, evidence=str(self.root / 'cases/presentation/1/plan.json'))


if __name__ == '__main__':
    unittest.main()
