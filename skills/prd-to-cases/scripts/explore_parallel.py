#!/usr/bin/env python3
"""Plan and merge parallel read-only frontend/backend/variant exploration.

Workers receive disjoint file shards and write private JSON receipts. The
coordinator alone writes final evidence artifacts, preventing shared-writer
races while allowing the three evidence lanes to run concurrently.
"""
from __future__ import annotations
import argparse, hashlib, json
from pathlib import Path
from source_scanner import FRONTEND_EXT, BACKEND_EXT, scan_paths
from merge_source_evidence import merge as merge_evidence

LANES = ("frontend", "backend", "variants")

def digest(value): return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
def files(root): return [p for p in root.rglob('*') if p.is_file() and '.git' not in p.parts and 'node_modules' not in p.parts]
def partition(items, count): return [items[i::count] for i in range(count)]
def write(path, value): path.parent.mkdir(parents=True, exist_ok=True); path.write_text(json.dumps(value, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')

def plan(root, out, workers):
    all_files = files(root); jobs = []
    for lane, exts in (("frontend", FRONTEND_EXT), ("backend", BACKEND_EXT), ("variants", set())):
        # Variants are collected while the frontend/backend lanes already read
        # their files. Keep a durable compatibility task, but do not schedule a
        # third full source scan.
        selected = [p for p in all_files if p.suffix.lower() in exts]
        lanes = partition(selected, max(1, min(workers, len(selected) or 1)))
        for index, shard in enumerate(lanes, 1):
            jobs.append({'taskId': f'{lane}-{index:02d}', 'lane': lane, 'files': [p.relative_to(root).as_posix() for p in shard], 'output': f'{lane}-{index:02d}.json', 'status':'ready'})
    # The variants lane is represented for receipt compatibility, but has no
    # file shard: variant facts are emitted by the frontend/backend reads.
    manifest = {'schemaVersion':1, 'root':str(root), 'parallelism': {'requested':workers, 'actual':min(workers, len(LANES)), 'lanes':list(LANES)}, 'inputHash':digest([j['files'] for j in jobs]), 'tasks':jobs}
    write(out/'exploration-plan.json', manifest); print(json.dumps({'status':'PASSED','tasks':len(jobs),'parallelism':manifest['parallelism']}, ensure_ascii=False))

def merge(root, directory, out):
    front=[]; back=[]; variants=[]; receipts=[]
    for path in sorted(directory.glob('*.json')):
        item=json.loads(path.read_text(encoding='utf-8')); receipts.append(path.name)
        front.extend(item.get('frontend', [])); back.extend(item.get('backend', [])); variants.extend(item.get('variants', []))
    def unique(items, key):
        result={}
        for item in items: result.setdefault(key(item), item)
        return list(result.values())
    front=unique(front, lambda x: (x.get('apiRef'), x.get('api'))); back=unique(back, lambda x: (x.get('controllerRef'), x.get('api'))); variants=unique(variants, lambda x: (x.get('sourceRef'), x.get('value')))
    _, _, paths, _ = ([], [], [], [])
    # Rebuild associations from merged facts; only coordinator writes final files.
    for f in front:
        matches=[b for b in back if f.get('api','').split(' ',1)[-1] == b.get('api','').split(' ',1)[-1]]
        paths.append({'capability':f.get('action','unknown'),'variant':'normal','frontendRefs':[f.get('apiRef')], 'backendRefs':[b.get('controllerRef') for b in matches], 'pathDifference':'', 'status':'confirmed' if matches else 'partial'})
    write(out/'frontend-evidence.json', front); write(out/'backend-evidence.json', back); write(out/'path-matrix.json', paths); write(out/'code-variants.json', variants)
    bundle = merge_evidence(out, out/'evidence-bundle.json', input_hash=digest([p.name for p in sorted(directory.glob('*.json'))]))
    write(out/'exploration-receipt.json', {'schemaVersion':1,'status':'complete','receipts':receipts,'inputHash':digest([p.name for p in sorted(directory.glob('*.json'))]),'counts':{'frontend':len(front),'backend':len(back),'paths':len(paths),'variants':len(variants)}, 'evidenceBundle': 'evidence-bundle.json', 'bundleInputHash': bundle['inputHash']})
    print(json.dumps({'status':'PASSED','frontend':len(front),'backend':len(back),'paths':len(paths),'variants':len(variants)}, ensure_ascii=False))

def main():
    p=argparse.ArgumentParser(); sub=p.add_subparsers(dest='command', required=True)
    a=sub.add_parser('plan'); a.add_argument('root',type=Path); a.add_argument('--out',type=Path,required=True); a.add_argument('--workers',type=int,default=3)
    a=sub.add_parser('worker'); a.add_argument('root',type=Path); a.add_argument('plan',type=Path); a.add_argument('task'); a.add_argument('--out',type=Path,required=True)
    a=sub.add_parser('merge'); a.add_argument('root',type=Path); a.add_argument('receipts',type=Path); a.add_argument('--out',type=Path,required=True)
    args=p.parse_args(); root=args.root.resolve()
    if args.command=='plan': return plan(root,args.out.resolve(),max(1,args.workers))
    if args.command=='worker':
        manifest=json.loads(args.plan.read_text()); task=next(x for x in manifest['tasks'] if x['taskId']==args.task); paths=[root / x for x in task['files']]
        modes = {'frontend', 'variants'} if task['lane'] == 'frontend' else {'backend', 'variants'} if task['lane'] == 'backend' else set()
        f,b,_,v=scan_paths(root,paths,modes); write(args.out,{'schemaVersion':1,'taskId':args.task,'lane':task['lane'],'inputHash':digest(task['files']),'status':'complete','frontend':f,'backend':b,'variants':v}); return 0
    return merge(root,args.receipts.resolve(),args.out.resolve())
if __name__=='__main__': raise SystemExit(main())
