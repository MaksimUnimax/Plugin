from pathlib import Path
import json,sys,collections,re,statistics
root=Path(sys.argv[1])
doc=Path("docs/WORKSPACE-CONTRACT.md").read_text()
lines=(root/'versions.log').read_text().splitlines()
by=collections.defaultdict(list)
denied=[]
for l in lines:
 if l.startswith('RETURN '):
  _,a,i,t=l.split(' ',3)
  by[a].append(json.loads(t))
 if l.startswith('REFUSED '):
  denied.append(re.search(r': ([a-z_]+)\. Request ID',l)[1])
assert denied==['slot_taken','result_object_required','telegram_not_linked','changed_version']
assert len(by['create_custom_tool'])==2
for i,o in enumerate(by['run_plugin_saved_calculation']):
 assert o==dict(result={'bytes':len(doc.encode())} if i==1 else {'text':doc},files=[],calls=[])
assert by['run_plugin_calculation']==[by['run_plugin_saved_calculation'][0]]
assert by['preview_user_tool']==by['run_plugin_calculation']
assert [(o['active_version'],o['draft_version'],o['backup_version'],o['last_run_version']) for o in by['read_user_tool']]==[(1,2,None,1),(3,None,1,3),(4,None,3,4),(4,None,3,4)]
assert by['read_user_tool'][-1]==by['read_user_tool'][-2]
assert by['list_scheduled_calculations']==[{'schedules':[]}]
assert by['get_telegram_connection_status']==[dict(linked=False,configured=False)]
assert by['get_storage_usage']==[dict(used_bytes=0,remaining_bytes=200000000)]
print('PASS slots, invalid draft, restored version, stale deletion, Telegram unlinked, empty queue, quota',denied)
times=[]
ids=set()
for l in (root/'load.log').read_text().splitlines():
 if not l.startswith("BATCH "):continue
 _,width,rows=l.split(" ",2)
 data=json.loads(rows)
 assert len(data)==int(width)
 times.extend(x['ms'] for x in data)
 ids.update(x['id'] for x in data)
 print('parallel',width,'max_ms',max(x['ms'] for x in data))
assert len(ids)==len(times)==15
print('PASS unique receipts',len(ids),'median_ms',statistics.median(times),'max_ms',max(times))
