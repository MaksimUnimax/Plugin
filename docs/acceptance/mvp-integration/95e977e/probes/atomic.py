"""Use the real cabinet, browser, OAuth, Direct and Starlark on a private HTTPS database."""
import json, os, secrets, socket, subprocess, tempfile
from pathlib import Path
from hashlib import sha256
from probe_disk import Client, ROOT, event, grant, login, session, worker

def examine(root, listener):
    base = 'https://127.0.0.1:%s' % listener.getsockname()[1]
    cert = root/'cert.pem'
    subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1',
        '-subj','/CN=127.0.0.1','-addext','subjectAltName=IP:127.0.0.1',
        '-out',str(cert),'-keyout',str(root/'key.pem')], check=True, capture_output=True)
    os.environ.update(DJANGO_SETTINGS_MODULE='seller_plugin.settings', PLUGIN_PUBLIC_ORIGIN=base,
        PLUGIN_DB_PATH=str(root/'cabinet.sqlite3'), PLUGIN_DJANGO_SECRET=secrets.token_urlsafe(48),
        PLUGIN_ALLOWED_HOSTS='127.0.0.1', PLUGIN_LOOPBACK_STAGE='0', PLUGIN_CUSTOMER_SIGNUP_ENABLED='0',
        PLUGIN_CHATGPT_LINK_ENABLED='1', PLUGIN_CHATGPT_OAUTH_ENABLED='1', PLUGIN_CHATGPT_MCP_URL=base+'/mcp')
    import django
    django.setup()
    from django.core.management import call_command
    from django.contrib.auth import get_user_model
    from seller_plugin.models import CustomerAccount
    call_command('migrate',verbosity=0)
    accounts=[]
    errors=[]
    for _ in range(2):
        name=secrets.token_hex(5)+'@example.test'
        pwd=secrets.token_urlsafe(32)
        account=get_user_model().objects.create_user(name,password=pwd)
        CustomerAccount.objects.create(owner=account,email=name)
        accounts.append((name,pwd))
    import time,sqlite3,sys,resource,statistics
    from datetime import datetime
    from django.db import connections
    from contextlib import contextmanager,closing
    import concurrent.futures
    db=root/'cabinet.sqlite3'
    source='result = {"text": file_read(data["doc"])}'
    enc=lambda x:json.dumps(x,ensure_ascii=False,separators=(',',':')).encode()
    users=[]
    jobs=[]
    @contextmanager
    def queue():
        group=[]
        try:
            for i in range(2):
                group.append(subprocess.Popen([sys.executable,'-B','-m','django','run_sellrum_jobs'],cwd=ROOT))
            event('workers',ids=[p.pid for p in group],database=Path(os.environ['PLUGIN_DB_PATH']).name)
            yield group
            assert all(p.poll() is None for p in group)
        finally:
            for p in group:
                if p.poll() is None:p.terminate()
            for p in group:p.wait(timeout=8)
    def history(c,uid):
        return c.call('read_scheduled_calculation',schedule_id=uid)
    with worker(listener,root):
        for (name,pwd),doc in zip(accounts,['WORKSPACE-CONTRACT.md','CORE-REWRITE.md']):
            raw=(ROOT/'docs'/doc).read_bytes()
            s=session(cert)
            login(s,base,name,pwd)
            token=grant(s,base)
            s.close()
            c=Client(base,cert,token,doc)
            file=c.call('create_workspace_file',name=doc,content=raw.decode())['file']
            assert file['sha256']==sha256(raw).hexdigest()
            t=c.call('create_custom_tool',label=doc,slot=1)['id']
            assert c.call('update_user_tool_draft',script_id=t,source=source)['version']==1
            users.append((doc,raw,token,t,{'doc':file['id']},c))
        for doc,raw,token,t,params,c in users:
            job=c.call('schedule_saved_calculation',script_id=t,version=1,interval_seconds=10,inputs=params,max_runs=4,archive_result=True,expected_revision=0)
            jobs.append(job['schedule_id'])
            c.session.close()
        started=time.monotonic()
        connections.close_all()
        child="""
import sys,os,django
from pathlib import Path
assert os.environ['PLUGIN_DB_PATH']==sys.argv[1]
assert Path(sys.argv[1]).parent.resolve().parent==Path('/tmp') and Path(sys.argv[1]).name=='cabinet.sqlite3'
django.setup()
from seller_plugin.models import ScriptSchedule
from sellrum_core import storage,versions,jobs
from django.db import connection
from seller_plugin.disk.ledger import set_quota
j=ScriptSchedule.objects.get(pk=sys.argv[2])
owner=j.script.owner_id
key=j.inputs['doc']
with storage.change(owner):
    storage.update_file(owner,key,1,Path('docs/CORE-REWRITE.md').read_bytes())
    versions.save_draft(owner,j.script_id,'result = data',0)
    from sellrum_core.context import Context
    jobs.stop(Context(owner,j.identity_id),str(j.pk),1)
    set_quota(owner,201000000)
    j.refresh_from_db()
    assert not j.enabled and j.revision==2 and j.script.versions.filter(state='draft').exists()
    assert storage.get_file(owner,key).revision==2 and storage.quota(owner)['limit_bytes']==201000000
    print('write_pending_before_commit',flush=True)
    os._exit(73)
"""
        result=subprocess.run([sys.executable,'-B','-c',child,str(db),jobs[0]],stdout=subprocess.PIPE,text=True,cwd=ROOT)
        assert result.returncode==73 and 'write_pending_before_commit' in result.stdout
        event('crash',transaction='file changed, draft added, schedule stopped, quota changed, no commit',exit_code=result.returncode)
        with closing(sqlite3.connect(db)) as checked:
            assert checked.execute('pragma integrity_check').fetchone()==('ok',)
        for (doc,raw,token,t,params,_),uid in zip(users,jobs):
            c=Client(base,cert,token,doc)
            hist=history(c,uid)
            assert hist['active'] and hist['revision']==1 and hist['attempts']==0
            task=c.call('read_user_tool',script_id=t)
            assert task['active_version']==1 and task['draft_version'] is None
            row=c.call('read_workspace_file',file_id=params['doc'])
            assert row['content'].encode()==raw and row['file']['revision']==1
            usage=c.call('get_storage_usage')
            assert usage['limit_bytes']==200000000
            event('rollback',document=doc,revision=1,schedule=uid,active=True,limit=usage['limit_bytes'])
            c.session.close()
        with queue():
            time.sleep(22)
            snapshots=[]
            for (doc,raw,token,t,params,_),uid in zip(users,jobs):
                c=Client(base,cert,token,doc)
                h=history(c,uid)
                assert h['attempts']==2 and all(r['status']=='ok' for r in h['runs'])
                snapshots.append((h['runs'],c.call('get_storage_usage')['used_bytes']))
                c.session.close()
            connections.close_all()
            with closing(sqlite3.connect(db)) as live, closing(sqlite3.connect(root/'backup')) as copy:
                live.backup(copy)
                assert copy.execute('pragma integrity_check').fetchone()==('ok',)
                event('backup',size=(root/'backup').stat().st_size,quotas=[s[1] for s in snapshots])
    with closing(sqlite3.connect(root/'backup')) as copy, closing(sqlite3.connect(root/'restored')) as restored:
        copy.backup(restored)
        assert restored.execute('pragma integrity_check').fetchone()==('ok',)
    os.environ['PLUGIN_DB_PATH']=str(root/'restored')
    ms=[]
    req=set()
    def probe(item):
        c,data=item
        a=time.monotonic()
        res=c.call('run_plugin_calculation',source='result = data',data=data)
        assert res['result']==data and res['calls']==res['files']==[]
        return res['request_id'],round((time.monotonic()-a)*1000,1)
    with worker(listener,root),queue(),concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        probes=[]
        for (doc,raw,token,t,params,_),uid,(before,usage) in zip(users,jobs,snapshots):
            c=Client(base,cert,token,doc)
            h=history(c,uid)
            assert h['runs']==before
            c.usage(usage)
            assert c.call('read_user_tool',script_id=t)['active_version']==1
            probes.append((c,dict(text=raw.decode())))
        event('restored',elapsed=time.monotonic()-started,retained=4)
        while time.monotonic()-started<44:
            for rid,delay in pool.map(probe,probes):
                assert rid not in req
                req.add(rid)
                ms.append(delay)
            time.sleep(4)
        allruns=set()
        for (doc,raw,token,t,params,_),uid,(c,want) in zip(users,jobs,probes):
            h=history(c,uid)
            assert not h['active'] and h['attempts']==len(h['runs'])==4 and not h['remaining']
            prev=None
            size=len(raw)+len(source.encode())+len(enc(params))+len(enc(want))*2
            waits=[]
            for r in reversed(h['runs']):
                planned=datetime.fromisoformat(r['planned_at'])
                if prev:assert (planned-prev).total_seconds()==10
                prev=planned
                assert r['run_id'] not in allruns and r['status']=='ok' and r['version']==1
                assert r['sha256']==sha256(enc(want)).hexdigest() and r['calls']==[]
                allruns.add(r['run_id'])
                b=c.call('read_workspace_file',file_id=r['result_file_id'])['content'].encode()
                assert sha256(b).hexdigest()==r['result_file_sha256']
                assert json.loads(b)['result']==want and json.loads(b)['run_id']==r['run_id']
                size+=len(b)
                waits.append((datetime.fromisoformat(r['started_at'])-planned).total_seconds())
                event('tick',name=doc,run_id=r['run_id'],planned=r['planned_at'],start=r['started_at'],end=r['completed_at'],result=r['sha256'],bytes=len(b))
            event('account',doc=doc,count=len(waits),max_wait_s=max(waits),input_sha256=sha256(raw).hexdigest(),expected_quota=size)
            actual=c.call('get_storage_usage')['used_bytes']
            event('meter',actual=actual,calc=size)
            assert actual==size
            c.session.close()
        assert len(allruns)==8
        event('observed',unique_ticks=len(allruns),requests=len(req),median_ms=statistics.median(ms),max_ms=max(ms),elapsed=time.monotonic()-started,db_bytes=(root/'restored').stat().st_size)
    usage=resource.getrusage(resource.RUSAGE_CHILDREN)
    event('complete',peak_child_kib=usage.ru_maxrss,cpu_s=usage.ru_utime+usage.ru_stime)
with tempfile.TemporaryDirectory() as d,socket.socket() as sock:
    sock.bind(('127.0.0.1',0))
    examine(Path(d),sock)
