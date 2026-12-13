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
    with worker(listener,root):
        s=session(cert)
        login(s,base,*accounts[0])
        client=Client(base,cert,grant(s,base),'Contract')
        tools=client.rpc('tools/list',{})['tools']
        assert len(tools)==len({t['name'] for t in tools})
        bad=[]
        for t in sorted(tools,key=lambda t:t['name']):
            ann=t.get('annotations',{})
            missing=[name for name in ('readOnlyHint','destructiveHint','openWorldHint') if type(ann.get(name)) is not bool]
            if missing:
                bad.append((t['name'],missing))
            event('wire',name=t['name'],annotations=ann,missing=missing)
        metadata=s.get(base+'/.well-known/oauth-authorization-server',timeout=8).json()
        event('oauth',paths={k:metadata[k].removeprefix(base) for k in ('authorization_endpoint','token_endpoint','registration_endpoint')})
        event('contract',total=len(tools),incomplete=len(bad))
        assert not bad,bad


with tempfile.TemporaryDirectory() as d,socket.socket() as sock:
    sock.bind(('127.0.0.1',0))
    examine(Path(d),sock)

