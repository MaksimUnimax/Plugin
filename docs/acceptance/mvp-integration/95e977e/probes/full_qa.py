"""On the new Full QA instance only. Exercise a fresh empty invitation over HTTPS."""
import os, json, time, secrets, django
from pathlib import Path
from hashlib import sha256
from datetime import datetime
from probe_disk import Client, event, session, grant, HiddenFields
django.setup()
from full_qa_urls import ROUTE, invitation_address
from seller_plugin.models import CustomerAccount
from django.conf import settings
host="https://sellrum-full-qa.78-17-68-165.sslip.io"
assert settings.PUBLIC_ORIGIN==host and settings.DATABASES['default']['NAME']=='/var/lib/sellrum-full-qa/cabinet.sqlite3'
assert not os.getenv('SELLRUM_TELEGRAM_TOKEN') and not settings.MANAGER_DATA_ALLOWED
cert='/etc/ssl/certs/ca-certificates.crt'
original=Path(__file__).with_name("WORKSPACE-CONTRACT.md").read_bytes()
assert sha256(original).hexdigest()=="91341de3ee7cb9bc2041c46a6ae0bb2a2dd7dc62e9237ea480a203b8667dfd0c"
phrase=secrets.token_urlsafe(32)
pending=CustomerAccount.objects.create(email=invitation_address(phrase))
with session(cert) as s:
    for dest in ('/about/','/kk/about/','/.well-known/oauth-authorization-server','/.well-known/oauth-protected-resource/mcp'):
        resp=s.get(host+dest,timeout=10)
        event('route',path=dest,http=resp.status_code)
        assert resp.status_code==200
    site=host+'/'+ROUTE
    form=s.get(site,timeout=10)
    assert 'Войти в Sellrum Full QA' in form.text
    result=s.post(site,headers={'Origin':host},data={**HiddenFields(form.text).fields,'invitation':phrase},timeout=10)
    assert result.status_code==200 and result.url==host+'/workspace/'
    pending.refresh_from_db()
    assert pending.owner_id and not pending.owner.is_staff
    event('onboarding',workspace=result.status_code,account='new and empty')
    access=grant(s,host)
    event('DCR',register=201,consent=302,exchange=200)
del phrase
c=Client(host,cert,access,'start')
listing=c.rpc('tools/list',{})['tools']
assert len(listing)==len({t['name'] for t in listing})==37
assert all(type(t['annotations'][k]) is bool for t in listing for k in ('readOnlyHint','destructiveHint','openWorldHint'))
assert set(next(t for t in listing if t['name']=='delete_workspace_file')['inputSchema']['properties'])=={'file_id','revision'}
event('contract',tools=len(listing),missing=0)
assert c.call('sellrum_onboarding_check')['status']=='connected'
c.usage(0)
label="WORKSPACE-CONTRACT.md"
doc=c.call('create_workspace_file',name=label,content=original.decode())['file']
assert doc['sha256']==sha256(original).hexdigest()
t=c.call('create_custom_tool',label=label,slot=1)['id']
source='result = {"text": file_read(data["doc"])}'
assert c.call('update_user_tool_draft',script_id=t,source=source)['version']==1
params={'doc':doc['id']}
want={'text':original.decode()}
enc=lambda obj:json.dumps(obj,ensure_ascii=False,separators=(',',':')).encode()
for mode,args in [('run_plugin_calculation',{'source':source}),('run_plugin_saved_calculation',{'script_id':t,'version':1})]:
    ret=c.call(mode,data=params,**args)
    assert ret['result']==want and ret['calls']==ret['files']==[]
job=c.call('schedule_saved_calculation',script_id=t,version=1,interval_seconds=10,inputs=params,max_runs=2,archive_result=True,expected_revision=0)
assert job['remaining']==2 and job['attempts']==0
c.session.close()
event('disconnected',period=10,limit=2)
time.sleep(33)
c=Client(host,cert,access,'after')
state=c.call('read_scheduled_calculation',schedule_id=job['schedule_id'])
runs=state['runs']
assert not state['active'] and state['attempts']==len(runs)==len(set(r['run_id'] for r in runs))==2
assert (datetime.fromisoformat(runs[0]['planned_at'])-datetime.fromisoformat(runs[1]['planned_at'])).total_seconds()==10
n=len(original)
for r in runs:
    assert r['status']=='ok' and r['version']==1 and not r['calls'] and r['delivery']=='none'
    assert r['sha256']==sha256(enc(want)).hexdigest()
    a=c.call('read_workspace_file',file_id=r['result_file_id'])
    b=a['content'].encode()
    assert a['file']['sha256']==sha256(b).hexdigest()==r['result_file_sha256']
    assert json.loads(b)['run_id']==r['run_id'] and json.loads(b)['result']==want
    n+=len(b)
    event('tick',run_id=r['run_id'],planned_at=r['planned_at'],completed_at=r['completed_at'],result=r['sha256'],size=len(b))
c.usage(n+len(enc(params))+len(source.encode())+2*len(enc(want)))
c.call('delete_user_tool',script_id=t,expected_version=1,confirm_label=label)
c.usage(n)
for fid in [r['result_file_id'] for r in runs]+[doc['id']]:
    c.call('delete_workspace_file',file_id=fid,revision=1)
c.usage(0)
assert not c.call('list_scheduled_calculations')['schedules']
c.session.close()
event('complete',archive_count=2,used_bytes=0,schedules=0)
