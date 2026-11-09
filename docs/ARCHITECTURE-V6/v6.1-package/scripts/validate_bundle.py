#!/usr/bin/env python3
"""Offline integrity/structural validator. Never calls remote services or writes production files."""
import json
from pathlib import Path
from collections import defaultdict
ROOT=Path(__file__).resolve().parent.parent

def fail(msg): raise SystemExit('FAIL: '+msg)
def load(p):
    path=ROOT/p
    if not path.exists(): fail(f'missing {p}')
    return json.loads(path.read_text(encoding='utf-8'))

def main():
    docs=['README.md','START_HERE.md','prompts/GOAL-MODE-MASTER.md','references/SOURCES.md','contracts/tasks.json']
    for p in docs:
        if not (ROOT/p).exists(): fail('missing '+p)
    graph=load('contracts/tasks.json')
    tasks=graph['tasks']; ids=[x['candidate_id'] for x in tasks]
    if len(ids)!=len(set(ids)): fail('duplicate candidate IDs')
    if len(tasks)<45: fail('unexpectedly small task graph')
    taskids=set(ids)
    nodes=load('contracts/hardware-candidates.json')['nodes']
    nodeids={x['candidate_id'] for x in nodes}
    if len(nodeids)!=len(nodes): fail('duplicate node candidate id')
    roles={x['role_id'] for x in load('contracts/agent-roles.json')['roles']}
    if not roles: fail('no roles')
    for task in tasks:
        tid=task['candidate_id']
        if task['owner_role'] not in roles: fail(f'{tid}: unknown role')
        if task['native_task_id'] is not None: fail(f'{tid}: native task ID must remain null proposal')
        if not task['acceptance_oracles'] or not task['required_artifacts']: fail(f'{tid}: missing oracle/evidence')
        for dep in task['depends_on']:
            if dep not in taskids: fail(f'{tid}: unknown dependency {dep}')
            if dep==tid: fail(f'{tid}: self dependency')
        if task['wave']=='W0' and (task['write_scope']!='READ_ONLY' or task['approval']!='none_readonly'):
            fail(f'{tid}: W0 must remain read-only')
        if task['approval']=='none_readonly' and task['write_scope']!='READ_ONLY':
            fail(f'{tid}: unsafe no-approval write scope')
        if task['status']!='PROPOSED': fail(f'{tid}: wrongly asserts runtime state')
        if not (ROOT/'workpacks'/f'{tid}.md').exists(): fail(f'workpack missing {tid}')
    edges={t['candidate_id']:t['depends_on'] for t in tasks}
    color={}
    def visit(id):
        if color.get(id)==1: fail('DAG cycle: '+id)
        if color.get(id)==2: return
        color[id]=1
        for d in edges[id]: visit(d)
        color[id]=2
    for id in ids: visit(id)
    service=load('contracts/service-placement-candidates.json')['services']
    for s in service:
        if s['candidate_node'] not in nodeids: fail('bad service node '+s['candidate_node'])
        if s['runtime_state']!='NOT_VERIFIED': fail('unverified service marked deployed')
    # V6.1 safety-specific offline contract checks
    v61=load('contracts/v61-readiness-gates.json')
    if len(v61['gates'])!=6 or v61.get('automatic_authorization') is not False: fail('V6.1 gates malformed')
    tmap={x['candidate_id']:x for x in tasks}
    for tid in ('W0-11','W0-12','W0-13','W1-11','W1-12'):
        if tid not in tmap: fail('missing V6.1 task '+tid)
    if not {'W1-09','W1-11','W1-12'}.issubset(tmap['W1-05']['depends_on']): fail('unsafe M4 cutover dependencies')
    if 'W1-05' in tmap['W1-09']['depends_on']: fail('observability must precede cutover')
    if tmap['W5-01']['approval']!='principal_change' or tmap['W5-01']['write_scope']!='STAGING_ISOLATED_RESTORE_ONLY': fail('restore task must not masquerade as readonly')
    sp=(ROOT/'contracts/service-placement.proposed.yaml').read_text(encoding='utf-8')
    botline=next((s for s in sp.splitlines() if s.lstrip().startswith('bot_pool_candidates:')),None)
    if botline is None or 'bot-01' in botline or 'bot-05' in botline: fail('gateway/PBS wrongly in Bot pool')
    services=load('contracts/service-placement-candidates.json')['services']
    b=next((x for x in services if x['id']=='bot-worker'),None)
    if b is None or b['candidate_node'] in ('bot-01','bot-05'): fail('wrong ordinary Bot Canary')
    for name in ('docs/30-V61-DELTA-REVIEW.md','docs/31-CONTROL-CUTOVER-GATE.md','docs/32-NETWORK-AND-ROLE-POLICY.md','docs/33-STUDIO-RELIABILITY-SECURITY.md','docs/34-CRITICAL-PATH-AND-SWARM.md','prompts/GOAL-MODE-V61-DELTA.md','references/CURRENT-STATE-SOURCES-20261109.md'):
        if not (ROOT/name).is_file(): fail('missing '+name)
    gates=load('contracts/acceptance-matrix.json')['gates']
    for g in gates:
        if g['task'] not in taskids: fail('gate points to missing task '+g['id'])
    for p in ROOT.rglob('*'):
        if p.is_file() and (p.name.startswith('.env') or p.suffix.lower() in {'.pem','.key','.p12'}):
            fail('sensitive file extension: '+str(p.relative_to(ROOT)))
    stats=defaultdict(int)
    for t in tasks:stats[t['wave']]+=1
    print('VALID: Offline bundle structure; runtime_validation_performed=false; real_host_readiness=not_evaluated')
    print('Tasks:',len(tasks),'Waves:',dict(sorted(stats.items())),'Nodes:',len(nodes),'Roles:',len(roles),'Services:',len(service),'Gates:',len(gates))
    print('All candidate workpacks present, DAG acyclic, W0 read-only, no native IDs/verified runtime claims.')

if __name__=='__main__':main()
