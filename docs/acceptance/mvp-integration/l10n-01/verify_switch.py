"""Verify independent HTTPS runs on the initial, updated and restored code."""
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
import json,re
here=Path(__file__).resolve().parent
proof=here.parent/'95e977e'/'public'
old='95e977e1ca5a1e01ae72c4c071c8ad2e99615d02'
new='49d428f739b6b737cea8de203e2aa4c123da8072'
original=json.loads((proof/'fresh.json').read_text())['observations']
files=[original['chat'],original['png']['uploaded']['file']]
dt=datetime.fromisoformat
all_ids=set()
for name,expected in [('continuity',23),('scheduled_switch',38)]:
    sample=json.loads((proof/(name+'.json')).read_text())
    events=sample['observations']
    def steps(k):return [e for e in events if e['step']==k]
    assert sample['probe_sha256']==sha256((here/(name+'.py')).read_bytes()).hexdigest()
    raw=''.join(json.dumps(e,ensure_ascii=False)+'\n' for e in events).encode()
    assert sha256(raw).hexdigest()==sample['log_sha256']
    assert all(e['run']==sample['run_id'] for e in events)
    assert sample['candidate']==old and sample['exit_code']==0 and events[-1]['status']=='PASS'
    assert sample['transition']==[old,new,old]==[e['ref'] for e in steps('version')]
    assert len(steps('worker'))==len(steps('shutdown'))==3
    assert len({e['port'] for e in steps('worker')})==1
    ids=[e['receipt'] for e in events if 'receipt' in e]
    assert len(set(ids))==len(ids)==expected and not all_ids.intersection(ids)
    all_ids.update(ids)
    assert ids==[re.fullmatch(r'request_id=([0-9a-f]{32}) action=\w+ status=ok',r).group(1) for r in sample['journal']]
    verified=steps('verified')
    assert [v['ref'] for v in verified]==sample['transition']
    assert [v['href'] for v in verified]==['/about/','/kk/about/','/about/']
    assert all(v['tools']==37 and v['bytes']==58588 and v['lang']=='kk' for v in verified)
    assert len({v['catalog'] for v in verified})==1
    assert all(v['ids']==[f['id'] for f in steps('create_workspace_file')] for v in verified)
    assert len(steps('sellrum_onboarding_check'))==3
    for v,f in zip(steps('download_workspace_file'),files*3,strict=True):
        assert v['revision']==1 and v['size']==f['size'] and v['sha256']==f['sha256']
    print(name,len(ids),'receipts, one catalog and two unchanged files on all three launches')
assert len(steps('executors'))==len(steps('workers_closed'))==3
assert len({pid for e in steps('executors') for pid in e['pids']})==6
ticks=steps('tick')
assert [e['ref'] for e in ticks]==[old,new,old]
assert [e['quota'] for e in ticks]==[59583,59855,60127]
assert len({t['actual']['run_id'] for t in ticks})==len({t['actual']['result_file_id'] for t in ticks})==3
start=dt(ticks[0]['planned_at'])
for i,t in enumerate(ticks):
    run=t['actual']
    assert dt(run['planned_at'])==start+timedelta(seconds=i*10)
    assert run['status']=='ok' and not run['calls'] and run['delivery']=='none'
    assert run['revision']==run['version']==1 and t['sequence']==i+1
    want=dict(bytes=478,sequence=i+1,utc=run['planned_at'])
    assert run['sha256']==sha256(json.dumps(want,separators=(',',':')).encode()).hexdigest()
    reads=[a for a in steps('read_workspace_file') if a['id']==run['result_file_id']]
    assert len(reads)==2 and all(r['sha256']==run['result_file_sha256'] for r in reads)
    assert dt(reads[-1]['time'])>dt(steps('stop_verified')[0]['time'])
stop,=steps('stop_verified')
assert not stop['active'] and stop['revision']==2 and stop['remaining']==1 and stop['attempts']==3
assert dt(stop['time'])>dt(stop['fourth_due'])==start+timedelta(seconds=30)
print('DATA-04.CONTINUITY 3 periods, 3 results, no fourth execution after stop')
