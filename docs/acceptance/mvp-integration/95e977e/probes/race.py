"""Use the real cabinet, browser, OAuth, Direct and Starlark on a private HTTPS database."""
import json, os, secrets, socket, subprocess, tempfile
from pathlib import Path
from hashlib import sha256
from probe_disk import Client, ROOT, event, grant, login, session, worker
from playwright.sync_api import sync_playwright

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
    for _ in range(2):
        name=secrets.token_hex(5)+'@example.test'
        pwd=secrets.token_urlsafe(32)
        account=get_user_model().objects.create_user(name,password=pwd)
        CustomerAccount.objects.create(owner=account,email=name)
        accounts.append((name,pwd))
    from io import BytesIO
    from zipfile import ZipFile
    from probe_direct_mcp import HiddenFields
    from base64 import b64encode
    import sys
    evidence=Path(sys.argv[1])
    import html, concurrent.futures, threading
    def render():
        rows=[]
        with sync_playwright() as pw:
            b=pw.chromium.launch(executable_path='/usr/bin/google-chrome',headless=True,args=['--disable-dev-shm-usage'])
            page=b.new_page()
            for item in ('WORKSPACE-CONTRACT.md','CORE-REWRITE.md','acceptance/mvp-integration/start.md'):
                text=(ROOT/'docs'/item).read_text()
                page.set_content('<meta charset="utf-8"><div style="white-space:pre-wrap">'+html.escape(text)+'</div>')
                rows.append(page.pdf(format="A4"))
            b.close()
        return rows
    samples={'docs.pdf':render(),'mobile.png':[(evidence/'shell'/f).read_bytes() for f in ('Chromium-member-mobile.png','Opera-member-mobile.png','Chromium-member-desktop.png')], 'checks.tsv':[(ROOT/'docs/acceptance'/f).read_bytes() for f in ('core-rewrite.tsv','workspace-checks.tsv','key-access.tsv')]}
    assert all(len(set(triple))==3 and max(map(len,triple))<=131072 for triple in samples.values())
    with worker(listener,root):
        s=session(cert)
        login(s,base,*accounts[0])
        token=grant(s,base)
        pair=[Client(base,cert,token,i) for i in ('a','b')]
        client=pair[0]
        saved=[]
        total=0
        for name,(raw,one,two) in samples.items():
            event('source',name=name,versions=[dict(size=len(b),digest=sha256(b).hexdigest()) for b in (raw,one,two)])
            obj=client.call('create_workspace_file',name=name,encoding='base64',content=b64encode(raw).decode())['file']
            key=obj['id']
            row,=client.call('search_workspace_files',query=name)['files']
            assert row['id']==key and row['revision']==1
            client.download(key,raw)
            bar=threading.Barrier(2)
            def compete(i):
                bar.wait(timeout=10)
                ans=pair[i].rpc('tools/call',{'name':'update_workspace_file','arguments':dict(file_id=key,revision=1,encoding='base64',content=b64encode((one,two)[i]).decode())})
                if ans.get('isError'):
                    import re
                    match=re.search(r'changed_file\. Request ID ([0-9a-f]{32})',ans['content'][0]['text'])
                    assert match
                    event('conflict',file=name,receipt=match[1])
                    return None
                r=ans['structuredContent']
                assert r['file']['id']==key and r['file']['revision']==2
                event('committed',file=name,receipt=r['request_id'],digest=r['file']['sha256'])
                return (one,two)[i]
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                results=list(pool.map(compete,[0,1]))
            changed,=[x for x in results if x is not None]
            total+=len(raw)+len(changed)
            client.usage(total)
            client.download(key,changed)
            client.download(key,raw,'previous')
            link=client.call('export_workspace_data',file_ids=[key])['download_url']
            response=s.get(link,timeout=8)
            assert response.status_code==200
            with ZipFile(BytesIO(response.content)) as bundle:
                assert bundle.namelist()==[name] and bundle.read(name)==changed
            event("export",receipt=response.headers["X-Plugin-Export-ID"],verified=True)
            client.call('restore_workspace_file',file_id=key,revision=2)
            assert s.get(link,timeout=8).status_code==409
            saved.append((name,key,raw,changed))
        for c in pair:c.session.close()
    with worker(listener,root):
        login(s,base,*accounts[0])
        again=Client(base,cert,grant(s,base),'restart')
        again.usage(total)
        for name,key,raw,changed in saved:
            row,=again.call('search_workspace_files',query=name)['files']
            assert row['id']==key and row['revision']==3
            again.download(key,raw)
            again.download(key,changed,'previous')
            again.call('delete_workspace_file',file_id=key,revision=3)
            assert not again.call('search_workspace_files',query=name)['files']
            event('roundtrip',name=name,file_id=key,status='PASS')
        again.usage(0)
        event('complete',formats=3)

with tempfile.TemporaryDirectory() as d,socket.socket() as sock:
    sock.bind(('127.0.0.1',0))
    examine(Path(d),sock)
