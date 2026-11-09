#!/usr/bin/env python3
"""Lightweight local evidence receipt lint. This is NOT an OMO verification broker."""
import json,sys,datetime,re
from pathlib import Path

def main():
    if len(sys.argv)!=2:raise SystemExit('Usage: evidence_lint.py <local-receipt.json>')
    obj=json.loads(Path(sys.argv[1]).read_text(encoding='utf8'))
    required=['schema_version','candidate_id','actor_id','observed_at','evidence_level','source_refs','status']
    errors=[f'missing {k}' for k in required if k not in obj]
    if obj.get('schema_version')!='v6-evidence/1':errors.append('wrong schema_version')
    if obj.get('status') not in {'PASS','FAIL','BLOCKED','NOT_TESTED','OUTCOME_UNKNOWN'}:errors.append('bad status')
    if obj.get('evidence_level') not in {'VERIFIED','DOCUMENTED','USER_REPORTED','HISTORICAL','PROPOSED','UNKNOWN'}:errors.append('bad level')
    if obj.get('status')=='PASS':
        if not obj.get('verifier_id'):errors.append('PASS lacks independent verifier')
        if obj.get('verifier_id')==obj.get('actor_id'):errors.append('self-verification prohibited')
        if not obj.get('source_refs'):errors.append('PASS lacks sources')
        if not obj.get('test_results'):errors.append('PASS lacks tests')
    if obj.get('evidence_level')=='VERIFIED' and not obj.get('source_refs'):errors.append('VERIFIED requires source_ref')
    time=obj.get('observed_at','')
    try:
        if not isinstance(time,str) or not re.match(r'^\d{4}-\d{2}-\d{2}T',time):raise ValueError('time missing')
        datetime.datetime.fromisoformat(time.replace('Z','+00:00'))
    except Exception:errors.append('observed_at must be RFC3339-like ISO datetime')
    if obj.get('side_effect_outcome')=='UNKNOWN' and obj.get('status')=='PASS':errors.append('unknown external effect cannot PASS')
    if errors:
        print('INVALID: '+'; '.join(errors));raise SystemExit(2)
    print('Receipt format plausibly valid; no native OMO authority or production proof conferred.')

if __name__=='__main__':main()
