#!/usr/bin/env python3
"""Host-driven durable queue. Claims reserve work; they never invoke an LLM or runner."""
import argparse
from contextlib import contextmanager
import fcntl
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'prd-to-cases/scripts'))
from generation import digest, require, path_names
from execution import conflicts


def positive(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def validate(plan):
    require(plan.get('schemaVersion') == 1 and plan.get('runId'), 'invalid identity')
    for name in ('generationConcurrency', 'executionConcurrency'):
        require(type(plan.get(name)) is int and plan[name] > 0, 'invalid ' + name)
    require(isinstance(plan.get('inputHash'), str) and len(plan['inputHash']) == 64
            and all(c in '0123456789abcdef' for c in plan['inputHash']), 'invalid input hash')
    planning = plan.get('executionPlanning')
    if planning is not None:
        require(isinstance(planning, dict) and planning.get('version') == 1 and
                type(planning.get('parallelEnabled')) is bool, 'invalid execution planning')
        require(planning['parallelEnabled'] or plan['executionConcurrency'] == 1, 'parallel execution not enabled')
    tasks = plan['tasks']
    require(isinstance(tasks, list) and tasks, 'empty tasks')
    ids = [t['taskId'] for t in tasks]
    require(all(isinstance(i, str) and i for i in ids) and len(set(ids)) == len(ids), 'invalid task IDs')
    outputs = []
    for task in tasks:
        require(task['platform'] in ('web', 'mobile', 'shared'), 'invalid platform')
        require(task['kind'] in ('generation', 'execution'), 'invalid kind')
        require(isinstance(task.get('taskType'), str) and task['taskType'], 'missing task type')
        deps = task.get('dependsOn', [])
        require(isinstance(deps, list) and set(deps) <= set(ids) and task['taskId'] not in deps, 'invalid dependencies')
        require(positive(task.get('estimatedSeconds', 1)) and positive(task.get('timeoutSeconds', 600)), 'invalid budget')
        require(type(task.get('priority', 0)) is int, 'invalid priority')
        require(type(task.get('maxAttempts', 1)) is int and task.get('maxAttempts', 1) > 0, 'invalid attempts')
        require(type(task.get('retrySafe', False)) is bool, 'invalid retry safety')
        resources = task.get('resources', [])
        require(isinstance(resources, list) and all(isinstance(r, str) and r for r in resources), 'invalid resources')
        require(task['kind'] != 'execution' or task['platform'] != 'mobile' or
                (any(r.startswith('device:') for r in resources) or 'bindings' in task), 'mobile execution requires device lease')
        require(planning is None or task['kind'] != 'execution' or 'bindings' in task, 'missing execution bindings')
        if 'bindings' in task:
            require(task['kind'] == 'execution' and isinstance(task['bindings'], list), 'invalid bindings')
            for binding in task['bindings']:
                require(isinstance(binding, dict) and isinstance(binding.get('resources'), list) and
                        all(isinstance(r, str) and r for r in binding['resources']), 'invalid binding resources')
                if planning is not None:
                    require(any(r.startswith('host-slot:') for r in binding['resources']), 'missing host slot')
                    require(planning['parallelEnabled'] or 'execution:serial' in binding['resources'], 'missing serial lease')
                    require(isinstance(binding.get('accountRefs'), list) and isinstance(binding.get('routeId'), str),
                            'invalid binding references')
                require(task['platform'] != 'mobile' or any(r.startswith('device:') for r in binding['resources']),
                        'mobile binding requires device lease')
        require(task['kind'] != 'generation' or not resources, 'generation must not lease execution resources')
        require(isinstance(task.get('outputs', []), list), 'invalid outputs')
        require(task['kind'] != 'generation' or task.get('outputs'), 'generation requires owned outputs')
        for output in task.get('outputs', []):
            require(isinstance(output, str) and output and not Path(output).is_absolute()
                    and '..' not in Path(output).parts and output != '.'
                    and str(Path(output)) == output and '\\' not in output, 'unsafe output')
            outputs.append(output)
    path_names(outputs)
    done = set()
    while len(done) < len(ids):
        ready = {t['taskId'] for t in tasks if set(t.get('dependsOn', [])) <= done} - done
        require(ready, 'cyclic dependencies')
        done |= ready
    return {t['taskId']: t for t in tasks}


@contextmanager
def locked(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def save(path, value):
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as f:
        name = f.name
        try:
            json.dump(value, f, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
            os.replace(name, path)
        finally:
            if os.path.exists(name):
                os.unlink(name)


def read(path, default):
    return json.loads(path.read_text()) if path.exists() else default


class Queue:
    def __init__(self, plan_path, state_path, leases):
        require(len({p.resolve() for p in (plan_path, state_path, leases)}) == 3,
                'plan, state and leases must be different files')
        self.plan_path = plan_path
        self.plan = read(plan_path, {})
        self.tasks = validate(self.plan)
        self.state_path = state_path
        self.leases = leases

    def operate(self, operation, worker=None, task_id=None, token=None, outcome=None,
                stopped=False, evidence=None, now=None, usage=None):
        now = time.time() if now is None else now
        require(type(now) in (int, float) and math.isfinite(now), 'invalid time')
        # One registry lock serializes claims across runs as well as within a run.
        with locked(self.leases.with_suffix('.lock')):
            state = read(self.state_path, {'schemaVersion': 1, 'planHash': digest(self.plan),
                         'createdAt': now, 'tasks': {}, 'history': []})
            require(state['planHash'] == digest(self.plan), 'changed plan; create a new queue')
            require(state.get('leaseRegistry', str(self.leases.resolve())) == str(self.leases.resolve()),
                    'changed lease registry')
            state['leaseRegistry'] = str(self.leases.resolve())
            leases = read(self.leases, {})
            rows = state['tasks']
            for tid in self.tasks:
                rows.setdefault(tid, {'status': 'pending', 'attempt': 0})
                if rows[tid].get('status') == 'pending':
                    rows[tid].setdefault('enqueuedAt', now)
            result = None
            if operation == 'claim':
                require(isinstance(worker, str) and worker, 'worker required')
                require(not any(r['status'] == 'running' and r['worker'] == worker for r in rows.values()), 'worker already busy')
                done = {tid for tid, r in rows.items() if r['status'] == 'completed'}
                ready = [t for tid, t in self.tasks.items() if rows[tid]['status'] == 'pending'
                         and set(t.get('dependsOn', [])) <= done]
                ready.sort(key=lambda t: (-t.get('priority', 0), -t.get('estimatedSeconds', 1), t['taskId']))
                for task in ready:
                    kind = task['kind']
                    active = sum(r['status'] == 'running' and self.tasks[tid]['kind'] == kind for tid, r in rows.items())
                    if active >= self.plan[kind + 'Concurrency']:
                        continue
                    if kind == 'execution' and self.plan.get('executionPlanning'):
                        active_tokens = {owner['token'] for resource, owner in leases.items()
                                         if resource.startswith('execution:active:')}
                        # Old in-flight runs have no execution marker or verified account inventory.
                        if any(owner['token'] not in active_tokens for owner in leases.values()):
                            continue
                    bindings = task.get('bindings', [{'resources': task.get('resources', [])}])
                    bindings = [dict(b, resources=sorted(set(list(b['resources']) +
                                (['execution:active:' + digest([self.plan['runId'], task['taskId']])]
                                 if kind == 'execution' else [])))) for b in bindings]
                    binding = next((b for b in bindings if not conflicts(b['resources'], leases)), None)
                    if binding is None:
                        continue
                    tid = task['taskId']
                    dependency_finished = [rows[dep].get('finishedAt') for dep in task.get('dependsOn', [])
                                           if rows[dep].get('finishedAt') is not None]
                    # Ready time is observable from the queue: dependencies are
                    # the lower bound; the host can therefore separate queue
                    # delay from actual worker occupancy without guessing.
                    ready_at = max([rows[tid].get('enqueuedAt', now)] + dependency_finished)
                    row = {'status': 'running', 'attempt': rows[tid]['attempt'] + 1,
                           'worker': worker, 'token': uuid.uuid4().hex, 'startedAt': now,
                           'enqueuedAt': rows[tid].get('enqueuedAt', now),
                           'readyAt': ready_at, 'deadline': now + task.get('timeoutSeconds', 600), 'binding': binding}
                    rows[tid] = row
                    owner = {'runId': self.plan['runId'], 'taskId': tid, 'token': row['token']}
                    for resource in binding['resources']:
                        leases[resource] = owner
                    result = {
                        **task,
                        **row,
                        'dispatchHint': '一次性派发所有就绪异步子 Agent 后立即结束当前轮次，严禁调用 bash sleep 或轮询，等待原生完成通知唤醒。',
                    }
                    break
            elif operation in ('finish', 'retry'):
                require(task_id in rows, 'unknown task')
                row, task = rows[task_id], self.tasks[task_id]
                require(token and row.get('token') == token, 'stale attempt token')
                if operation == 'finish':
                    require(row['status'] == 'running' and stopped, 'confirm worker and session stopped before finishing')
                    require(outcome in ('completed', 'failed', 'cancelled') and evidence, 'outcome and evidence required')
                    if outcome == 'completed' and task['kind'] == 'generation':
                        ev_path = Path(str(evidence))
                        declared_names = {Path(o).name for o in task.get('outputs') or []}
                        require(ev_path.name != 'plan.json' or 'plan.json' in declared_names,
                                'completed evidence cannot be plan.json; pass actual task output or result.json')
                        if self.plan.get('timingRun') and ev_path.is_absolute():
                            require(ev_path.is_file() and ev_path.stat().st_size > 0,
                                    'completed evidence file is missing or empty: ' + str(evidence))
                    require(now >= row['startedAt'], 'finish precedes start')
                    observed = dict(usage or {})
                    observed.setdefault('queueSeconds', max(0, row['startedAt'] - row.get('readyAt', row['startedAt'])))
                    if 'enqueuedAt' in row:
                        observed.setdefault('dependencyWaitSeconds', max(0, row.get('readyAt', row['startedAt']) - row['enqueuedAt']))
                    produced = last_output_time(evidence, now)
                    if produced is not None and produced >= row['startedAt']:
                        observed.setdefault('workerSeconds', round(produced - row['startedAt'], 3))
                        observed.setdefault('agentIdleSeconds', round(now - produced, 3))
                    row.update(status=outcome, finishedAt=now, evidence=evidence, usage=observed)
                    state['history'].append({'taskId': task_id, **row})
                    for resource in row.get('binding', {'resources': task.get('resources', [])})['resources']:
                        owner = leases.get(resource)
                        require(owner and owner['token'] == token, 'resource ownership mismatch')
                        del leases[resource]
                else:
                    require(row['status'] == 'failed' and task.get('retrySafe', False), 'retry is not safe')
                    require(row['attempt'] < task.get('maxAttempts', 1), 'attempt budget exhausted')
                    row['status'] = 'pending'
                    row['enqueuedAt'] = now
                result = dict(row)
            elif operation == 'status':
                result = {'tasks': rows, 'overdue': [tid for tid, r in rows.items()
                          if r['status'] == 'running' and r['deadline'] <= now],
                          'history': state['history'], 'createdAt': state['createdAt']}
            else:
                raise ValueError('unknown operation')
            # Reserve before persisting claims; release after persisting completion.
            # A crash can leave a stale lease, never an unprotected running task.
            if operation == 'claim':
                save(self.leases, leases)
            save(self.state_path, state)
            if operation != 'claim':
                save(self.leases, leases)
            run = self.plan.get('timingRun')
            if run and operation in ('claim', 'finish'):
                from datetime import datetime, timezone
                stage = self.plan['timingStage']
                manifest_path = Path(run) / 'manifest.json'
                from timing import SOURCE, merge_segment, update
                def measure(timing):
                    attempts = list(rows.values()) + state['history']
                    started = [r['startedAt'] for r in attempts if 'startedAt' in r]
                    if started:
                        segment = {'startedAt': datetime.fromtimestamp(min(started), timezone.utc).isoformat()}
                        progress = None
                        if all(r['status'] in ('completed', 'failed', 'cancelled') for r in rows.values()):
                            finished = [r['finishedAt'] for r in attempts if 'finishedAt' in r]
                            if finished:
                                segment['endedAt'] = datetime.fromtimestamp(max(finished), timezone.utc).isoformat()
                                segment['wallMs'] = round((max(finished) - min(started)) * 1000, 1)
                        elif any(r['status'] == 'running' for r in rows.values()):
                            # 进度起止：阶段仍在进行，open 标记实际完成了多少任务
                            progress = {'done': sum(r['status'] == 'completed' for r in rows.values()),
                                        'total': len(rows)}
                        refs = {'probe': 'scheduler.py', 'queueStateRef': str(self.state_path.resolve()),
                                'queuePlanRef': str(self.plan_path.resolve())}
                        if stage == 'input':
                            timing.setdefault(stage, {}).setdefault('queues', {})[str(self.plan_path.resolve())] = {
                                **segment, 'source': SOURCE, **refs, **({'progress': progress} if progress else {})}
                            return timing[stage]
                        # 每个队列是该阶段的一段区间：不覆盖主 Agent 已打的开始点，也不丢上一轮
                        slot = merge_segment(timing, stage, 'queue:' + refs['queuePlanRef'], segment, **refs)
                        slot.pop('progress', None)
                        if progress:
                            slot['progress'] = progress
                        return slot
                update(manifest_path, measure)
                if operation == 'finish':
                    from metrics import record
                    record(Path(run) / 'timing.metrics.jsonl', stage, None,
                           'PASSED' if outcome == 'completed' else 'FAILED',
                           durationMs=round((now - row['startedAt']) * 1000, 3),
                           task=task_id, attempt=row['attempt'], source='scheduler.py',
                           usage=observed)
            return result


def last_output_time(evidence, now):
    """Worker-written files finish before the host's batch finish; their mtime bounds real worker time."""
    path = Path(evidence)
    files = [path] if path.name != 'result.json' else []
    if path.parent.is_dir():
        files += [f for f in path.parent.iterdir() if f.is_file() and f.name != 'result.json']
    times = [f.stat().st_mtime for f in files if f.exists() and f.stat().st_mtime <= now]
    return max(times) if times else None


def performance(plan, snapshot):
    """Reservation occupancy is not LLM compute utilization; report unknown costs explicitly."""
    tasks = {t['taskId']: t for t in plan['tasks']}
    result = {}
    for platform in ('web', 'mobile', 'shared'):
        rows = [r for r in snapshot['history'] if tasks[r['taskId']]['platform'] == platform]
        groups = {}
        for kind in ('generation', 'execution'):
            selected = [r for r in rows if tasks[r['taskId']]['kind'] == kind]
            ids = {tid for tid, t in tasks.items() if t['platform'] == platform and t['kind'] == kind}
            elapsed = sum(r['finishedAt'] - r['startedAt'] for r in selected)
            groups[kind] = {
                'tasks': len(ids), 'completed': sum(snapshot['tasks'][tid]['status'] == 'completed' for tid in ids),
                'attempts': len(selected), 'retries': sum(r['attempt'] > 1 for r in selected),
                'failures': sum(r['status'] == 'failed' for r in selected),
                'occupiedSeconds': elapsed if selected else 'unknown',
                'llmSeconds': 'unknown', 'toolSeconds': 'unknown', 'totalTokens': 'unknown',
                'queueSeconds': 'unknown', 'dependencyWaitSeconds': 'unknown',
                'resourceWaitSeconds': 'unknown', 'agentIdleSeconds': 'unknown', 'workerSeconds': 'unknown'}
            for metric in ('llmSeconds', 'toolSeconds', 'totalTokens', 'queueSeconds',
                           'dependencyWaitSeconds', 'resourceWaitSeconds', 'agentIdleSeconds', 'workerSeconds'):
                values = [r.get('usage', {}).get(metric) for r in selected]
                if values and all(type(v) in (int, float) and math.isfinite(v) and v >= 0 for v in values):
                    groups[kind][metric] = sum(values)
        result[platform] = groups
    return {'platforms': result, 'note': 'Occupied time includes LLM/tool waits; costs and idle time require host telemetry.'}


DEFAULT_DESIGN_CONCURRENCY = 10


def design_plan(source, run_id, concurrency=None, host_slots=None, budget_concurrency=None):
    """Adapt isolated design tasks; unset limits dispatch every ready task up to the default cap."""
    limits = [value for value in (concurrency, host_slots, budget_concurrency) if value is not None]
    require(all(type(value) is int and value > 0 for value in limits),
            'positive concurrency or host slots required')
    limits = limits or [DEFAULT_DESIGN_CONCURRENCY]
    rows = source.get('slices') or source.get('tasks') or []
    tasks = []
    exploration = bool(rows) and all('objectIds' in row for row in rows)
    extraction = bool(rows) and all('blockIds' in row for row in rows)
    for row in rows:
        tid = row.get('taskId') or row.get('name')
        output = row.get('result') if extraction else row.get('output')
        outputs = [output] if output else ([f"{tid}/{row.get('attempt', 1)}.json"] if exploration else
                                          [f"{tid}/{name}" for name in row.get('outputFiles', [])])
        tasks.append({'taskId': tid, 'kind': 'generation', 'platform': 'shared',
                      'taskType': row.get('taskType') or ('presentation' if 'slices' in source else 'source-extraction' if extraction
                                   else 'impact-exploration' if exploration else 'cases'),
                      'dependsOn': row.get('dependsOn', []), 'outputs': outputs,
                      'caseIds': row.get('caseIds', []),
                      'checkCommand': row.get('checkCommand'),
                      **({'objectIds': row['objectIds']} if exploration else {}),
                      **({'blockIds': row['blockIds'], 'inputs': [row['packet']]} if extraction else {}),
                      'retrySafe': True, 'maxAttempts': 3})
    plan = {'schemaVersion': 1, 'runId': run_id, 'inputHash': digest(source),
            'generationConcurrency': min(limits + [len(tasks)]), 'executionConcurrency': 1, 'tasks': tasks}
    if host_slots is not None or budget_concurrency is not None or concurrency is not None:
        plan['generationPlanning'] = {'hostSlots': host_slots, 'budgetConcurrency': budget_concurrency,
                                      'configuredLimit': concurrency}
    validate(plan)
    return plan


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('plan', type=Path)
    p.add_argument('state', type=Path)
    p.add_argument('operation', choices=('prepare', 'claim', 'finish', 'retry', 'status', 'report'))
    p.add_argument('--leases', type=Path, required=True, help='Shared host-wide resource registry')
    p.add_argument('--worker')
    p.add_argument('--task')
    p.add_argument('--token')
    p.add_argument('--outcome', choices=('completed', 'failed', 'cancelled'))
    p.add_argument('--stopped', action='store_true')
    p.add_argument('--evidence')
    p.add_argument('--usage', type=Path, help='Observed metrics JSON; omit unavailable fields')
    p.add_argument("--source", type=Path, help="Existing generation or presentation plan")
    p.add_argument("--run-id")
    p.add_argument("--concurrency", type=int, help="Optional frozen configured design limit")
    p.add_argument("--host-slots", type=int, help="Actual available design Agent slots")
    p.add_argument("--budget-concurrency", type=int, help="Frozen budget's permitted simultaneous design tasks")
    a = p.parse_args()
    try:
        if a.operation == 'prepare':
            require(a.source and a.run_id, 'prepare requires source and run-id')
            source = read(a.source, {})
            plan = design_plan(source, a.run_id, a.concurrency, a.host_slots, a.budget_concurrency)
            run = next((parent for parent in a.source.resolve().parents if (parent / 'manifest.json').is_file()), None)
            require(run is not None, 'source must belong to a run with manifest.json')
            if plan['tasks'][0]['taskType'] == 'source-extraction' and 'sourceId' in source:
                from source_inputs import check_selection
                check_selection(run, source['sourceId'], source.get('sourceHash'))
            plan['timingRun'] = str(run)
            plan['timingStage'] = ('presentation' if 'slices' in source else
                                   'input' if plan['tasks'][0]['taskType'] == 'source-extraction' else
                                   'exploration' if plan['tasks'][0]['taskType'] == 'impact-exploration' else
                                   'generation')

            if source.get('phase') == 'cases':
                from generation import check_draft, frozen_inputs, validate_plan
                validate_plan(source)
                frozen_inputs(source, a.source.resolve().parent)
                check_draft(run, a.source.resolve().parent)

            with locked(a.plan.with_suffix('.lock')):
                require(not a.plan.exists() or read(a.plan, {}) == plan, 'changed queue plan; use a new path')
                save(a.plan, plan)
            print(json.dumps({'status': 'READY', 'tasks': len(plan['tasks'])}))
            return 0
        queue = Queue(a.plan, a.state, a.leases)
        result = queue.operate('status' if a.operation == 'report' else a.operation, a.worker, a.task,
                    a.token, a.outcome, a.stopped, a.evidence, usage=read(a.usage, {}) if a.usage else None)
        if a.operation == 'report':
            result = performance(queue.plan, result)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(json.dumps({'status': 'BLOCKED', 'reason': str(exc)}))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
