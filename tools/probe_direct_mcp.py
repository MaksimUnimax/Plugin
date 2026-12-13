"""Run a local HTTPS OAuth and Streamable HTTP MCP smoke test."""

import asyncio
import base64
from datetime import datetime, timezone
import hashlib
import json
from html import escape
from html.parser import HTMLParser
import os
from pathlib import Path
import re
import secrets
import socket
import sqlite3
import ssl
import subprocess
import tempfile
from threading import Thread
import time
from urllib.parse import parse_qs, urlsplit

import httpx
from jsonschema import Draft202012Validator
import requests
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


class HiddenFields(HTMLParser):
    def __init__(self, content):
        super().__init__()
        self.fields = {}
        self.feed(content)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "input" and attrs.get("type") == "hidden" and "name" in attrs:
            self.fields[attrs["name"]] = attrs.get("value", "")


def check_contract(instructions, tools):
    """Check all published tool schemas, including any additions."""
    assert instructions and "Sellrum" in instructions
    assert len({t.name for t in tools}) == len(tools)
    for tool in tools:
        assert tool.description and tool.annotations, tool.name
        flags = tool.annotations
        assert all(type(v) is bool for v in (
            flags.readOnlyHint, flags.destructiveHint, flags.openWorldHint)), tool.name
        assert not (flags.readOnlyHint and flags.destructiveHint), tool.name
        assert tool.inputSchema.get("type") == "object", tool.name
        Draft202012Validator.check_schema(tool.inputSchema)
        if tool.outputSchema is not None:
            Draft202012Validator.check_schema(tool.outputSchema)
        assert tool.inputSchema.get("additionalProperties") is False
    by_name = {t.name: t for t in tools}
    for name in ("update_workspace_file", "restore_workspace_file", "rename_workspace_file",
                 "delete_workspace_file", "preview_user_tool", "stop_scheduled_calculation",
                 "send_telegram_notification", "update_user_tool_draft", "restore_user_tool_version",
                 "delete_user_tool", "marketplace_request", "run_plugin_calculation",
                 "run_plugin_saved_calculation", "schedule_saved_calculation"):
        assert by_name[name].annotations.destructiveHint, name
    for name in ("save_attached_file", "save_attached_files", "save_attached_pdf", "save_attached_png",
                 "create_workspace_file", "create_custom_tool"):
        hints = by_name[name].annotations
        assert not hints.readOnlyHint and not hints.destructiveHint, name
    assert {t.name for t in tools if t.annotations.openWorldHint} == {
        "marketplace_request", "run_plugin_calculation", "run_plugin_saved_calculation",
        "schedule_saved_calculation"}
    assert not {"read_marketplace", "get_marketplace_api_reference"} & by_name.keys()
    assert set(by_name["marketplace_request"].inputSchema["properties"]) == {"key_id", "method", "path", "options"}
    assert "preview" in by_name["run_plugin_calculation"].inputSchema["properties"]
    assert set(by_name["delete_workspace_file"].inputSchema["properties"]) == {"file_id", "revision"}
    assert {"get_workspace_overview", "get_storage_usage", "get_usage_summary",
            "schedule_saved_calculation", "list_scheduled_calculations", "read_scheduled_calculation",
            "stop_scheduled_calculation", "get_telegram_connection_status", "send_telegram_notification",
            "get_cloud_event_status"} <= by_name.keys()
    print("MCP schema check", len(tools), flush=True)


async def exercise(client, session, resource, store):
    import sys
    from uuid import uuid4

    async def invoke(name, /, **params):
        reply = await session.call_tool(name, params)
        if reply.isError:
            raise AssertionError(name + " failed: " + reply.content[0].text[:110])
        obj = reply.structuredContent
        print("OK", name, obj.get("request_id", ""), flush=True)
        return obj

    async def denied(name, **params):
        reply = await session.call_tool(name, params)
        assert reply.isError, name
        if "chat_id" in params:
            assert "chat_id" in reply.content[0].text and "telegram_not_linked" not in reply.content[0].text
            print("recipient injection rejected before delivery", flush=True)
        print("denied", name, reply.content[0].text[:75], flush=True)

    rpc = {"jsonrpc": "2.0", "id": 17, "method": "events/list", "params": {}}
    listed = await client.post(resource, json=rpc)
    assert listed.status_code == 200 and listed.json()["result"]["events"][0]["name"] == "script.completed"
    async def rejected_subscription(secret, url):
        bad = await client.post(
            resource,
            json={
                **rpc,
                "method": "events/subscribe",
                "params": {
                    "name": "script.completed",
                    "arguments": {},
                    "delivery": {"mode": "webhook", "url": url, "secret": secret},
                },
            },
        )
        assert bad.status_code == 200 and "error" in bad.json()
        return bad.json()["error"]

    def secret_of(length):
        return "whsec_" + base64.b64encode(secrets.token_bytes(length)).decode("ascii")

    # Never attempt delivery, including in the regression run on the old build.
    loopback = "https://127.0.0.1/"
    errors = []
    for secret in [secret_of(23), secret_of(65), secret_of(32)[6:], "whsec_%%%%", None]:
        errors.append((await rejected_subscription(secret, loopback))["code"])
    print("rejected signing key codes", errors, flush=True)
    assert errors == [-32602] * 5
    for length in (24, 64):
        for url in (loopback, "http://chatgpt.com/", "https://chatgpt.com@127.0.0.1/", "https://chatgpt.com.invalid/"):
            denied_url = await rejected_subscription(secret_of(length), url)
            assert denied_url["code"] == -32015 and denied_url["data"]["reason"] == "invalid_callback"
    print("events/list, signing key boundaries and 8 invalid destinations OK", flush=True)
    cloud = await invoke("get_cloud_event_status")
    assert cloud["event"] == "script.completed" and not cloud["subscriptions"] and not cloud["deliveries"]
    listing = await invoke("list_workspace_files")
    assert "quota" in listing
    # The caller supplies its task through the test client. Test fixtures never
    # dictate the method, source, order or arguments of a seller operation.
    from core_client import serve
    grants = (await invoke("get_plugin_permissions"))["connections"]
    assert not await serve(session, grants, client_state)
    jobs = (await invoke("list_scheduled_calculations"))["schedules"]
    assert any(job["revision"] == 3 and job["active"] for job in jobs)


async def script_call(resource, cert, token, operation, *, deny=None, **args):
    context = ssl.create_default_context(cafile=cert)
    async with httpx.AsyncClient(
        verify=context, headers={"Authorization": "Bearer " + token}, trust_env=False, timeout=10
    ) as client:
        async with streamable_http_client(resource, http_client=client) as (r, w, _):
            async with ClientSession(r, w) as session:
                await session.initialize()
                result = await session.call_tool(operation, args)
                if deny is not None:
                    assert result.isError and deny in result.content[0].text
                    print("expected refusal", operation, deny, flush=True)
                    return
                assert not result.isError, operation
                print("history check", operation, result.structuredContent["request_id"], flush=True)
                return result.structuredContent


client_state = {}


async def check_tool(resource, cert, token, expected_keys=None, extended=False):
    context = ssl.create_default_context(cafile=cert)
    async with httpx.AsyncClient(
        verify=context,
        headers={"Authorization": "Bearer " + token},
        trust_env=False,
        timeout=60 if os.getenv('SELLRUM_LOGIC_PROBE') else 10,
    ) as client:
        async with streamable_http_client(resource, http_client=client) as (
            read,
            write,
            _,
        ):
            async with ClientSession(read, write) as session:
                initialized = await session.initialize()
                tools = await session.list_tools()
                assert {tool.name for tool in tools.tools} >= {
                    "marketplace_request",
                    "list_plugin_scripts",
                    "create_custom_tool",
                    "read_user_tool",
                    "delete_user_tool",
                    "update_user_tool_draft",
                    "preview_user_tool",
                    "restore_user_tool_version",
                    "run_plugin_calculation",
                    "run_plugin_saved_calculation",
                    "list_workspace_files",
                    "search_workspace_files",
                    "read_workspace_file",
                    "export_workspace_data",
                    "download_workspace_file",
                    "save_attached_png",
                    "save_attached_pdf",
                    "save_attached_file",
                    "save_attached_files",
                    "create_workspace_file",
                    "update_workspace_file",
                    "rename_workspace_file",
                    "restore_workspace_file",
                    "delete_workspace_file",
                    "sellrum_onboarding_check",
                    "get_plugin_permissions",
                    "get_store_capabilities",
                }
                check_contract(initialized.instructions, tools.tools)
                assert "events" in initialized.capabilities.model_dump(exclude_none=True)
                reply = await client.post(resource, json={
                    "jsonrpc": "2.0", "id": 73, "method": "events/list", "params": {},
                })
                assert reply.status_code == 200 and reply.json()["id"] == 73
                assert [e["name"] for e in reply.json()["result"]["events"]] == ["script.completed"]
                print("catalog", len(tools.tools), "events/list script.completed", flush=True)
                permissions = await session.call_tool("get_plugin_permissions")
                assert not permissions.isError
                store_report = permissions.structuredContent
                expected_keys = expected_keys or {}
                connections = store_report["connections"]
                assert {k["key_id"]: k["key_revision"] for k in connections} == expected_keys
                assert all(k["current"] and k["authority"] == "marketplace_key" for k in connections)
                assert all(set(k) == {"label", "provider", "key_id", "key_revision", "authority",
                                      "services", "current"} for k in connections)
                assert re.fullmatch("[0-9a-f]{32}", store_report["request_id"])
                print(
                    "MCP store permissions",
                    len(expected_keys),
                    "request",
                    store_report["request_id"],
                    flush=True,
                )
                if os.getenv("SELLRUM_LOGIC_PROBE") in {"core","full","workspace"}:
                    import hashlib
                    wire = [t.model_dump(mode="json",exclude_none=True) for t in tools.tools]
                    print("wire",hashlib.sha256(json.dumps(wire,sort_keys=True).encode()).hexdigest())
                    print("files", (await session.call_tool("list_workspace_files", {})).structuredContent["quota"])
                    print("scripts",len((await session.call_tool("list_plugin_scripts", {})).structuredContent["scripts"]))
                    if os.getenv("SELLRUM_CORE_CLIENT") == "1":
                        from core_client import serve
                        if await serve(session,store_report["connections"],client_state):
                            return None
                elif os.getenv("SELLRUM_LOGIC_PROBE"):
                    raise ValueError("use core, workspace or full with the MCP client")
                if extended:
                    await exercise(client, session, resource, next(iter(expected_keys)))
                received = await session.call_tool("sellrum_onboarding_check")
                assert not received.isError
                result = received.structuredContent
                assert result["status"] == "connected" and re.fullmatch("[0-9a-f]{32}", result["request_id"])
                return result["request_id"]


def run(root, listener):
    from django.core.management import call_command

    origin = f"https://127.0.0.1:{listener.getsockname()[1]}"
    resource = origin + "/mcp"
    os.environ.update(
        {
            "DJANGO_SETTINGS_MODULE": "seller_plugin.settings",
            "PLUGIN_DJANGO_SECRET": secrets.token_urlsafe(48),
            "PLUGIN_DB_PATH": str(root / "cabinet.sqlite3"),
            "PLUGIN_ALLOWED_HOSTS": "127.0.0.1",
            "PLUGIN_PUBLIC_ORIGIN": origin,
            "PLUGIN_LOOPBACK_STAGE": "0",
            "PLUGIN_CUSTOMER_SIGNUP_ENABLED": "0",
            "PLUGIN_CHATGPT_LINK_ENABLED": "1",
            "PLUGIN_CHATGPT_OAUTH_ENABLED": "1",
            "PLUGIN_CHATGPT_MCP_URL": resource,
        }
    )
    if os.getenv("SELLRUM_LOGIC_PROBE") == "full":
        os.environ.update(PLUGIN_PUBLIC_SITE_ENABLED="1", PLUGIN_MANAGER_ENABLED="1",
                          PLUGIN_MANAGER_DATA_ALLOWED="0")
    from seller_plugin.asgi import application
    from seller_plugin.direct_oauth import CALLBACK
    from seller_plugin.models import (
        CustomerAccount,
        DirectMCPReceipt,
        DirectOAuthSelection,
        StageIdentity,
        StoreKey,
    )
    from django.contrib.auth import get_user_model
    from oauth2_provider.models import get_access_token_model

    donor = os.environ.get("SELLRUM_SCOPE_TEST_DB")
    if donor:
        with sqlite3.connect(Path(donor).resolve().as_uri() + "?mode=ro", uri=True) as source:
            with sqlite3.connect(root / "cabinet.sqlite3") as clone:
                source.backup(clone)
                prior_scope = (
                    set(clone.execute("SELECT id FROM seller_plugin_stageidentity WHERE workspace_enabled"))
                    if any(
                        r[1] == "workspace_enabled"
                        for r in clone.execute("pragma table_info(seller_plugin_stageidentity)")
                    )
                    else set()
                )
                has_channel = any(
                    r[1] == "channel" for r in clone.execute("pragma table_info(seller_plugin_stageidentity)")
                )
                channels = (
                    dict(
                        clone.execute(
                            "SELECT channel,count(*) FROM seller_plugin_stageidentity GROUP BY channel"
                        )
                    )
                    if has_channel
                    else {
                        "stage": clone.execute("SELECT COUNT(*) FROM seller_plugin_stageidentity").fetchone()[
                            0
                        ]
                    }
                )
    call_command("check", verbosity=0)
    call_command("migrate", verbosity=0)
    call_command("makemigrations", check=True, dry_run=True, verbosity=0)
    password = secrets.token_urlsafe(32)
    selected = None
    if donor:
        from django.db.models import Count

        for channel in StageIdentity.Channel.values:
            assert StageIdentity.objects.filter(channel=channel).count() == channels.get(channel, 0)
        assert {
            (v,) for v in StageIdentity.objects.filter(workspace_enabled=True).values_list("pk", flat=True)
        } == prior_scope
        print("preserved identity counts and prior scope", channels, flush=True)
        owner = (
            StoreKey.objects.filter(owner__is_active=True, owner__customer_account__isnull=False)
            .values(
                "owner_id",
            )
            .annotate(count=Count("id"))
            .filter(count__gte=2)
            .order_by("owner_id")
            .first()
        )
        assert owner, "The QA database must contain a verified owner with two real shop connections"
        account = get_user_model().objects.get(pk=owner["owner_id"])
        if os.getenv("SELLRUM_UNIFIED_PROBE") or os.getenv("SELLRUM_LOGIC_PROBE"):
            # Clear only the new, private test copy of previous Direct receipts.
            assert Path(os.environ["PLUGIN_DB_PATH"]).parent == root
            DirectMCPReceipt.objects.filter(owner=account).delete()
        if os.getenv("SELLRUM_REFRESH_COPY") == "1":
            from django.conf import settings
            from seller_plugin.permissions import refresh_key
            assert Path(settings.DATABASES["default"]["NAME"]).resolve()==(root/"cabinet.sqlite3").resolve()
            for row in StoreKey.objects.filter(owner=account).defer("sealed"):
                refreshed = refresh_key(account.pk, row.pk, row.revision)
                stored = StoreKey.objects.defer("sealed").get(pk=row.pk)
                assert refreshed.capabilities == stored.capabilities
                assert stored.capabilities == {"authority": "marketplace_key"}
                print("REFRESH", row.provider, "connected", flush=True)
        account.set_password(password)
        account.save(update_fields=["password"])
        selected = StoreKey.objects.filter(owner=account).defer("sealed").order_by("provider", "pk").first()
        assert selected is not None
    else:
        account = get_user_model().objects.create_user("oauth-cabinet-test", password=password)
        CustomerAccount.objects.create(owner=account, email="cabinet-test@example.test")
    expected_keys = {str(selected.pk): selected.revision} if selected else {}
    excluded = (
        list(StoreKey.objects.exclude(pk=selected.pk).values_list("label", flat=True)) if selected else []
    )
    second = get_user_model().objects.create_user("second-cabinet-test", password=password)
    CustomerAccount.objects.create(owner=second, email="second-cabinet-test@example.test")
    cert = str(root / "cert.pem")
    server = uvicorn.Server(
        uvicorn.Config(
            application,
            ssl_certfile=cert,
            ssl_keyfile=str(root / "key.pem"),
            access_log=False,
            proxy_headers=False,
            log_level="warning",
        )
    )
    thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()

    browser = requests.Session()
    browser.trust_env = False
    browser.verify = cert

    def request(method, path, **kwargs):
        url = path if path.startswith("https://") else origin + path
        assert urlsplit(url).netloc == urlsplit(origin).netloc
        return browser.request(method, url, timeout=8, allow_redirects=False, **kwargs)

    def cabinet(expected, receipt=None, language="ru"):
        response = request("GET", f"/chat/connect/?lang={language}")
        assert response.status_code == 200 and f'data-state="{expected}"' in response.text
        if receipt:
            assert f"<code>{receipt}</code>" in response.text and "<time datetime=" in response.text
        return response.text

    def check_scope(html, language="ru", has_selection=True):
        if not selected or not has_selection:
            expected = (
                "Подключению не предоставлен доступ к магазинам."
                if language == "ru"
                else ("Бұл қосылымға дүкендерге кіру рұқсаты берілмеген.")
            )
            assert expected in html, "The cabinet does not explain an empty store selection"
            return
        assert escape(selected.label) in html, "The cabinet did not display the OAuth-selected store"
        assert selected.get_provider_display() in html
        assert all(escape(label) not in html for label in excluded)
        assert ("Действуют права ключа на площадке." if language == "ru" else
                "Маркетплейсте берілген кілт рұқсаттары қолданылады.") in html

    def no_access(access=None):
        headers = {"Accept": "application/json, text/event-stream"}
        if access:
            headers["Authorization"] = "Bearer " + access
        response = request(
            "POST",
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "method": "initialize",
                "id": 1,
                "params": {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "probe", "version": "1"},
                },
            },
        )
        assert response.status_code == 401, response.status_code
        assert (
            f'resource_metadata="{origin}/.well-known/oauth-protected-resource/mcp"'
            in response.headers["WWW-Authenticate"]
        )

    try:
        expiry = time.monotonic() + 8
        while not server.started and thread.is_alive() and time.monotonic() < expiry:
            time.sleep(0.02)
        assert server.started

        auth_meta = request("GET", "/.well-known/oauth-authorization-server").json()
        protected = request("GET", "/.well-known/oauth-protected-resource/mcp").json()
        assert auth_meta["issuer"] == origin and protected["authorization_servers"] == [origin]
        assert protected["resource"] == resource and auth_meta["code_challenge_methods_supported"] == ["S256"]
        assert auth_meta["authorization_response_iss_parameter_supported"] is True
        assert "offline_access" in auth_meta.get("scopes_supported", []), (
            "OAuth discovery omits offline access"
        )
        no_access()
        print("discovery AS+MCP 200; unauthenticated MCP 401", flush=True)

        registered = request(
            "POST",
            auth_meta["registration_endpoint"],
            json={
                "redirect_uris": [CALLBACK],
                "grant_types": ["authorization_code", "refresh_token"],
                "token_endpoint_auth_method": "none",
                "response_types": ["code"],
                "client_name": "Sellrum HTTPS test",
            },
        )
        assert registered.status_code == 201, registered.status_code
        client = registered.json()
        assert client["redirect_uris"] == [CALLBACK] and "client_secret" not in client
        print("public DCR 201", flush=True)

        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        state = secrets.token_urlsafe(24)
        auth = auth_meta["authorization_endpoint"]
        params = {
            "client_id": client["client_id"],
            "redirect_uri": CALLBACK,
            "resource": resource,
            "scope": "sellrum offline_access",
            "state": state,
            "response_type": "code",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        initial = request("GET", auth, params=params)
        assert initial.status_code == 302 and urlsplit(initial.headers["Location"]).path == "/login/"
        login = request("GET", "/login/")
        logged = request(
            "POST",
            "/login/",
            headers={"Origin": origin},
            data={
                "username": account.username,
                "password": password,
                "csrfmiddlewaretoken": HiddenFields(login.text).fields["csrfmiddlewaretoken"],
            },
        )
        assert logged.status_code == 302 and "sessionid" in browser.cookies
        cabinet("unlinked")
        for lang, notice in (("kk", "деректерді өзгерту"), ("ru", "включая изменение данных")):
            key_page = request("GET", "/?lang=" + lang)
            assert key_page.status_code == 200 and notice in key_page.text
            assert 'name="mode_' not in key_page.text and '/consent/' not in key_page.text
        print("key authority displayed in both cabinet languages", flush=True)
        offline_only = request("GET", auth, params={**params, "scope": "offline_access"})
        assert offline_only.status_code == 400 and offline_only.json() == {"error": "invalid_scope"}
        page = request("GET", auth, params=params)
        assert page.status_code == 200 and "Разрешить подключение ChatGPT" in page.text
        assert page.headers["Referrer-Policy"] == "same-origin"
        assert "ChatGPT сможет обновлять подключение после завершения сеанса Sellrum." in page.text
        localized_consent = request("GET", auth, params={**params, "lang": "kk"})
        assert localized_consent.status_code == 200
        assert localized_consent.headers["Referrer-Policy"] == "same-origin"
        assert "Sellrum сеансы аяқталғаннан кейін ChatGPT қосылымды жаңарта алады." in localized_consent.text
        assert request("GET", auth, params={**params, "lang": "ru"}).status_code == 200
        signed_form = HiddenFields(page.text).fields
        assert signed_form["approval"] and "песочницу" in page.text
        selection = {}
        if selected:
            assert f'name="store" value="{selected.pk}"' in page.text
            assert signed_form[f"key_revision_{selected.pk}"] == str(selected.revision)
            assert 'name="mode_' not in page.text and 'name="mode_' not in localized_consent.text
            assert "включая изменение данных" in page.text and "деректерді өзгерту" in localized_consent.text
            selection = {"store": str(selected.pk)}
            before_selection = DirectOAuthSelection.objects.count()
            for fields in ({"store": [str(selected.pk)] * 2},
                           {f"key_revision_{selected.pk}": str(selected.revision + 1)}):
                denied = request("POST", auth, headers={"Origin": origin},
                                 data={**signed_form, **selection, **fields, "allow": "true"})
                assert denied.status_code == 400 and denied.json() == {"error": "invalid_scope"}
                assert DirectOAuthSelection.objects.count() == before_selection
            print("duplicate or replaced store rejected", flush=True)
            foreign = StoreKey.objects.exclude(owner=account).defer("sealed").order_by("pk").first()
            if foreign is not None:
                assert str(foreign.pk) not in page.text
                before_selection = DirectOAuthSelection.objects.count()
                denied = request(
                    "POST",
                    auth,
                    headers={"Origin": origin},
                    data={
                        **signed_form,
                        "allow": "true",
                        "store": str(foreign.pk),
                        f"key_revision_{foreign.pk}": str(foreign.revision),
                    },
                )
                assert denied.status_code == 400 and denied.json() == {"error": "invalid_scope"}
                assert DirectOAuthSelection.objects.count() == before_selection
                print("other owner's store rejected before token issuance", flush=True)
        if os.getenv("SELLRUM_LOGIC_PROBE") == "workspace":
            assert not donor and not selected
        elif os.getenv("SELLRUM_LOGIC_PROBE"):
            assert donor and selected and Path(os.environ["PLUGIN_DB_PATH"]).parent == root
            stores = StoreKey.objects.filter(owner=account).defer("sealed")
            assert set(stores.values_list("provider", flat=True)) == {"wb", "ozon_seller", "ozon_performance"}
            assert len(stores) == 3
            expected_keys = {str(k.pk): k.revision for k in stores}
            selection = {"store": list(expected_keys)}
        callback_response = request(
            "POST",
            auth,
            headers={"Origin": origin},
            data={**signed_form, **selection, "allow": "true"},
        )
        assert callback_response.status_code == 302, callback_response.status_code
        assert callback_response.headers["Referrer-Policy"] == "no-referrer"
        callback = urlsplit(callback_response.headers["Location"])
        assert callback._replace(query="").geturl() == CALLBACK
        values = parse_qs(callback.query)
        assert values["state"] == [state] and values["iss"] == [origin]
        print(
            "existing cabinet session consent 200; callback 302 issuer and state match",
            flush=True,
        )

        response = request(
            "POST",
            auth_meta["token_endpoint"],
            data={
                "grant_type": "authorization_code",
                "code": values["code"][0],
                "code_verifier": verifier,
                "client_id": client["client_id"],
                "redirect_uri": CALLBACK,
                "resource": resource,
            },
        )
        assert response.status_code == 200, response.status_code
        tokens = response.json()
        assert set(tokens["scope"].split()) == {"sellrum", "offline_access"}
        assert get_access_token_model().objects.filter(user=account, token="", resource=[resource]).exists()
        if os.getenv("SELLRUM_LOGIC_PROBE") == "full":
            from seller_plugin.direct_oauth import cabinet_connection_status
            from seller_plugin.manager_actions import navigation
            from seller_plugin.manager_engine import member_context
            actor = {"owner_id": account.pk}
            assert cabinet_connection_status(account.pk) == "pending"
            assert member_context(actor)["directChatgptConnectionStatus"] == "pending"
            path = navigation(actor)["connect_chatgpt"]
            assert path == "/chat/connect/" and "connect_chatgpt" not in navigation({"owner_id": None})
            for language in ("ru", "kk"):
                response = request("GET", f"/?lang={language}")
                assert response.status_code == 200 and path in response.text
                assert request("GET", path + "?lang=" + language).status_code == 200
            print("CHECK INT-02.NAV PASS guest hidden, Direct member RU/KK -> /chat/connect/")
        pending = cabinet("pending")
        assert 'data-state="connected"' not in pending
        assert 'id="mcp-self-check-prompt"' in pending and "sellrum_onboarding_check" in pending, (
            "The cabinet has no self-check prompt after OAuth"
        )
        assert "Проверка подключения" in pending and "Политика рабочего пространства и тариф" in pending
        assert (
            "Срок авторизации истёк или доступ отозван" in pending
            and "Магазин или права недоступны" in pending
        )
        receipt = asyncio.run(
            check_tool(
                resource,
                cert,
                tokens["access_token"],
                expected_keys,
                extended=bool(os.getenv("SELLRUM_UNIFIED_PROBE")),
            )
        )
        if os.getenv("SELLRUM_LOGIC_PROBE"):
            while receipt is None:
                from core_client import offline
                if os.getenv("SELLRUM_REVOKE_KEY_COPY"):
                    from django.conf import settings
                    from seller_plugin.models import MarketReadObservation, ScriptSchedule, ScriptTick
                    from seller_plugin.permissions import set_stage_store_scope
                    assert Path(settings.DATABASES["default"]["NAME"]).resolve() == (root/"cabinet.sqlite3").resolve()
                    assert origin.startswith("https://127.0.0.1:")
                    future = ScriptSchedule.objects.get(script__owner=account, engine=2, enabled=True)
                    assert future.next_at.timestamp() > time.time()
                    identity = future.identity
                    grants = list(identity.store_grants.select_related("key"))
                    drop = os.environ["SELLRUM_REVOKE_KEY_COPY"]
                    excluded_key, = [g.key for g in grants if g.key.provider == drop]
                    assert len(grants) == 3 and not any(g.actions for g in grants)
                    choices = {str(g.key_id): {"revision":g.key_revision, "write":False}
                               for g in grants if g.key.provider != drop}
                    observations = MarketReadObservation.objects.filter(key=excluded_key)
                    verified = set(observations.values_list("call_id", flat=True))
                    assert verified
                    set_stage_store_scope(account.pk, identity.pk, identity.scope_revision, choices)
                    assert future.next_at.timestamp() > time.time()
                    assert identity.store_grants.count() == 2
                    print("key withdrawn in QA copy", drop, "remaining", len(choices),
                          datetime.now(timezone.utc).isoformat(), "due", future.next_at.isoformat(), flush=True)
                    offline(client_state.pop("wait"))
                    tick = ScriptTick.objects.get(schedule_id=future.pk, revision=future.revision)
                    future.refresh_from_db()
                    print("key revocation", tick.pk, tick.status, "operations", len(tick.operations),
                          "enabled", future.enabled, flush=True)
                    assert tick.status == "key_not_found" and not future.enabled
                    assert not tick.operations and not tick.result_hash and not tick.result_file_id
                    assert verified == set(observations.values_list("call_id", flat=True))
                    expected_keys.pop(str(excluded_key.pk))
                    receipt = asyncio.run(check_tool(resource, cert, tokens["access_token"], expected_keys))
                    assert receipt is not None
                    break
                if os.getenv("SELLRUM_REVOKE_COPY") == "1":
                    from django.conf import settings
                    from seller_plugin.models import ScriptSchedule, ScriptTick
                    assert Path(settings.DATABASES["default"]["NAME"]).resolve()==(root/"cabinet.sqlite3").resolve()
                    assert origin.startswith("https://127.0.0.1:")
                    future = ScriptSchedule.objects.get(script__owner=account, engine=2, enabled=True)
                    assert future.next_at.timestamp() > time.time()
                    print("schedule created", future.pk, "due", future.next_at.isoformat(), flush=True)
                    response = request("POST", auth_meta["revocation_endpoint"],
                                       data={"token":tokens["access_token"], "client_id":client["client_id"],
                                             "token_type_hint":"access_token"})
                    assert response.status_code == 200 and future.next_at.timestamp() > time.time()
                    print("revoked test connection", datetime.now(timezone.utc).isoformat(), flush=True)
                    offline(client_state.pop("wait"))
                    assert future.next_at.timestamp() < time.time()
                    tick = ScriptTick.objects.get(schedule_id=future.pk, revision=future.revision)
                    future.refresh_from_db()
                    print("after revocation", tick.pk, tick.status, "operations", len(tick.operations),
                          "enabled", future.enabled, flush=True)
                    assert tick.status == "connection_revoked" and not future.enabled
                    assert not tick.operations and not tick.result_hash and not tick.result_file_id
                    return
                offline(client_state.pop("wait"))
                receipt = asyncio.run(check_tool(resource, cert, tokens["access_token"], expected_keys))
            assert DirectMCPReceipt.objects.get(owner=account).request_id.hex == receipt
            if os.getenv("SELLRUM_CHECK_HISTORY") == "1":
                from sellrum_core.gateway import observations
                assert os.getenv("SELLRUM_LOGIC_PROBE") == "core"
                logged = [r for rows in observations(account.pk).values() for r in rows]
                assert logged
                for lang, label in (("ru", "Последние ответы API по методам"),
                                    ("kk", "Әр әдіс бойынша API соңғы жауаптары")):
                    page = request("GET", "/?lang=" + lang)
                    assert page.status_code == 200 and label in page.text
                    assert page.text.count('data-call="') == len(logged)
                    for item in logged:
                        marker = 'data-call="' + item["call_id"] + '"'
                        element = page.text.split(marker, 1)[1].split("</li>", 1)[0]
                        assert "HTTP " + str(item["http_status"]) in element
                        assert escape(item["operation"]) in element
                    print("cabinet", lang, "observations matched", len(logged), flush=True)
            if os.getenv("SELLRUM_LOGIC_PROBE") == "full":
                assert cabinet_connection_status(account.pk) == "linked"
                assert member_context(actor)["directChatgptConnectionStatus"] == "linked"
                print("CHECK MGR-03.STATUS PASS pending -> linked")
            print("receipt verified", receipt)
            return
        check_scope(pending)
        verified = cabinet("connected", receipt)
        assert tokens["access_token"] not in verified
        assert tokens["refresh_token"] not in verified
        assert DirectMCPReceipt.objects.get(owner=account).request_id.hex == receipt
        print("token 200, cabinet pending to verified, MCP returned", receipt, flush=True)

        with requests.Session() as oauth_client:
            oauth_client.trust_env = False
            assert not oauth_client.cookies
            refreshed = oauth_client.post(
                auth_meta["token_endpoint"],
                verify=cert,
                timeout=8,
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": tokens["refresh_token"],
                    "client_id": client["client_id"],
                    "resource": resource,
                },
            )
            assert "Cookie" not in refreshed.request.headers
        assert refreshed.status_code == 200 and refreshed.json()["refresh_token"] != tokens["refresh_token"]
        assert set(refreshed.json()["scope"].split()) == {"sellrum", "offline_access"}
        current = refreshed.json()["access_token"]
        print(
            "offline access advertised and consented in ru and kk; refresh without browser cookies",
            flush=True,
        )
        cabinet("connected", receipt)
        receipt = asyncio.run(check_tool(resource, cert, current, expected_keys))
        localized = cabinet("connected", receipt, "kk")
        check_scope(localized, "kk")
        print(
            "cabinet and MCP agree on the selected store and key authority in ru and kk",
            flush=True,
        )
        assert 'id="mcp-self-check-prompt"' in localized and "sellrum_onboarding_check" in localized
        assert "Қосылымды тексеру" in localized and "Жұмыс кеңістігінің саясаты және тариф" in localized
        assert "Авторизация мерзімі өтті немесе рұқсат қайтарылды" in localized
        assert "Дүкен немесе рұқсаттар қолжетімсіз" in localized
        print(
            "cabinet self-check prompt and diagnostic guidance present in ru and kk",
            flush=True,
        )
        assert DirectMCPReceipt.objects.filter(owner=account).count() == 1
        assert DirectMCPReceipt.objects.get(owner=account).request_id.hex == receipt
        with requests.Session() as another:
            another.trust_env = False
            another.verify = cert
            html = another.get(origin + "/login/", timeout=8)
            user_login = another.post(
                origin + "/login/",
                headers={"Origin": origin},
                data={
                    "username": second.username,
                    "password": password,
                    "csrfmiddlewaretoken": HiddenFields(html.text).fields["csrfmiddlewaretoken"],
                },
                allow_redirects=False,
                timeout=8,
            )
            assert user_login.status_code == 302
            view = another.get(origin + "/chat/connect/", timeout=8)
            assert (
                view.status_code == 200 and 'data-state="unlinked"' in view.text and receipt not in view.text
            )
            if selected:
                assert escape(selected.label) not in view.text
        print(
            "refresh 200, cabinet updated in kk, second cabinet isolated, MCP returned",
            receipt,
            flush=True,
        )

        if os.getenv("SELLRUM_UNIFIED_PROBE"):
            from seller_plugin.models import ScriptSchedule
            future = ScriptSchedule.objects.get(script__owner=account, revision=3, enabled=True)
            before_tick = future.script.last_run_at
            assert future.next_at.timestamp() > time.time()
        revoked = request(
            "POST",
            auth_meta["revocation_endpoint"],
            data={
                "token": current,
                "client_id": client["client_id"],
                "token_type_hint": "access_token",
            },
        )
        assert revoked.status_code == 200
        no_access(current)
        after_revoke = cabinet("unlinked")
        assert receipt not in after_revoke
        if selected:
            assert escape(selected.label) not in after_revoke
        print("revocation 200, revoked MCP 401, cabinet unlinked", flush=True)
        if os.getenv("SELLRUM_UNIFIED_PROBE"):
            time.sleep(max(0, future.next_at.timestamp() - time.time()) + 0.25)
            call_command("run_sellrum_jobs", once=True)
            future.refresh_from_db()
            rejected = future.scripttick_set.get(revision=3)
            assert rejected.status == "connection_revoked" and not rejected.result_hash
            assert not future.enabled and future.script.last_run_at == before_tick
            print("due tick refused after OAuth revocation", rejected.pk, rejected.status, flush=True)

        refused = request("POST", auth, headers={"Origin": origin}, data=signed_form)
        assert refused.status_code == 302
        assert parse_qs(urlsplit(refused.headers["Location"]).query)["error"] == ["access_denied"]
        print("consent denial 302 (access_denied)", flush=True)

        def authorize_again(scope="sellrum"):
            params.update(state=secrets.token_urlsafe(24), scope=scope)
            page = request("GET", auth, params=params)
            assert page.status_code == 200 and HiddenFields(page.text).fields["approval"]
            assert ("ChatGPT сможет обновлять подключение" in page.text) == ("offline_access" in scope)
            allowed = request(
                "POST",
                auth,
                headers={"Origin": origin},
                data={**HiddenFields(page.text).fields, "allow": "true"},
            )
            assert allowed.status_code == 302
            renewed_code = parse_qs(urlsplit(allowed.headers["Location"]).query)["code"][0]
            renewed = request(
                "POST",
                auth_meta["token_endpoint"],
                data={
                    "grant_type": "authorization_code",
                    "code": renewed_code,
                    "code_verifier": verifier,
                    "client_id": client["client_id"],
                    "redirect_uri": CALLBACK,
                    "resource": resource,
                },
            )
            assert renewed.status_code == 200
            return renewed.json()

        count_before = DirectMCPReceipt.objects.filter(owner=account).count()
        new_link = authorize_again("sellrum offline_access")
        reauthorized = cabinet("pending")
        assert receipt not in reauthorized
        check_scope(reauthorized, has_selection=False)
        print(
            "same client reauthorized, previous receipt hidden pending a new call",
            flush=True,
        )
        if os.getenv("SELLRUM_UNIFIED_PROBE"):
            sid = str(future.script_id)
            old_runs = set(future.scripttick_set.values_list("pk", flat=True))
            assert len(old_runs) == 3
            resume = asyncio.run(script_call(
                resource, cert, new_link["access_token"], "schedule_saved_calculation",
                script_id=sid, version=2, interval_seconds=10, inputs=future.inputs,
            ))
            assert resume["schedule_id"] != str(future.pk)
            time.sleep(max(0, datetime.fromisoformat(resume["next_at"]).timestamp() - time.time()) + 0.25)
            call_command("run_sellrum_jobs", once=True)
            resumed = ScriptSchedule.objects.get(pk=resume["schedule_id"])
            completed = resumed.scripttick_set.get(status="ok")
            expected_ticks = {str(i) for i in old_runs | {completed.pk}}
            print("new schedule after revoked binding", completed.pk, flush=True)
        new_receipt = asyncio.run(check_tool(resource, cert, new_link["access_token"]))
        verified = cabinet("connected", new_receipt)
        assert DirectMCPReceipt.objects.filter(owner=account).count() == count_before + 1
        row = DirectMCPReceipt.objects.get(owner=account, request_id=new_receipt)
        revoke_path = f"/chat/connect/{row.token_family}/revoke/"
        assert f'action="{revoke_path}"' in verified
        sibling = authorize_again()
        assert request("GET", revoke_path).status_code == 405
        forged = request("GET", "/chat/connect/?revoked=1")
        assert forged.status_code == 200 and 'data-notice="revoked"' not in forged.text
        csrf = browser.cookies["csrftoken"]
        revoked_in_cabinet = request(
            "POST",
            revoke_path,
            headers={"Origin": origin},
            data={"csrfmiddlewaretoken": csrf},
        )
        assert revoked_in_cabinet.status_code == 302
        no_access(new_link["access_token"])
        denied_refresh = request(
            "POST",
            auth_meta["token_endpoint"],
            data={
                "grant_type": "refresh_token",
                "refresh_token": new_link["refresh_token"],
                "client_id": client["client_id"],
                "resource": resource,
            },
        )
        assert denied_refresh.status_code == 400 and denied_refresh.json()["error"] == "invalid_grant"
        print(
            "revoked offline refresh rejected; selected access token received 401",
            flush=True,
        )
        remaining = cabinet("pending")
        if os.getenv("SELLRUM_UNIFIED_PROBE"):
            assert not ScriptSchedule.objects.filter(pk=resumed.pk).exists()
            page = request("GET", f"/scripts/{sid}/")
            assert page.status_code == 200
            assert all(f'data-run="{rid}"' in page.text for rid in expected_ticks)
            print("cabinet history retained after disconnect", len(expected_ticks), flush=True)
            def use_sibling(operation, **kwargs):
                return asyncio.run(script_call(resource, cert, sibling["access_token"], operation, **kwargs))

            history = use_sibling("read_user_tool", script_id=sid)
            assert {t["run_id"] for t in history["scheduled_runs"]} == expected_ticks
            assert history["last_run_version"] == 2
            assert next(t["sha256"] for t in history["scheduled_runs"] if t["run_id"] == str(completed.pk)) == completed.result_hash
            use_sibling("read_scheduled_calculation", schedule_id=str(resumed.pk), deny="schedule_unavailable")
            deleting = dict(script_id=sid, expected_version=history["version_counter"], confirm_label=history["label"])
            use_sibling("delete_user_tool", **{**deleting, "expected_version": 1}, deny="changed_version")
            use_sibling("delete_user_tool", **{**deleting, "confirm_label": ""}, deny="label_mismatch")
            active = use_sibling("schedule_saved_calculation", script_id=sid, inputs=future.inputs,
                                 version=2, interval_seconds=10)
            deleted = use_sibling("delete_user_tool", **deleting)
            assert deleted["deleted"] == sid
            assert request("GET", f"/scripts/{sid}/").status_code == 404
            use_sibling("read_user_tool", script_id=sid, deny="script_missing")
            use_sibling("read_scheduled_calculation", schedule_id=active["schedule_id"], deny="schedule_unavailable")
            restored_slot = use_sibling("create_custom_tool", label="Проверка освобождения", slot=history["slot"])
            assert restored_slot["id"] != sid and not restored_slot["scheduled_runs"]
            time.sleep(max(0, datetime.fromisoformat(active["next_at"]).timestamp() - time.time()) + 0.25)
            call_command("run_sellrum_jobs", once=True)
            assert not ScriptSchedule.objects.filter(pk=active["schedule_id"]).exists()
            detail = use_sibling("read_user_tool", script_id=restored_slot["id"])
            assert not detail["scheduled_runs"] and detail["last_run_at"] is None
            print("MCP history verified, deletion stopped pending job and freed slot", flush=True)
        survivor = asyncio.run(check_tool(resource, cert, sibling["access_token"]))
        assert new_receipt not in remaining
        assert 'data-notice="revoked"' in remaining and "Доступ ChatGPT отозван." in remaining, (
            "The cabinet did not confirm the successful revocation"
        )
        survivor_page = cabinet("connected", survivor)
        assert 'data-notice="revoked"' not in survivor_page
        survivor_family = DirectMCPReceipt.objects.get(owner=account, request_id=survivor).token_family
        revoked_in_kk = request(
            "POST",
            f"/chat/connect/{survivor_family}/revoke/",
            headers={"Origin": origin},
            data={"csrfmiddlewaretoken": browser.cookies["csrftoken"]},
        )
        assert revoked_in_kk.status_code == 302
        no_access(sibling["access_token"])
        current = cabinet("unlinked", language="kk")
        assert 'data-notice="revoked"' in current and "ChatGPT рұқсаты қайтарып алынды." in current
        assert 'data-notice="revoked"' not in cabinet("unlinked", language="kk")
        assert tokens["refresh_token"] not in remaining and new_link["access_token"] not in remaining
        print(
            "cabinet revoked only the selected grant; second grant returned",
            survivor,
            flush=True,
        )
        print("one-time cabinet confirmation displayed in ru and kk", flush=True)
        cabinet("unlinked", language="ru")
        # Reproduce the cloud client's interleaving: each session initializes with a fresh
        # token, then sends tools/call after a sibling has rotated the same grant again.
        def rotate(pair, expected=200):
            reply = request("POST", auth_meta["token_endpoint"], data={
                "grant_type": "refresh_token", "refresh_token": pair["refresh_token"],
                "client_id": client["client_id"], "resource": resource,
            })
            assert reply.status_code == expected, reply.status_code
            if expected == 200:
                assert reply.json()["refresh_token"] != pair["refresh_token"]
                return reply.json()
            assert reply.json()["error"] == "invalid_grant"

        def post_mcp(pair, method, args=None):
            with requests.Session() as http:
                http.trust_env = False
                return http.post(resource, verify=cert, timeout=8, headers={
                    "Accept": "application/json, text/event-stream",
                    "Authorization": "Bearer " + pair["access_token"],
                }, json={"jsonrpc": "2.0", "id": 7, "method": method, "params": args or {}})

        def read_after_rotation(pair, tool):
            reply = post_mcp(pair, "tools/call", {"name": tool, "arguments": {}})
            print("AUTH-02 overlap", tool, reply.status_code, flush=True)
            if reply.status_code != 200:
                return None
            result = reply.json()["result"]
            assert not result.get("isError")
            data = result["structuredContent"]
            assert not data.get("connections") and not data.get("subscriptions")
            return data["request_id"]

        def revoke_pair(pair):
            revoked = request("POST", auth_meta["revocation_endpoint"], data={
                "token": pair["access_token"], "client_id": client["client_id"],
                "token_type_hint": "access_token",
            })
            assert revoked.status_code == 200

        from concurrent.futures import ThreadPoolExecutor
        chain = [authorize_again("sellrum offline_access")]
        for _ in range(2):
            initialized = post_mcp(chain[-1], "initialize", {
                "protocolVersion": "2025-11-25", "capabilities": {},
                "clientInfo": {"name": "Sellrum OAuth regression", "version": "1"},
            })
            assert initialized.status_code == 200
            chain.append(rotate(chain[-1]))
        names = ["list_workspace_files", "get_workspace_overview", "get_plugin_permissions"]
        with ThreadPoolExecutor(max_workers=3) as pool:
            receipts = list(pool.map(read_after_rotation, chain, names))
        assert all(receipts) and len(set(receipts)) == 3, "overlapping requests were rejected"
        print("AUTH-02 joined receipts", *receipts, flush=True)
        revoke_pair(chain[-1])
        for pair in chain:
            no_access(pair["access_token"])
        print("AUTH-02 revoke latest blocked all 3 access tokens", flush=True)

        first = authorize_again("sellrum offline_access")
        second_pair = rotate(first)
        revoke_pair(first)
        no_access(first["access_token"])
        no_access(second_pair["access_token"])
        print("AUTH-02 revoke previous blocked both", flush=True)
        original = authorize_again("sellrum offline_access")
        successor = rotate(original)
        rotate(original, 400)
        no_access(original["access_token"])
        no_access(successor["access_token"])
        print("AUTH-02 refresh replay rejected immediately, family blocked", flush=True)
        previous = authorize_again("sellrum offline_access")
        newest = rotate(previous)
        assert read_after_rotation(previous, "get_plugin_permissions")
        from seller_plugin.direct_oauth import PARALLEL_ACCESS_SECONDS
        time.sleep(PARALLEL_ACCESS_SECONDS + 0.2)
        no_access(previous["access_token"])
        assert read_after_rotation(newest, "get_workspace_overview")
        revoke_pair(newest)
        no_access(newest["access_token"])
        print("AUTH-02 expired overlap rejected, live grant unaffected", flush=True)

    finally:
        browser.close()
        server.should_exit = True
        thread.join(8)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="sellrum-direct-mcp-") as directory:
        root = Path(directory)
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "1",
                "-subj",
                "/CN=127.0.0.1",
                "-addext",
                "subjectAltName=IP:127.0.0.1",
                "-out",
                str(root / "cert.pem"),
                "-keyout",
                str(root / "key.pem"),
            ],
            check=True,
            capture_output=True,
        )
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            print(datetime.now(timezone.utc).isoformat(timespec="seconds"), flush=True)
            run(root, listener)
