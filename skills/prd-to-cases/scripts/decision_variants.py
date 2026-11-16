#!/usr/bin/env python3
"""Merge discovered code variants into decision-table dimensions."""
import argparse, json
from pathlib import Path

def main():
    p=argparse.ArgumentParser(); p.add_argument('run',type=Path); p.add_argument('--dimension',default='代码变体'); a=p.parse_args()
    cases=a.run/'cases'; variants=json.loads((cases/'code-variants.json').read_text(encoding='utf-8')) if (cases/'code-variants.json').is_file() else []
    table_path=cases/'decision-table.json'; table=json.loads(table_path.read_text(encoding='utf-8')) if table_path.is_file() else {'schemaVersion':1,'dimensions':[],'rows':[]}
    values=[]
    for row in variants:
        value=row.get('value') if isinstance(row,dict) else None
        if value and value not in values: values.append(value)
    if values:
        axis=next((x for x in table.get('dimensions',[]) if x.get('name')==a.dimension),None)
        if axis is None: table.setdefault('dimensions',[]).append({'name':a.dimension,'values':values,'evidence':[r.get('sourceRef') for r in variants if r.get('sourceRef')]})
        else:
            axis['values']=list(dict.fromkeys((axis.get('values') or [])+values))
            axis['evidence']=list(dict.fromkeys((axis.get('evidence') or [])+[r.get('sourceRef') for r in variants if r.get('sourceRef')]))
        table_path.write_text(json.dumps(table,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({'variants':len(values),'updated':bool(values)},ensure_ascii=False))
if __name__=='__main__': main()
