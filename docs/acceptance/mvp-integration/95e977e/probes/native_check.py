"""Cross-check native clients, service journal and evidence returned by Work Cloud."""
from pathlib import Path
from datetime import datetime
import hashlib,json,re
base=Path(__file__).resolve().parents[1]
def data(key):
    r=json.loads((base/'public'/f'{key}.json').read_text())
    assert r['candidate']=='95e977e1ca5a1e01ae72c4c071c8ad2e99615d02' and r['exit_code']==0
    return r['observations']
def joined(obs,ids):
    lines=obs['journal']
    assert len(set(ids))==len(ids)==len(lines)
    for expected,line in zip(ids,lines,strict=True):
        when,receipt,action,status=line.split()
        assert receipt==expected and status=='ok' and datetime.fromisoformat(when).utcoffset().total_seconds()==0
def match_cabinet(c,req):
    assert c['dcr'] and c['status']=='linked' and c['workspace_active'] and c['current_in_cabinet']
    assert c['request_id']==req and c['scripts']==c['files']==c['stores']==c['schedules']==0
    assert c['quota']==dict(used_bytes=0,limit_bytes=200000000,remaining_bytes=200000000)
n=data('native')
flags=[x['annotations']['readOnlyHint'] for x in data('wire') if x.get('step')=='wire']
assert (len(flags),flags.count(True),flags.count(False))==(n['dot']['tools'],n['dot']['read'],n['dot']['write'])==(37,17,20)
assert n['dot']['no_password'] and n['dot']['primary']=='OAuth'
ids=[]
for key in ('chat','work'):
    calls=n[key]['calls']
    assert list(calls)=='sellrum_onboarding_check get_storage_usage list_workspace_files list_plugin_scripts list_scheduled_calculations'.split()
    ids.extend(v['request_id'] for v in calls.values())
    match_cabinet(n[key]['cabinet'],ids[-1])
    assert calls['sellrum_onboarding_check']['status']=='connected'
    assert calls['list_workspace_files']['files']==calls['list_plugin_scripts']['scripts']==calls['list_scheduled_calculations']['schedules']==[]
    assert calls['list_workspace_files']['next_page'] is None
    assert calls['list_workspace_files']['quota']==n[key]['cabinet']['quota']
    assert all(calls['get_storage_usage'][k]==v for k,v in n[key]['cabinet']['quota'].items())
assert n['chat']['cabinet']['linked_at']==n['work']['cabinet']['linked_at']
raw=(base.parents[2]/'WORKSPACE-CONTRACT.md').read_bytes()
w=n['work'];p=w['preview']['r']
assert p['result']['text'].encode()==raw and p['result']['bytes']==len(raw)==478
assert p['files']==p['calls']==w['events']['subscriptions']==w['events']['deliveries']==[]
assert w['events']['event']==n['dot']['event']=='script.completed'
joined(n,ids+[p['request_id'],w['events']['request_id'],w['overview']['request_id']])
assert [row.split()[2] for row in n['journal']]==['connection','quota','list','list','schedules']*2+['once','events','overview']
print('ONBOARD-03,04 5 ChatGPT + 5 Work + 3 preview/event/overview, 13 receipts')
ev=data('cloud')
steps=ev['steps']
act={k:v['result'] for k,v in steps.items()}
job=act['auditHistory']
script=act['auditTask']
run,=job['runs']
out=script['last_run_result']
assert ev['filter']==[dict(event='script.completed',params=dict(script_id=script['id']))]
assert act['create_custom_tool']['id']==job['script_id']==script['id']
assert job['attempts']==1 and not job['active'] and job['remaining']==0
assert out==dict(bytes=len(raw),sequence=1,utc=run['planned_at'])
assert job['inputs']['text'].encode()==raw
assert run['revision']==run['version']==script['active_version']==1
assert run['status']=='ok' and not run['calls']
assert run['sha256']==hashlib.sha256(json.dumps(out,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
assert act['subDelivered']['deliveries']==[dict(run_id=run['run_id'],attempts=1,status='received')]
cloud=ev['cloud']
assert cloud['runs']==1 and cloud['status']=='completed'
assert all(x in cloud['result'] for x in (run['run_id'],run['planned_at'][11:26],'478','read_user_tool','read_scheduled_calculation'))
reads=re.findall(r'\b[a-f0-9]{32}\b',cloud['result'])
assert len(reads)==2
journal=ev['journal']
pairs=[(row.split()[0],*re.search(r'request_id=(\w+) action=(\w+) status=ok$',row).groups()) for row in journal if 'request_id=' in row]
assert len(pairs)==len(set(i for t,i,k in pairs))==15
assert {i for t,i,k in pairs}==set(reads)|{item['request_id'] for item in act.values()}
assert [(i,k) for t,i,k in pairs if i in reads]==list(zip(reads,['task','history']))
for t,i,k in pairs:
    if i in reads:assert datetime.fromisoformat(cloud['started_at'])<datetime.fromisoformat(t)<datetime.fromisoformat(cloud['completed_at'])
assert all(any(row.endswith(a+' status=ok') for row in journal) for a in ('events/subscribe','events/unsubscribe'))
assert len(journal)==18 and sum('event='+run['run_id'].replace('-','')+' attempt=1 status=received' in l for l in journal)==1
assert ev['paused'] and act['subEnd']['subscriptions']==act['clean']['occupied_slots']==act['scheduleEnd']['schedules']==[]
assert act['delete_user_tool']['deleted']==script['id']
match_cabinet(ev['cabinet'],act['scheduleEnd']['request_id'])
print('CLOUD-04, E one event, one completed cloud run, two independent reads, no active test subscription')
o=data('office')
a,b,c=o['uploads']
items=[a]+b['files']+c['files']
assert {Path(k).suffix for k in o['original']}=={'.pdf','.pptx','.xlsx','.docx','.json','.csv','.txt'}
assert len(items)==len(o['downloads'])==7
for item in items:
    f=item['file'];k=f['name'];orig=o['original'][k];back=o['downloads'][k]
    assert item['created'] and item['mime_type']==back['mime_type']
    assert f['size']==orig['size']==back['size']
    assert f['id']==back['id'] and f['revision']==back['revision']==1
    assert f['sha256']==orig['sha256']==back['sha256']==back['verified_sha256']
assert sum(v['size'] for v in o['original'].values())==o['meter']['used_bytes']==97041
left,=o['remaining']['files']
assert left['name'].endswith('.xlsx') and o['remaining']['quota']['used_bytes']==left['size']==5344
assert set(row['deleted'] for row in o['cleanup'])=={t['file']['id'] for t in items}-{left['id']}
downloads=list(o['downloads'].values())
joined(o,[v['request_id'] for v in [a,downloads[0],b,c,*downloads[1:],o['meter'],o['listed'],*o['cleanup'],o['remaining']]])
print('FILE-03 7/7 verified after direct return, 19 service receipts, XLSX retained for FILE-04')
g=data('images')
items=g['uploaded']['files']
assert len(items)==2 and len(g['removed'])==2
assert len(set(i['file']['sha256'] for i in items))==2
img_ids=[g['uploaded']['request_id']]
for item in items:
    f=item['file'];k=f['name'];orig=g['original'][k]
    assert item['created'] and item['mime_type']=='image/png'
    assert f['size']==orig['size'] and f['sha256']==orig['sha256']==g['returned'][k]
    pos=0
    for part in g['chunks'][k]:
        assert part['offset']==pos
        pos+=part['bytes']
        assert part['next_offset']==(pos if pos<f['size'] else None)
        img_ids.append(part['request_id'])
    assert pos==f['size']
assert {rec['deleted'] for rec in g['removed']}=={item['file']['id'] for item in items}
assert g['final']['files']==[left] and g['final']['quota']==o['remaining']['quota']
final=g['cabinet_after']
assert final['linked_at']==n['work']['cabinet']['linked_at'] and final['dcr'] and final['current_in_cabinet']
assert final['request_id']==g['final']['request_id'] and final['status']=='linked' and final['workspace_active']
assert final['quota']==g['final']['quota'] and final['files']==1 and final['schedules']==final['scripts']==final['stores']==0
joined(g,img_ids+[item['request_id'] for item in g['removed']]+[g['final']['request_id']])
print('FILE-02',len(img_ids)-1,'continuous read segments, two originals, final quota OK')
rl=data('relink_kk')
assert sum(t['step']=='revoke' and t['confirmed'] for t in rl)==2
assert sum(t['step']=='consent' and t['expected_text'] and t['language']=='kk' for t in rl)==2
done=rl[-1]
assert done['same_file'] and done['same_owner'] and done['final_state']=='unlinked' and done['final_bytes']==0
reads=[v for v in rl if v['step']=='read_workspace_file']
assert len(reads)==2 and reads[0]['receipt']!=reads[1]['receipt']
assert all(r['id']==done['file_id'] and r['sha256']==done['sha256']==hashlib.sha256(raw).hexdigest() for r in reads)
assert all(any(v['step']=='cabinet' and v['state']=='connected' and v['receipt']==r['receipt'] and v['lang']==lang for v in rl) for lang in ('ru','kk') for r in reads)
record=json.loads((base/'public/relink_kk.json').read_text())
joined(record,[t['receipt'] for t in rl if t.get('client') and t.get('receipt')])
ui=[x for x in data('diagnose') if x['step']=='diagnostic']
assert {(x['browser'],x['lang']) for x in ui if x['visible'] and x['selfcheck'] and x['help_count']==3}=={('/usr/bin/'+exe,lang) for exe in ['google-chrome','opera'] for lang in ['ru','kk']}
print('ONBOARD-05,06 7 receipts, same original, two browsers × two languages')
