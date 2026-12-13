"""L10N-01. Real HTTPS, two new local users, no data provider or delivery."""
import json, os, secrets, socket, subprocess, tempfile
from pathlib import Path
from urllib.parse import urlsplit
from probe_disk import ROOT, event, worker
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
        PLUGIN_PUBLIC_SITE_ENABLED='1', PLUGIN_MANAGER_ENABLED='1', PLUGIN_MANAGER_DATA_ALLOWED='0',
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
    original=json.loads((ROOT/'seller_plugin/public_site_catalog.json').read_text())
    translated=json.loads((ROOT/'seller_plugin/public_site_catalog_kk.json').read_text())
    assert len(original)==8 and {x["key"] for x in original}==set(translated)
    with worker(listener,root),sync_playwright() as pw:
        for i,exe in enumerate(['/usr/bin/google-chrome','/usr/bin/opera']):
            name,pwd=accounts[i]
            browser=pw.chromium.launch(executable_path=exe,headless=True,args=['--disable-dev-shm-usage'])
            page=browser.new_page(ignore_https_errors=True,viewport=dict(width=1480,height=920))
            page.set_default_timeout(6000)
            lang_of=lambda:page.locator("html").get_attribute("lang")
            def visit(path):
                reply=page.goto(base+path)
                assert reply.status==200 and urlsplit(page.url).path==path
            visit('/login/')
            page.locator('input[name=username]').fill(name)
            page.locator('input[name=password]').fill(pwd)
            page.locator('input[name=password]').press('Enter')
            page.wait_for_url(lambda url:'/login/' not in url)
            for lang,prefix,about,toggle,support in [('kk','/kk','Sellrum туралы','Жеке кабинет','Қолдау'),
                                                    ('ru','','О Sellrum','Кабинет','Поддержка')]:
                def click_css(selector):
                    with page.expect_navigation(wait_until='load') as nav:
                        page.locator(selector).click()
                    assert nav.value.status==200
                click_css('#public-menu a[lang='+lang+']')
                assert lang_of()==lang
                case=dict(browser=exe,lang=lang)
                toggle_text=page.locator('#public-info-toggle').inner_text()
                link_text=page.locator('a[href="/manager/support/"]').inner_text()
                assert page.get_by_role('link',name=about,exact=True).is_visible()
                click_css('#public-menu a[href$="/about/"]')
                path=urlsplit(page.url).path
                article_lang=lang_of()
                click_css('#public-menu .account a')
                back=lang_of()
                visit('/workspace/')
                disk=lang_of()
                visit('/chat/connect/')
                connection=lang_of()
                wrong=[k for k,val in dict(toggle=toggle_text==toggle,support=link_text==support,
                    route=path==prefix+'/about/',article=article_lang==lang,back=back==lang,
                    disk=disk==lang,connection=connection==lang).items() if not val]
                if wrong:errors.append((exe,lang,wrong))
                event('roundtrip',**case,toggle=toggle_text,support=link_text,route=path,
                    article=article_lang,back=back,disk=disk,connection=connection,wrong=wrong)
                for p in original:
                    expected=p if lang=='ru' else translated[p['key']]
                    visit(prefix+p['url'])
                    assert lang_of()==lang and page.locator('h1').inner_text()==expected['h1']
                    assert page.locator('#public-language-links [aria-current=true]').get_attribute('lang')==lang
                    assert page.locator('#public-info-content .lead').inner_text()==expected['lead']
                    assert page.locator('#public-menu .account a').get_attribute('href')=='/?lang='+lang
                event('catalog',**case,checked=len(original))
                visit('/')
            browser.close()
    event('result',status='FAIL' if errors else 'PASS',differences=errors)
    if errors:raise SystemExit(1)

with tempfile.TemporaryDirectory() as d,socket.socket() as sock:
    sock.bind(('127.0.0.1',0))
    examine(Path(d),sock)
