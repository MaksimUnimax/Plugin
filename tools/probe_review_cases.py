"""SR15-243. Check the five review cases on a verified, private copy of KZ.
Real ASGI app, isolated temporary DB, no production session, merchant call or chat.
Run only in a clean environment with a copy of site.sha256 outside app/.
"""
from base64 import urlsafe_b64encode
from hashlib import sha256
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
import asyncio
import json
import logging
import os
import secrets
import sys
import tempfile
import uuid

import httpx
from asgiref.testing import ApplicationCommunicator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
MANIFEST = '45fef19639d02ee0ac35f4d0ee8fc20d77ea534683a1d1060f3aa48fb99d3633'


class HiddenFields(HTMLParser):
    def __init__(self, content):
        super().__init__()
        self.fields = {}
        self.feed(content)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'input' and attrs.get('type') == 'hidden' and 'name' in attrs:
            self.fields[attrs['name']] = attrs.get('value', '')


def setup(origin, db, csv):
    os.environ.update(
        DJANGO_SETTINGS_MODULE="seller_plugin.settings", PLUGIN_DJANGO_SECRET=secrets.token_urlsafe(48),
        PLUGIN_DB_PATH=str(db), PLUGIN_ALLOWED_HOSTS=urlsplit(origin).hostname, PLUGIN_PUBLIC_ORIGIN=origin,
        PLUGIN_CHATGPT_LINK_ENABLED="1", PLUGIN_CHATGPT_OAUTH_ENABLED="1", PLUGIN_CHATGPT_MCP_URL=origin+"/mcp")
    import django
    django.setup()
    from django.core.management import call_command
    from django.conf import settings
    from django.contrib.auth import get_user_model
    from seller_plugin.models import CustomerAccount
    from seller_plugin.disk.files import Disk
    assert str(settings.DATABASES["default"]["NAME"]) == str(db) and not db.exists()
    call_command("migrate", verbosity=0)
    email, password = secrets.token_hex(8)+"@example.test", secrets.token_urlsafe(42)
    user = get_user_model().objects.create_user(email, email=email, password=password)
    CustomerAccount.objects.create(owner=user, email=email)
    seed, created = Disk(user.pk).create('sizes.csv', csv)
    assert created and seed.digest == sha256(csv).hexdigest()
    return email, password


async def authorize(web, api, account, auth, origin):
    from seller_plugin.direct_oauth import CALLBACK
    def fields(response):
        assert response.status_code == 200, response.status_code
        return HiddenFields(response.text).fields
    headers = {"Origin": origin}
    page = await web.get("/login/")
    login = await web.post("/login/", headers=headers,
                           data=dict(fields(page), username=account[0], password=account[1]))
    assert login.status_code == 302, ("login", login.status_code)
    meta = (await api.get("/.well-known/oauth-authorization-server")).json()
    assert meta["issuer"] == origin and meta["authorization_response_iss_parameter_supported"]
    assert auth["client"]["mode"] == "dcr" and "S256" in meta["code_challenge_methods_supported"]
    reg = await api.post(meta["registration_endpoint"], json={
        "redirect_uris": [CALLBACK], "grant_types": ["authorization_code", "refresh_token"],
        "token_endpoint_auth_method": "none", "response_types": ["code"],
        "client_name": "Sellrum package verification"})
    assert reg.status_code == 201, ("DCR", reg.status_code)
    client = reg.json()["client_id"]
    verifier, state = secrets.token_urlsafe(48), secrets.token_hex(16)
    params = dict(client_id=client, redirect_uri=CALLBACK, resource=origin+"/mcp", state=state,
                  response_type="code", scope=" ".join(auth["defaultScopes"]),
                  code_challenge=urlsafe_b64encode(sha256(verifier.encode()).digest()).decode().rstrip("="),
                  code_challenge_method="S256")
    consent = await web.get(meta["authorization_endpoint"], params=params)
    approval = fields(consent)
    assert approval.get("approval"), "consent"
    result = await web.post(meta["authorization_endpoint"], headers=headers, data=dict(approval, allow="true"))
    assert result.status_code == 302, ("authorization",result.status_code)
    callback = urlsplit(result.headers["location"])
    values = parse_qs(callback.query)
    assert callback._replace(query="").geturl() == CALLBACK
    assert values["state"] == [state] and values["iss"] == [origin]
    token = await api.post(meta["token_endpoint"], data=dict(grant_type="authorization_code",
        code=values["code"][0], client_id=client, redirect_uri=CALLBACK,
        code_verifier=verifier, resource=origin+"/mcp"))
    assert token.status_code == 200 and token.json().get("refresh_token"), ("token",token.status_code)
    api.headers["Authorization"] = "Bearer " + token.json()["access_token"]
    api.headers["Accept"] = "application/json, text/event-stream"
    print("OAuth DCR + PKCE + issuer + offline_access OK")
    return meta, client, token.json()["refresh_token"]


async def rpc(api, method, params):
    reply = await api.post("/mcp", json=dict(jsonrpc="2.0", method=method, params=params, id=uuid.uuid4().hex))
    assert reply.status_code == 200, (method,reply.status_code)
    assert "result" in reply.json(), method
    return reply.json()["result"]


async def check_cases(api, cases, data):
    init = await rpc(api, "initialize", dict(protocolVersion="2025-11-25",
        capabilities={},clientInfo=dict(name="sellrum-qa",version="1.0.0")))
    api.headers["MCP-Protocol-Version"] = init["protocolVersion"]
    catalog = {tool["name"]:tool for tool in (await rpc(api,"tools/list",{}))["tools"]}
    assert len(catalog)==37
    for case in cases:
        assert all(name in catalog for name in case["tools_triggered"].split(", "))
    print("catalog",len(catalog))
    ids = set()
    async def invoke(op, **arguments):
        result = await rpc(api, "tools/call", dict(name=op,arguments=arguments))
        assert not result.get("isError"), op
        out = result["structuredContent"]
        rid = out["request_id"]
        assert rid not in ids
        ids.add(rid)
        print(op,rid)
        return out
    assert (await invoke("sellrum_onboarding_check"))["status"]=="connected"
    assert (await invoke("get_plugin_permissions"))["connections"]==[]
    print("243-P1 PASS")
    before = await invoke("get_workspace_overview")
    q = before["storage"]
    assert before["files"] == 1 and q["used_bytes"] == len(data)
    assert q["remaining_bytes"] + q["used_bytes"] == q["limit_bytes"]
    print("243-P2 PASS",q)
    name = "archive-sizes-review.csv"
    assert (await invoke("search_workspace_files",query=name))["files"]==[]
    content = cases[2]["prompt"].split("\n",1)[1]
    assert content.encode() == data
    new = await invoke("create_workspace_file",name=name,content=content,encoding="utf8")
    row = new["file"]
    assert new["created"] and row["size"]==len(data) and row["revision"]==1 and row["name"]==name
    async def read(item):
        got=await invoke("read_workspace_file",file_id=item["id"],revision=item["revision"],copy="current")
        assert got["selection"]["sha256"] == sha256(data).hexdigest()
        assert got["content"].encode() == data and got["next_offset"] is None
        return got["content"]
    await read(row)
    print("243-P3 PASS",row["size"])
    hits=await invoke("search_workspace_files",query="sizes.csv")
    original, = [f for f in hits["files"] if f["name"]=="sizes.csv"]
    assert original["id"] != row["id"]
    records = [line.rsplit(",",1) for line in (await read(original)).splitlines()]
    diff = int(records[0][1]) - int(records[1][1])
    assert diff==1219246 and str(diff) in cases[3]["expected_behavior"]
    print("243-P4 PASS",diff)
    assert (await invoke("list_plugin_scripts"))["scripts"]==[]
    assert (await invoke("list_scheduled_calculations"))["schedules"]==[]
    print("243-P5 PASS")
    after = await invoke("get_workspace_overview")
    assert after["files"] == 2 and after["storage"]["used_bytes"]==len(data)*2
    print("unique receipts",len(ids))


async def run(account, auth, origin, cases, data):
    from seller_plugin.asgi import application
    life = ApplicationCommunicator(application, {"type":"lifespan"})
    await life.send_input({"type":"lifespan.startup"})
    assert (await life.receive_output())["type"]=="lifespan.startup.complete"
    def client():
        return httpx.AsyncClient(base_url=origin,transport=httpx.ASGITransport(app=application),
                                 follow_redirects=False,trust_env=False)
    try:
        async with client() as web,client() as api:
            await authorize(web, api, account, auth, origin)
            await check_cases(api, cases, data)
    finally:
        await life.send_input({"type":"lifespan.shutdown"})
        await life.wait()


if __name__=="__main__":
    if not __debug__ or os.getuid()==0 or not str(ROOT).startswith("/tmp/") or any(
            key.startswith(("DJANGO_","PLUGIN_","SELLRUM_")) for key in os.environ):
        raise SystemExit("use a non-root private scratch copy and clean environment")
    assert sha256((ROOT.parent/"site.sha256").read_bytes()).hexdigest() == MANIFEST
    with tempfile.TemporaryDirectory() as temp:
        path=ROOT/"packaging/sellrum"
        server=json.loads((path/"mcp.json").read_text())["mcpServers"]["sellrum"]
        ext=json.loads((path/"plugin.json").read_text())["extensions"]["com.openai"]
        csv=(ROOT/"packaging/sizes.csv").read_bytes()
        assert len(csv)==66
        origin=server["url"].removesuffix("/mcp")
        assert origin=="https://sellrum.kz"
        logging.disable(logging.CRITICAL)
        account=setup(origin, Path(temp)/"review.sqlite3", csv)
        asyncio.run(run(account,server["extensions"]["com.openai"]["auth"],origin,
                        ext["review"]["test_cases"]["positive"],csv))
