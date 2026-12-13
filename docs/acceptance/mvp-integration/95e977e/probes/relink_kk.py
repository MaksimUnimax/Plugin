"""On the new Full QA instance only. Exercise a fresh empty invitation over HTTPS."""
import os, json, time, secrets, django
from pathlib import Path
from hashlib import sha256
from datetime import datetime
from probe_disk import Client, event, session, HiddenFields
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
def grant_localized(s, origin):
    import base64
    from urllib.parse import urlsplit, parse_qs
    from seller_plugin.direct_oauth import CALLBACK
    metadata = s.get(origin + "/.well-known/oauth-authorization-server", timeout=8).json()
    with session(s.verify) as app:
        client = app.post(metadata["registration_endpoint"], json={
            "redirect_uris": [CALLBACK], "grant_types": ["authorization_code", "refresh_token"],
            "token_endpoint_auth_method": "none", "response_types": ["code"],
            "client_name": "Sellrum disk acceptance",
        }, timeout=8)
        assert client.status_code == 201
        key = client.json()["client_id"]
        verifier = secrets.token_urlsafe(48)
        state = secrets.token_urlsafe(32)
        challenge = base64.urlsafe_b64encode(sha256(verifier.encode()).digest()).decode().rstrip("=")
        auth = metadata["authorization_endpoint"]
        page = s.get(auth, params={
            "client_id": key, "redirect_uri": CALLBACK, "resource": origin + "/mcp",
            "state": state, "response_type": "code", "code_challenge": challenge,
            "code_challenge_method": "S256", "scope": "sellrum offline_access",
        }, timeout=8)
        present="Sellrum файлдары мен оқшауланған ортасын ChatGPT-ге қосыңыз." in page.text
        event("consent",http=page.status_code,language="kk",expected_text=present)
        assert page.status_code==200 and present
        approved = s.post(auth, headers={"Origin": origin},
                          data={**HiddenFields(page.text).fields, "allow": "true"},
                          timeout=8, allow_redirects=False)
        assert approved.status_code == 302
        params = parse_qs(urlsplit(approved.headers["Location"]).query)
        assert params["state"] == [state]
        result = app.post(metadata["token_endpoint"], data={
            "grant_type": "authorization_code", "code": params["code"][0], "code_verifier": verifier,
            "client_id": key, "redirect_uri": CALLBACK, "resource": origin + "/mcp",
        }, timeout=8)
        assert result.status_code == 200
        return result.json()["access_token"]



import re
from seller_plugin.direct_oauth import cabinet_connection_status
from seller_plugin.models import StageIdentity
with session(cert) as s:
    site=host+'/'+ROUTE
    form=s.get(site,timeout=10)
    login=s.post(site,headers={'Origin':host},data={**HiddenFields(form.text).fields,'invitation':phrase},timeout=10)
    del phrase
    assert login.status_code==200 and login.url==host+'/workspace/'
    pending.refresh_from_db()
    owner=pending.owner_id
    assert owner and not pending.owner.is_staff
    def cabinet(state,receipt=None):
        for lang,title in [('ru','Подключение ChatGPT'),('kk','ChatGPT қосылымы')]:
            page=s.get(host+'/chat/connect/?lang='+lang,timeout=10)
            assert page.status_code==200 and title in page.text
            assert 'data-state="'+state+'"' in page.text
            assert not receipt or receipt in page.text
            assert 'mcp-self-check-prompt' in page.text and 'sellrum_onboarding_check' in page.text
            assert ('Политика рабочего пространства' if lang=='ru' else 'Жұмыс кеңістігінің саясаты') in page.text
            event('cabinet',lang=lang,state=state,receipt=receipt,http=page.status_code)
        return page
    assert cabinet_connection_status(owner)=='unlinked'
    cabinet('unlinked')
    def unlink(receipt):
        page=cabinet('connected',receipt)
        targets=re.findall('action="(/chat/connect/[0-9a-f-]{36}/revoke/)"',page.text)
        assert len(targets)==1 and pending.owner_id==owner
        response=s.post(host+targets[0],headers={'Origin':host},data={'csrfmiddlewaretoken':HiddenFields(page.text).fields['csrfmiddlewaretoken']},timeout=10)
        assert response.status_code==200 and 'data-notice="revoked"' in response.text
        assert cabinet_connection_status(owner)=='unlinked'
        event('revoke',http=response.status_code,confirmed=True)
        cabinet('unlinked')
    a=grant_localized(s,host)
    cabinet('pending')
    c=Client(host,cert,a,'first')
    c.usage(0)
    created=c.call('create_workspace_file',name='WORKSPACE-CONTRACT.md',content=original.decode())
    assert created['created'] and created['file']['sha256']==sha256(original).hexdigest()
    fid=created['file']['id']
    before=c.call('read_workspace_file',file_id=fid)
    assert before['content'].encode()==original
    c.session.close()
    unlink(before['request_id'])
    b=grant_localized(s,host)
    cabinet('pending')
    second=Client(host,cert,b,'new')
    after=second.call('read_workspace_file',file_id=fid)
    assert after['file']==before['file'] and after['content'].encode()==original
    assert cabinet_connection_status(owner)=='linked'
    cabinet('connected',after['request_id'])
    second.usage(len(original))
    second.call('delete_workspace_file',file_id=fid,revision=1)
    final=second.call('get_storage_usage')
    assert final['used_bytes']==0
    second.session.close()
    unlink(final['request_id'])
    event('complete',same_file=True,same_owner=True,final_bytes=0,final_state='unlinked',file_id=fid,sha256=sha256(original).hexdigest())
