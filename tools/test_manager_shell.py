"""Real loopback Django/browser smoke checks. No marketplace/model calls."""
import argparse
import email
import email.policy
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from playwright.sync_api import sync_playwright

parser=argparse.ArgumentParser()
parser.add_argument('--django-python', required=True)
parser.add_argument('--evidence', required=True)
parser.add_argument('--port', type=int, default=18764)
args=parser.parse_args()
root=Path(__file__).resolve().parents[1]
evidence=Path(args.evidence).resolve()
evidence.mkdir(mode=0o700, parents=True, exist_ok=False)
outbox=evidence/'outbox'
outbox.mkdir(mode=0o700)
os.umask(0o077)
origin=f'http://127.0.0.1:{args.port}'
env={k:v for k,v in os.environ.items() if not k.startswith('PLUGIN_')}
env.update(PYTHONDONTWRITEBYTECODE='1',DJANGO_SETTINGS_MODULE='seller_plugin.settings',
           PLUGIN_DJANGO_SECRET=secrets.token_urlsafe(48),PLUGIN_DB_PATH=str(evidence/'preview.sqlite3'),
           PLUGIN_LOOPBACK_STAGE='1',PLUGIN_ALLOWED_HOSTS='127.0.0.1',
           PLUGIN_PUBLIC_ORIGIN=origin,PLUGIN_PUBLIC_SITE_ENABLED='1',
           PLUGIN_PUBLIC_SITE_INDEXABLE='0',PLUGIN_CUSTOMER_SIGNUP_ENABLED='1',
           PLUGIN_STAGE_OUTBOX=str(outbox))
run_id=evidence.name
results=[]
pages=json.loads((root/'seller_plugin/public_site_catalog.json').read_text())
def record(id_,case,ok,detail):
    results.append(dict(id=id_,case=case,status='PASS' if ok else 'FAIL',observed=detail))
    print(id_,case,results[-1]['status'],flush=True)
    if not ok: raise AssertionError(f'{id_}: {case}: {detail}')
def manage(*a):
    r=subprocess.run([args.django_python,'-m','django',*a],cwd=root,env=env,capture_output=True,text=True)
    if r.returncode: raise RuntimeError(f'Django {a[0]} failed: {r.stderr[-600:]}')
    return r.stdout
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*a,**kw):return None
opener=urllib.request.build_opener(NoRedirect())
def http(path):
    try:
        with opener.open(origin+path,timeout=10) as r:return r.status,dict(r.headers),r.read().decode()
    except urllib.error.HTTPError as e:return e.code,dict(e.headers),e.read().decode()
def start(flag):
    env['PLUGIN_PUBLIC_SITE_ENABLED']=str(flag)
    log=(evidence/f'server-{flag}.log').open('w')
    proc=subprocess.Popen([args.django_python,'-m','django','runserver',f'127.0.0.1:{args.port}','--noreload'],cwd=root,env=env,stdout=log,stderr=subprocess.STDOUT)
    for _ in range(100):
        if proc.poll() is not None:
            log.close()
            raise RuntimeError('Preview process exited')
        try:
            if http('/login/')[0]==200:return proc,log
        except (OSError,urllib.error.URLError):pass
        time.sleep(.15)
    proc.terminate();proc.wait(timeout=10);log.close()
    raise RuntimeError('Preview not reachable')
def stop(pair):
    proc,log=pair
    if proc.poll() is None:proc.terminate()
    proc.wait(timeout=15)
    log.close()
def login(page,username,password):
    page.goto(origin+'/login/')
    page.locator('input[name=username]').fill(username)
    page.locator('input[name=password]').fill(password)
    page.locator('form button[type=submit]').click()
    page.wait_for_url(origin+'/')
def signup(page,username,password):
    page.goto(origin+'/register/')
    page.locator('input[name=email]').fill(username)
    page.locator('form button[type=submit]').click()
    page.wait_for_url('**/register/sent/')
    link=None
    for f in outbox.iterdir():
        msg=email.message_from_bytes(f.read_bytes(),policy=email.policy.default)
        body=msg.get_body(preferencelist=('plain',))
        text=body.get_content() if body else msg.get_content()
        found=re.search(r'http://127\.0\.0\.1:'+str(args.port)+r'/register/confirm/[^\s]+',text)
        if found:link=found.group(0);break
    if not link:raise AssertionError('Activation link missing in real file mail transport')
    page.goto(link)
    page.wait_for_url('**/register/confirm/')
    page.locator('input[name=new_password1]').fill(password)
    page.locator('input[name=new_password2]').fill(password)
    page.locator('form button[type=submit]').click()
    page.wait_for_url('**/login/')
def check_member(page,browser_name):
    p=page.locator('body')
    record('UI-P1-02',browser_name+' authenticated shell',p.get_attribute('data-manager-mode')=='member',page.url)
    record('UI-P1-02',browser_name+' manager title',page.locator('#public-chat-heading').inner_text().strip()=='Менеджер Sellrum','shared manager panel')
    record('UI-P1-02',browser_name+' actual form and disabled model',page.locator('.cabinet-content input[name=secret]').count()==1 and page.locator('#guest-question').is_disabled(),'original connection form, no generation')
    page.screenshot(path=str(evidence/f'{browser_name}-member-desktop.png'))
    page.locator('#guest-theme').click()
    record('UI-P1-02',browser_name+' theme',page.locator('html').get_attribute('data-appearance')=='dark','dark')
    page.set_viewport_size({'width':390,'height':844})
    page.reload()
    page.locator('#public-chat-toggle').click()
    record('UI-P1-02',browser_name+' mobile chat',page.locator('#public-chat-pane').is_visible(),'chat panel')
    page.locator('#public-info-toggle').click()
    record('UI-P1-02',browser_name+' mobile cabinet',page.locator('#public-info-pane').is_visible() and page.locator('.cabinet-content input[name=secret]').is_visible(),'cabinet form')
    record('UI-P1-02',browser_name+' no horizontal overflow',page.evaluate('document.documentElement.scrollWidth <= innerWidth'),'390px viewport')
    page.screenshot(path=str(evidence/f'{browser_name}-member-mobile.png'))
    page.locator('#public-menu-toggle').click()
    page.locator('#public-menu a[lang=kk]').click()
    page.wait_for_load_state()
    record('UI-P1-02',browser_name+' kk cabinet',page.locator('html').get_attribute('lang')=='kk','language preserved')
    page.locator('#public-menu-toggle').click()
    page.locator('#public-menu a[lang=ru]').click()
    page.wait_for_load_state()
    record('UI-P1-02',browser_name+' ru cabinet',page.locator('html').get_attribute('lang')=='ru','language preserved')
    page.locator('#public-menu-toggle').click()
    page.locator('#public-menu form[action="/logout/"] button').click()
    page.wait_for_url('**/login/')
    page.goto(origin+'/')
    record('UI-P1-02',browser_name+' logout returns public',page.locator('body').get_attribute('data-manager-mode')=='public','member UI inaccessible after logout')
username='manager-shell-test@example.invalid'
password=secrets.token_urlsafe(30)
pair=None
failure=None
try:
    check=manage('check')
    record('UI-P1-01','django check','no issues' in check.lower(),check.strip())
    manage('migrate','--noinput')
    pair=start(1)
    for item in pages:
        status,headers,body=http(item['url'])
        record('UI-P1-01',item['url'],status==200 and 'noindex' in body and '<h1>' in body and 'id="public-chat-pane"' in body,f'HTTP {status}')
    status,headers,body=http('/workspace/')
    record('UI-P1-01','guest workspace access',status in (301,302,303,307,308) and '/login/' in headers.get('Location',''),f'HTTP {status}')
    with sync_playwright() as pw:
        for idx,(name,executable) in enumerate([('Chromium','/usr/bin/google-chrome'),('Opera','/usr/bin/opera')]):
            browser=pw.chromium.launch(executable_path=executable,headless=True,args=['--no-sandbox','--disable-dev-shm-usage'])
            try:
                page=browser.new_page(viewport={'width':1440,'height':900})
                page.goto(origin+'/')
                record('UI-P1-01',name+' guest shell',page.locator('body').get_attribute('data-manager-mode')=='public' and page.locator('#guest-question').is_disabled(),'public panel, model disabled')
                if idx==0:
                    signup(page,username,password)
                    record('UI-P1-01','real registration and activation',page.url.endswith('/login/'),'file mail transport and actual account activation')
                login(page,username,password)
                check_member(page,name)
            finally:browser.close()
    stop(pair);pair=None
    pair=start(0)
    status,headers,_=http('/')
    record('UI-P1-03','feature off guest redirects',status in (301,302,303,307,308) and '/login/' in headers.get('Location',''),f'HTTP {status}')
    record('UI-P1-03','feature off public URL',http('/about/')[0]==404,'HTTP 404')
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path='/usr/bin/google-chrome',headless=True,args=['--no-sandbox','--disable-dev-shm-usage'])
        try:
            page=browser.new_page(viewport={'width':1440,'height':900})
            login(page,username,password)
            record('UI-P1-03','legacy real login and form',page.locator('#public-chat-pane').count()==0 and page.locator('input[name=secret]').count()==1,'original cabinet available')
        finally:browser.close()
except Exception as e:
    failure=type(e).__name__+': '+str(e)[:350]
    print('FAIL',failure,flush=True)
finally:
    if pair:stop(pair)
    receipt=dict(run_id=run_id,utc=datetime.now(timezone.utc).isoformat(),baseline=subprocess.check_output(['git','rev-parse','HEAD'],cwd=root,text=True).strip(),scope='partial UI smoke; no live model or marketplace calls; not full acceptance',observations=results,failure=failure)
    (evidence/'receipt.json').write_text(json.dumps(receipt,ensure_ascii=False,indent=2)+'\n')
    print('RESULT',json.dumps({'PASS':sum(r['status']=='PASS' for r in results),'FAIL':sum(r['status']=='FAIL' for r in results),'failure':failure,'evidence':str(evidence)},ensure_ascii=False),flush=True)
if failure:raise SystemExit(1)
