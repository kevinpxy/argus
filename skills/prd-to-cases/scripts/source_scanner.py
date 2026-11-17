#!/usr/bin/env python3
"""Build deterministic frontend/backend evidence indexes from a source tree.

This is intentionally conservative: it records source facts found by stable
syntax patterns and never invents a business result. Unmatched paths remain
partial/unknown for human review.
"""
from __future__ import annotations
import argparse, json, re
from pathlib import Path

FRONTEND_EXT = {'.vue', '.ts', '.tsx', '.js', '.jsx'}
BACKEND_EXT = {'.java', '.kt', '.py', '.go', '.cs'}
API_RE = re.compile(r"(?:axios\.(get|post|put|delete|patch)|(?:\w+\.)?api\.(get|post|put|delete|patch)|fetch)\s*\(\s*[`'\"]([^`'\"]+)", re.I)
ROUTE_RE = re.compile(r"@(Get|Post|Put|Delete|Patch)Mapping\s*\(\s*[\"']([^\"']+)")
METHOD_RE = re.compile(r"\b(public|private|protected)?\s*(?:static\s+)?[\w<>?, ]+\s+(\w+)\s*\([^;{}]*\)\s*\{?")
VARIANT_RE = re.compile(r"\b(before|after|前|后|向前|向后)\b|['\"](before|after)['\"]")

def ref(path, line): return f"{path}:{line}"
def lines(path): return path.read_text(encoding='utf-8', errors='ignore').splitlines()
def relative(path, root): return path.relative_to(root).as_posix()

def scan_paths(root, paths, modes=None):
    front, back, variants = [], [], []
    modes = modes or {'frontend', 'backend', 'variants'}
    for path in sorted(paths):
        ext = path.suffix.lower(); rel = relative(path, root); data = lines(path)
        if ext in FRONTEND_EXT and ('frontend' in modes or 'variants' in modes):
            for n, line in enumerate(data, 1):
                m = API_RE.search(line)
                if m and 'frontend' in modes:
                    method = next((value for value in m.groups()[:2] if value), 'GET')
                    api = f"{method.upper()} {m.group(3) or ''}"
                    page = next((i for i in range(n-1, max(-1, n-80), -1) if 'route' in data[i].lower() or '<template' in data[i].lower()), n)
                    front.append({'businessObject': path.stem, 'pageRef': ref(rel, page+1), 'action': '调用接口', 'handlerRef': ref(rel,n), 'apiRef': ref(rel,n), 'api': api, 'observableRef': ref(rel,n), 'status':'confirmed'})
                # Variant facts are collected during this existing read pass.
                if VARIANT_RE.search(line) and 'variants' in modes: variants.append({'sourceRef':ref(rel,n),'value': next((x for x in ('before','after','前','后','向前','向后') if x in line), 'unknown'), 'kind':'code_variant'})
        elif ext in BACKEND_EXT and ('backend' in modes or 'variants' in modes):
            route = None
            for n, line in enumerate(data, 1):
                m = ROUTE_RE.search(line)
                if m: route = f"{m.group(1).upper()} {m.group(2)}"
                if route and 'backend' in modes:
                    mm = METHOD_RE.search(line)
                    if mm or line.strip().endswith('{'):
                        name = mm.group(2) if mm else path.stem
                        back.append({'api':route, 'controllerRef':ref(rel,n), 'requestType':'unknown', 'serviceRef':ref(rel,n), 'variant':'normal', 'stateChange':'unknown', 'observableRef':ref(rel,n), 'status':'partial'})
                        route = None
                # Variant facts are collected during this existing read pass.
                if VARIANT_RE.search(line) and 'variants' in modes: variants.append({'sourceRef':ref(rel,n),'value': next((x for x in ('before','after','前','后','向前','向后') if x in line), 'unknown'), 'kind':'code_variant'})
    paths=[]
    for f in front:
        matches=[b for b in back if f.get('api','').split(' ',1)[0] == b.get('api','').split(' ',1)[0] and (f.get('api','').split(' ',1)[-1] == b.get('api','').split(' ',1)[-1] or b.get('api','').endswith(f.get('api','').split(' ',1)[-1]))]
        paths.append({'capability':f['action'], 'variant': 'normal', 'frontendRefs':[f['apiRef']], 'backendRefs':[b['controllerRef'] for b in matches], 'pathDifference':'', 'status':'confirmed' if matches else 'partial'})
    return front, back, paths, variants


def scan(root):
    paths = [p for p in root.rglob('*') if p.is_file() and '.git' not in p.parts and 'node_modules' not in p.parts]
    return scan_paths(root, paths)

def main():
    p=argparse.ArgumentParser(); p.add_argument('source',type=Path); p.add_argument('--out',type=Path,required=True); a=p.parse_args()
    front, back, paths, variants=scan(a.source.resolve()); a.out.mkdir(parents=True,exist_ok=True)
    for name,data in [('frontend-evidence.json',front),('backend-evidence.json',back),('path-matrix.json',paths),('code-variants.json',variants)]:
        (a.out/name).write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({'frontend':len(front),'backend':len(back),'paths':len(paths),'variants':len(variants)},ensure_ascii=False))
if __name__=='__main__': main()
