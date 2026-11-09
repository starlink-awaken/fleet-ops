#!/usr/bin/env python3
"""Plan candidate DAG only. Does not create OMO tasks, contact hosts, or mutate state."""
import argparse,json
from pathlib import Path
ROOT=Path(__file__).resolve().parent.parent

def main():
    ap=argparse.ArgumentParser(description='Offline candidate task DAG display, never dispatches')
    ap.add_argument('--wave',choices=['W0','W1','W2','W3','W4','W5'])
    ap.add_argument('--progress',type=Path,help='Optional local NON-AUTHORITATIVE completed candidate IDs JSON')
    ap.add_argument('--json',action='store_true')
    a=ap.parse_args()
    tasks=json.loads((ROOT/'contracts/tasks.json').read_text(encoding='utf-8'))['tasks']
    completed=set()
    if a.progress:
        obj=json.loads(a.progress.read_text(encoding='utf-8'))
        completed=set(obj.get('completed_candidates',[]))
        valid={t['candidate_id'] for t in tasks}
        if not completed<=valid:raise SystemExit('unknown completed candidate ID')
    result=[]
    for t in tasks:
        if a.wave and t['wave']!=a.wave:continue
        deps=[d for d in t['depends_on'] if d not in completed]
        state='COMPLETE_IN_LOCAL_PROJECTION' if t['candidate_id'] in completed else ('READY_FOR_DESIGN_REVIEW' if not deps else 'BLOCKED_BY_CANDIDATES')
        result.append({'id':t['candidate_id'],'title':t['title'],'owner':t['owner_role'],'wave':t['wave'],'planning_state':state,'missing_dependencies':deps,'approval':t['approval']})
    if a.json:print(json.dumps({'runtime_authoritative':False,'native_tasks_created':False,'results':result},ensure_ascii=False,indent=2));return
    print('LOCAL PLANNING ONLY — no native OMO admission, no production state claims')
    for x in result:
        print(f"{x['id']:7} {x['planning_state']:31} owner={x['owner']:22} {x['title']}")
        if x['missing_dependencies']: print('        deps:',','.join(x['missing_dependencies']))
        if x['approval']!='none_readonly': print('        !!! Still requires native OMO claim + explicit scoped approval')

if __name__=='__main__':main()
