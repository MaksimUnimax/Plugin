from pathlib import Path
import sys,json,collections,hashlib
from datetime import datetime
root=Path(sys.argv[1])
def digest(b):return hashlib.sha256(b).hexdigest()
def enc(x):return json.dumps(x,separators=(',',':'),ensure_ascii=False).encode()
lines=(root/'cycle.log').read_text().splitlines()
by=collections.defaultdict(list)
ids=[]
for l in lines:
 assert not l.startswith('REFUSED')
 if l.startswith('RETURN '):
  _,a,i,t=l.split(' ',3)
  ids.append(i)
  by[a].append(json.loads(t))
assert len(ids)==len(set(ids))==20,len(ids)
assert lines.count('WORKERS_STOPPED 2')==2
s=Path('docs/WORKSPACE-CONTRACT.md').read_bytes()
d=by['create_workspace_file'][0]
assert (d['file.size'],d['file.sha256'])==(len(s),digest(s))
output={'text':s.decode()}
for a in ('run_plugin_calculation','run_plugin_saved_calculation'):
 assert by[a]==[dict(result=output,files=[],calls=[])]
h,h2=by['read_scheduled_calculation']
assert (h['attempts'],h['remaining'],h['active'])==(2,0,False)
assert (h2['attempts'],h2['remaining'],h2['active'],h2['revision'])==(0,2,False,3)
ticks=h['runs']
assert len(ticks)==len(set(t['run_id'] for t in ticks))==2 and ticks==h2['runs']
assert (datetime.fromisoformat(ticks[0]['planned_at'])-datetime.fromisoformat(ticks[1]['planned_at'])).total_seconds()==10
n=len(s)
for t,read in zip(ticks,by['read_workspace_file'],strict=True):
 assert t['status']=='ok' and t['revision']==t['version']==1 and not t['calls'] and t['delivery']=='none'
 assert t['sha256']==digest(enc(output))
 raw=read['content'].encode()
 assert digest(raw)==read['file.sha256']==t['result_file_sha256'] and len(raw)==read['file.size']
 archive=json.loads(raw)
 assert archive['result']==output and archive['run_id']==t['run_id']
 assert archive['script_id']==by['create_custom_tool'][0]['id']
 n+=len(raw)
 print('OK',t['run_id'],t['planned_at'],digest(raw),len(raw))
source=json.loads((root/'cycle.jsonl').read_text().splitlines()[3])['args']['source']
u=n+len(source.encode())+len(enc(output))*2+len(enc({'doc':d['file.id']}))
assert [o['used_bytes'] for o in by['get_storage_usage']]==[0,u,n,0]
print('PASS independent counted bytes',u,n,0,'calls',len(ids),'input',digest(s),'manual+saved+2 periods',digest(enc(output)))
