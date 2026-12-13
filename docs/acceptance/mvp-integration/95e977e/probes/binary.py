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
    raw=(evidence/'shell/Chromium-member-mobile.png').read_bytes()
    changed=(evidence/'shell/Opera-member-mobile.png').read_bytes()
    assert raw!=changed and all(blob.startswith(b'\x89PNG') and len(blob)<=131072 for blob in (raw,changed))
    event('sources',documents=[{'size':len(b),'sha256':sha256(b).hexdigest()} for b in (raw,changed)])
    with worker(listener,root):
        s=session(cert)
        login(s,base,*accounts[0])
        client=Client(base,cert,grant(s,base),'PNG')
        page=s.get(base+'/workspace/',timeout=8)
        name='member-mobile.png'
        home=s.post(page.url,headers={'Origin':base},data={'csrfmiddlewaretoken':HiddenFields(page.text).fields['csrfmiddlewaretoken']},files={'file':(name,raw,'image/png')},timeout=8)
        assert home.status_code==200 and name in home.text
        row,=client.call('list_workspace_files')['files']
        key=row['id']
        client.download(key,raw)
        client.usage(len(raw))
        result=client.call('update_workspace_file',file_id=key,revision=1,encoding='base64',content=b64encode(changed).decode())
        assert result['file']['revision']==2
        client.usage(len(raw)+len(changed))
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
        assert s.get(home.url+'download/',timeout=8).content==raw
        event('restore',stale_export=409,status='PASS')
    with worker(listener,root):
        login(s,base,*accounts[0])
        again=Client(base,cert,grant(s,base),'PNG-restart')
        again.download(key,raw)
        again.download(key,changed,'previous')
        again.usage(len(raw)+len(changed))
        again.call('delete_workspace_file',file_id=key,revision=3)
        again.usage(0)
        event('FILE-05/07.web',status='PASS')


with tempfile.TemporaryDirectory() as d,socket.socket() as sock:
    sock.bind(('127.0.0.1',0))
    examine(Path(d),sock)

