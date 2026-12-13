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
    errors=[]
    for _ in range(2):
        name=secrets.token_hex(5)+'@example.test'
        pwd=secrets.token_urlsafe(32)
        account=get_user_model().objects.create_user(name,password=pwd)
        CustomerAccount.objects.create(owner=account,email=name)
        accounts.append((name,pwd))
    with worker(listener,root),sync_playwright() as pw:
        for i,(exe,lang) in enumerate([('/usr/bin/google-chrome','ru'),('/usr/bin/opera','kk')]):
            name,pwd=accounts[i]
            s=session(cert)
            login(s,base,name,pwd)
            client=Client(base,cert,grant(s,base),lang)
            raw=(ROOT/'docs/WORKSPACE-CONTRACT.md').read_bytes()
            doc=client.call('create_workspace_file',name='WORKSPACE-CONTRACT.md',content=raw.decode())['file']
            script=client.call('create_custom_tool',label='WORKSPACE-CONTRACT.md',slot=1)
            key=script['id']
            source='x = file_read(data["doc"])\nfile_save(data["name"], x)\nresult = {"text": x}'
            client.call('update_user_tool_draft',script_id=key,source=source)
            params=dict(doc=doc['id'],name='copy.md')
            preview=client.call('preview_user_tool',script_id=key,version=1,data=params)
            assert preview['result']==dict(text=raw.decode()) and preview['calls']==preview['files']==[]
            browser=pw.chromium.launch(executable_path=exe,headless=True,args=['--disable-dev-shm-usage'])
            page=browser.new_page(ignore_https_errors=True)
            page.set_default_timeout(6000)
            page.goto(base+'/login/')
            page.locator('input[name=username]').fill(name)
            page.locator('input[name=password]').fill(pwd)
            page.locator('input[name=password]').press('Enter')
            page.wait_for_url(lambda url:'/login/' not in url)
            url=base+'/scripts/'+key+'/?lang='+lang
            assert page.goto(url).status==200
            def submit(selector):
                with page.expect_response(lambda r:r.request.method=='POST' and '/scripts/' in r.url) as reply:
                    page.locator(selector).click()
                page.wait_for_load_state('load')
                alert=page.locator('[role="alert"]')
                event('form',browser=exe,lang=lang,selector=selector,http=reply.value.status,
                    alert=alert.first.inner_text() if alert.count() else None)
                return reply.value.status
            page.goto(base+'/scripts/?lang='+lang)
            page.locator('#label-2').fill('WORKSPACE-CONTRACT.md')
            client.call('create_custom_tool',slot=2,label='WORKSPACE-CONTRACT.md')
            assert submit('form:has(#label-2) button')==409
            msg=page.locator('[role=alert]').first.inner_text() if page.locator('[role=alert]').count() else None
            localized=msg==('Этот слот уже занят.' if lang=='ru' else 'Бұл орын бос емес.')

            page.goto(base+'/sandbox/?lang='+lang)
            page.locator('#id_source').fill('result = {"text": file_read(data["doc"])}')
            page.locator('#id_data').fill(json.dumps(params))
            with page.expect_response(lambda r:r.request.method=='POST' and '/sandbox/' in r.url) as reply:
                page.locator('form:has(#id_source) button').click()
            page.wait_for_load_state('load')
            one_ok=reply.value.status==200 and json.loads(page.locator('pre').first.inner_text())==preview['result']
            event("one-shot",lang=lang,http=reply.value.status,match=one_ok,slot_localized=localized)
            page.goto(url)
            page.locator('#preview-data').fill(json.dumps(params))
            status=submit('#preview-draft button')
            if status!=302 or not one_ok or not localized:
                errors.append((lang,status,one_ok,localized))
                browser.close()
                continue
            assert json.loads(page.locator('#preview-result').inner_text())==preview['result']
            assert len(client.call('list_workspace_files')['files'])==1
            assert submit('#activate-draft button')==302
            page.locator('#run-data').fill(json.dumps(params))
            assert submit('#run-active button')==302
            page.reload()
            assert json.loads(page.locator('#last-run-result').inner_text())==preview['result']
            assert client.call('read_user_tool',script_id=key)['last_run_result']==preview['result']
            items=client.call('list_workspace_files')['files']
            assert len(items)==2
            copy=next(row for row in items if row['name']==params['name'])
            assert client.call('read_workspace_file',file_id=copy['id'])['content'].encode()==raw
            event('cabinet_parity',lang=lang,sha256=sha256(raw).hexdigest(),status='PASS')
            browser.close()
    assert not errors, errors

with tempfile.TemporaryDirectory() as d,socket.socket() as sock:
    sock.bind(('127.0.0.1',0))
    examine(Path(d),sock)

