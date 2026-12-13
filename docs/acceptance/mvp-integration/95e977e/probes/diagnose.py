"""Only brand new, unowned Full QA accounts. Do not retain URL fragments."""
import json,re,sys,subprocess
from datetime import datetime,timezone
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright
from pathlib import Path
from uuid import uuid4
base='https://sellrum-full-qa.78-17-68-165.sslip.io'
run=uuid4().hex
def event(tag,**d):
    print(json.dumps(dict(time=datetime.now(timezone.utc).isoformat(),step=tag,run=run,**d),ensure_ascii=False),flush=True)
def browser_access(pw,exe):
    created=subprocess.run(['/bin/sh',str(Path(__file__).with_name('enroll.sh'))],stdout=subprocess.PIPE,timeout=20,check=True)
    url=created.stdout.decode().splitlines()[-1]
    assert url.startswith(base+'/register/confirm/full/once/#') and len(urlparse(url).fragment)==43
    browser=pw.chromium.launch(headless=True,executable_path=exe)
    try:
        for i in [0]:
            ctx=browser.new_context()
            page=ctx.new_page()
            page.set_default_timeout(10000)
            res=page.goto(url)
            assert res.status==200 and '#' not in page.url
            assert not page.locator('input[type=password]').count()
            with page.expect_response(lambda r:r.request.method=='POST' and '/register/confirm/full/once/' in r.url) as reply:
                page.get_by_role('button',name='Войти в Sellrum Full QA').click()
            page.wait_for_load_state('load')
            code=reply.value.status
            text=page.locator('body').inner_text()
            path=urlparse(page.url).path
            event('redeem',browser=exe,attempt=i+1,http=code,route=path,workspace='Мои файлы' in text)
            if i==0:assert code==302 and path=='/workspace/' and 'Мои файлы' in text
            else:assert code==410 and 'уже использована' in text
            for lang in ('ru','kk'):
                resp=page.goto(base+'/chat/connect/?lang='+lang)
                assert resp.status==200 and page.locator('[data-state=unlinked]').is_visible()
                prompt=page.locator('#mcp-self-check-prompt').input_value()
                assert all(k in prompt for k in ('sellrum_onboarding_check','request_id','status'))
                section=page.locator('section[aria-labelledby=mcp-self-check] details')
                section.locator('summary').click()
                topics=section.locator('dt').all_inner_texts()
                tips=section.locator('dd').all_inner_texts()
                assert len(topics)==len(tips)==3 and all(t.strip() for t in tips)
                assert 'OAuth' in tips[0] and 'OAuth' in tips[1] and 'MCP' in tips[2]
                assert section.locator('dd').last.is_visible()
                event('diagnostic',browser=exe,lang=lang,topics=topics,visible=True,help_count=3,selfcheck=True,http=resp.status)
            ctx.close()
    finally:browser.close()
with sync_playwright() as pw:
 for exe in ['/usr/bin/google-chrome','/usr/bin/opera']:
    try:browser_access(pw,exe)
    except Exception as exc:
        event('failed',browser=exe,kind=type(exc).__name__)
        sys.exit(1)
event('complete',browsers=2)
