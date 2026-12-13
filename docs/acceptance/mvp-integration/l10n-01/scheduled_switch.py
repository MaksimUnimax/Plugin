"""Two immutable Git versions in turn, one private database and test account."""
from pathlib import Path
import base64, json, os, secrets, socket, subprocess, sys, tempfile
from hashlib import sha256
from urllib.parse import urljoin
import time
from datetime import datetime, timedelta, timezone
from contextlib import contextmanager
import probe_disk

@contextmanager
def executors(path):
    processes=[]
    try:
        for i in range(2):
            processes.append(subprocess.Popen([sys.executable,'-B','-m','django','run_sellrum_jobs'],cwd=path))
        event('executors',pids=[q.pid for q in processes])
        yield
        assert all(q.poll() is None for q in processes)
    finally:
        for q in processes:
            if q.poll() is None:q.terminate()
        for q in processes:q.wait(timeout=10)
        event('workers_closed',codes=[q.returncode for q in processes])

def wait_until(when):
    delay=(when-datetime.now(timezone.utc)).total_seconds()
    if delay>0:time.sleep(delay)

assert os.environ.get('PLUGIN_SANDBOX_SOCKET') and not os.getenv('SELLRUM_TELEGRAM_TOKEN')
doc=Path('docs/WORKSPACE-CONTRACT.md').read_bytes()
assert len(doc)==478
source='result = {"bytes": len(data["text"]), "sequence": data["sequence"], "utc": data["scheduled_at"]}'
def encode(v):
    return json.dumps(v,ensure_ascii=False,separators=(',',':')).encode()
history=[]
archives={}

from probe_disk import Client, event, grant, login, session, worker

old='95e977e1ca5a1e01ae72c4c071c8ad2e99615d02'
new='49d428f739b6b737cea8de203e2aa4c123da8072'
names=['Sellrum-CLOUD-04-95e977e.xlsx','Sellrum-FILE-04.png']
expected=['bc365692c9b21afb08b7f4e9a0bf54b8060797f6b43b52025b259c0e1c9f7737',
          '9fb0acd33eba2152d78645bff775ef5cc8d52b138906dced014f3631af428bdb']
raw=[(Path(sys.argv[1])/n).read_bytes() for n in names]
assert [sha256(v).hexdigest() for v in raw]==expected
with tempfile.TemporaryDirectory() as td, socket.socket() as sock:
    root=Path(td)
    sock.bind(('127.0.0.1',0))
    base=f'https://127.0.0.1:{sock.getsockname()[1]}'
    for ref in (old,new):
        dest=root/ref
        dest.mkdir()
        archive=subprocess.check_output(['git','archive',ref,'seller_plugin','sellrum_core','requirements.txt'])
        subprocess.run(['tar','-x','-C',str(dest)],input=archive,check=True)
    cert=root/'cert.pem'
    subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1',
        '-subj','/CN=127.0.0.1','-addext','subjectAltName=IP:127.0.0.1',
        '-out',str(cert),'-keyout',str(root/'key.pem')], check=True, capture_output=True)
    os.environ.update(DJANGO_SETTINGS_MODULE='seller_plugin.settings', PLUGIN_PUBLIC_ORIGIN=base,
        PLUGIN_DB_PATH=str(root/'cabinet.sqlite3'), PLUGIN_DJANGO_SECRET=secrets.token_urlsafe(48),
        PLUGIN_ALLOWED_HOSTS='127.0.0.1', PLUGIN_LOOPBACK_STAGE='0', PLUGIN_CUSTOMER_SIGNUP_ENABLED='0',
        PLUGIN_PUBLIC_SITE_ENABLED='1', PLUGIN_MANAGER_ENABLED='0',
        PLUGIN_CHATGPT_LINK_ENABLED='1', PLUGIN_CHATGPT_OAUTH_ENABLED='1', PLUGIN_CHATGPT_MCP_URL=base+'/mcp')
    sys.path.insert(0,str(root/old))
    import django
    django.setup()
    from django.core.management import call_command
    from django.contrib.auth import get_user_model
    from seller_plugin.models import CustomerAccount
    from html.parser import HTMLParser
    class Links(HTMLParser):
        def __init__(self):
            super().__init__()
            self.links=[]
        def handle_starttag(self,tag,attrs):
            m=dict(attrs)
            if tag=='html':self.lang=m['lang']
            if tag=='a':self.links.append(m.get('href',''))
    call_command('migrate',verbosity=0)
    name=secrets.token_hex(7)+'@example.test'
    pwd=secrets.token_urlsafe(32)
    user=get_user_model().objects.create_user(name,password=pwd)
    CustomerAccount.objects.create(owner=user,email=name)
    ids=[]
    with session(cert) as web:
        for index,ref in enumerate([old,new,old]):
            release=root/ref
            probe_disk.ROOT=release
            os.environ['PYTHONPATH']=str(release)+os.pathsep+os.environ.get('PREVIEW_EXTRA','')
            event('version',ref=ref,stage=index,template=sha256((release/'seller_plugin/templates/seller_plugin/cabinet.html').read_bytes()).hexdigest())
            with worker(sock,root):
                if not index:
                    login(web,base,name,pwd)
                    authorization=grant(web,base)
                client=Client(base,cert,authorization,str(index))
                assert client.call('sellrum_onboarding_check')['status']=='connected'
                tools=client.rpc('tools/list',{})['tools']
                assert len(tools)==37
                signature=sha256(json.dumps(tools,sort_keys=True).encode()).hexdigest()
                if not index:
                    first=signature
                    for filename,content in zip(names,raw):
                        f=client.call('create_workspace_file',name=filename,encoding='base64',content=base64.b64encode(content).decode())
                        assert f['created']
                        ids.append(f['file']['id'])
                assert first==signature
                if not index:client.usage(58588)
                result=client.call('list_workspace_files')
                assert len(result['files'])==2+index
                assert {r['id']:r['revision'] for r in result['files']}==dict.fromkeys(ids+list(archives),1)
                for key,data in zip(ids,raw):
                    client.download(key,data)
                if not index:
                    program=client.call('create_custom_tool',label='WORKSPACE-CONTRACT.md',slot=1)['id']
                    assert client.call('update_user_tool_draft',script_id=program,source=source)['version']==1
                    params=dict(text=doc.decode())
                    job=client.call('schedule_saved_calculation',script_id=program,version=1,interval_seconds=10,
                        inputs=params,max_runs=4,archive_result=True,expected_revision=0)
                    assert job['remaining']==4 and not job['preview_calls']
                    sid=job['schedule_id']
                    start=datetime.fromisoformat(job['next_at'])
                def check_history():
                    return client.call('read_scheduled_calculation',schedule_id=sid)
                previous=check_history()
                assert previous['attempts']==index and previous['runs']==history
                assert previous['active'] and previous['version']==1 and previous['inputs']==params
                if index:client.usage(expected_bytes)
                client.session.close()
                with executors(release):
                    when=start+timedelta(seconds=index*10)
                    wait_until(when+timedelta(seconds=3))
                    client=Client(base,cert,authorization,'history-'+str(index))
                    h=check_history()
                    assert h['attempts']==index+1 and h['remaining']==3-index and h['active']
                    assert h['runs'][1:]==history
                    history=h['runs']
                    current=history[0]
                    assert current['planned_at']==when.isoformat() and current['version']==1
                    assert current['status']=='ok' and current['delivery']=='none' and not current['calls']
                    want=dict(bytes=478,sequence=index+1,utc=when.isoformat())
                    assert current['sha256']==sha256(encode(want)).hexdigest()
                    archive=client.call('read_workspace_file',file_id=current['result_file_id'])
                    record=json.loads(archive['content'])
                    assert record['run_id']==current['run_id'] and record['result']==want
                    assert sha256(archive['content'].encode()).hexdigest()==current['result_file_sha256']
                    archives[current['result_file_id']]=len(archive['content'].encode())
                    expected_bytes=58588+len(source.encode())+len(encode(params))+2*len(encode(want))+sum(archives.values())
                    client.usage(expected_bytes)
                    event('tick',stage=index,ref=ref,planned_at=when.isoformat(),actual=current,quota=expected_bytes,
                          archived_bytes=sum(archives.values()),sequence=index+1)
                    if index==2:
                        stopped=client.call('stop_scheduled_calculation',schedule_id=sid,revision=1)
                        assert not stopped['active'] and stopped['revision']==2
                        wait_until(when+timedelta(seconds=13))
                        final=check_history()
                        assert final['runs']==history and final['attempts']==3 and not final['active']
                        client.usage(expected_bytes)
                        event('stop_verified',fourth_due=(when+timedelta(seconds=10)).isoformat(),attempts=3,
                              active=False,remaining=final['remaining'],revision=final['revision'])
                        for r in history:
                            f=client.call('read_workspace_file',file_id=r['result_file_id'])
                            assert sha256(f['content'].encode()).hexdigest()==r['result_file_sha256']
                page=web.get(base+('/?lang=kk' if index==0 else '/'),timeout=8)
                assert page.status_code==200 and '/login/' not in page.url
                links=Links()
                links.feed(page.text)
                about=[link for link in links.links if link.endswith('/about/')]
                assert links.lang=='kk' and about==(['/kk/about/'] if index==1 else ['/about/'])
                event('verified',stage=index,ref=ref,ids=ids,bytes=58588,tools=37,catalog=signature,lang=links.lang,href=about[0])
                client.session.close()
    event('result',status='PASS')
