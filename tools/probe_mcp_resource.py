"""Local integration test of the private MCP resource against Django and real OAuth."""

import asyncio
import base64
import hashlib
import logging
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

import probe_workspace_quota as p
from django.urls import reverse
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import AnyUrl

from seller_plugin.models import StageIdentity
from seller_plugin.workspace_contract import EXPORT_LINK_SECONDS


class CheckPrivatePaths(logging.Handler):
    def __init__(self):
        super().__init__()
        self.masked = set()

    def emit(self, record):
        message = record.getMessage()
        if "/mcp/files/" in message:
            assert "/mcp/files/[redacted]" in message, "original path in log"
            self.masked.add(record.name)


async def expect_denied(client, url, **kw):
    r = await client.get(url, **kw)
    assert r.status_code == 404 and not r.content and "location" not in r.headers, (
        r.status_code,
        len(r.content),
    )


async def denied_read(client, uri, *, unauthenticated=False):
    response = await client.post(
        "/mcp",
        headers={"Accept": "application/json, text/event-stream"},
        json={"jsonrpc": "2.0", "id": 1, "method": "resources/read", "params": {"uri": uri}},
    )
    assert uri not in response.text
    proof = urlsplit(uri).path.rsplit("/", 1)[-1]
    if proof:
        assert proof not in response.text
    if unauthenticated:
        assert response.status_code == 401
    else:
        assert response.status_code == 200 and "result" not in response.json()
        error = response.json()["error"]
        assert error["code"] == -32002 and error["message"] == "Resource unavailable"


async def exercise(
    owner, api, second, unrelated, anon, session, first, second_file, expiry_only
):
    await session.initialize()
    catalog = (await session.list_tools()).tools
    (tool,) = [t for t in catalog if t.name == "download_workspace_file"]
    assert tool.inputSchema["properties"]["delivery"]["enum"] == [
        "embedded",
        "resource_link",
    ]
    assert tool.inputSchema["properties"]["delivery"]["default"] == "embedded"
    receipts = set()

    async def read_link(uri, raw):
        response = await session.read_resource(AnyUrl(uri))
        (item,) = response.contents
        assert str(item.uri) == uri
        assert item.mimeType == ("application/pdf" if raw.startswith(b"%PDF-") else "image/png")
        rid = item.meta["request_id"]
        assert re.fullmatch(r"[a-f0-9]{32}", rid) and rid not in receipts
        receipts.add(rid)
        actual = base64.b64decode(item.blob, validate=True)
        assert actual == raw, ("wrong resource bytes", len(actual), len(raw))
        print("resources/read", rid, len(actual), hashlib.sha256(actual).hexdigest())

    async def call(name, /, **kwargs):
        result = await session.call_tool(name, kwargs)
        assert not result.isError, name
        rid = result.structuredContent["request_id"]
        assert rid and rid not in receipts
        receipts.add(rid)
        print(name, rid)
        return result

    async def make_ref(obj, rev, copy, raw, filename):
        result = await call(
            "download_workspace_file", file_id=obj, copy=copy, delivery="resource_link"
        )
        encoded = len(result.model_dump_json(by_alias=True, exclude_none=True).encode())
        assert encoded < len(raw)
        (link,) = result.content
        assert (
            link.type == "resource_link"
            and link.name == filename
            and link.size == len(raw)
        )
        uri = str(link.uri)
        assert uri.startswith(p.origin + "/mcp/files/") and not urlsplit(uri).query
        assert api.headers["Authorization"].split()[-1] not in uri
        mime = "application/pdf" if raw.startswith(b"%PDF-") else "image/png"
        assert link.mimeType == mime
        meta = result.structuredContent
        assert meta == {
            "name": filename,
            "id": obj,
            "revision": rev,
            "copy": copy,
            "size": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "mime_type": mime,
            "request_id": meta["request_id"],
        }
        print("resource", copy, rev, encoded, len(raw), meta["sha256"])
        return uri

    async def check_get(client, url, raw, filename):
        r = await client.get(url)
        assert r.status_code == 200 and r.content == raw, (
            "original mismatch",
            r.status_code,
            len(r.content),
        )
        assert int(r.headers["Content-Length"]) == len(raw)
        assert r.headers["Content-Type"] == (
            "application/pdf" if raw.startswith(b"%PDF-") else "image/png"
        )
        assert (
            "attachment" in r.headers["Content-Disposition"]
            and filename in r.headers["Content-Disposition"]
        )
        assert "no-store" in r.headers["Cache-Control"]
        assert r.headers["Referrer-Policy"] == "no-referrer"
        assert r.headers["X-Content-Type-Options"] == "nosniff"
        assert "location" not in r.headers

    old, now = first.read_bytes(), second_file.read_bytes()
    png_only = "--png" in sys.argv
    if png_only:
        assert old.startswith(b"\x89PNG\r\n\x1a\n")
    else:
        assert old != now and old[:5] == now[:5] == b"%PDF-"

    def payload(raw):
        return {"content": base64.b64encode(raw).decode(), "encoding": "base64"}

    name = second_file.name
    created = await call("create_workspace_file", name=name, **payload(old))
    key = created.structuredContent["file"]["id"]
    ref1 = await make_ref(key, 1, "current", old, name)
    await read_link(ref1, old)
    await denied_read(anon, ref1, unauthenticated=True)
    await denied_read(unrelated, ref1)
    await check_get(owner, ref1, old, name)
    if png_only:
        await check_get(api, ref1, old, name)
        await expect_denied(anon, ref1)
        await expect_denied(second, ref1)
        await expect_denied(unrelated, ref1)
        await call("delete_workspace_file", file_id=key, revision=1)
        await denied_read(api, ref1)
        await expect_denied(api, ref1)
        await expect_denied(owner, ref1)
        assert (await call("get_storage_usage")).structuredContent["used_bytes"] == 0
        print(
            "PASS PNG, no anonymous or other account access, delete invalidates, quota restored"
        )
        return
    if expiry_only:
        assert 0 < EXPORT_LINK_SECONDS <= 5
        await asyncio.sleep(EXPORT_LINK_SECONDS + 1)
        await denied_read(api, ref1)
        await expect_denied(owner, ref1)
        await expect_denied(api, ref1)
        print("PASS expiry, local lifetime", EXPORT_LINK_SECONDS)
        return
    assert EXPORT_LINK_SECONDS == 600
    missing = await session.call_tool(
        "download_workspace_file",
        {"file_id": key, "copy": "previous", "delivery": "resource_link"},
    )
    assert (
        missing.isError
        and not missing.structuredContent
        and "no_previous" in missing.content[0].text
    )
    await call("update_workspace_file", file_id=key, revision=1, **payload(now))
    await denied_read(api, ref1)
    await expect_denied(owner, ref1)
    await expect_denied(api, ref1)
    before = (await call("get_storage_usage")).structuredContent
    assert before["used_bytes"] == len(now) + len(old)
    current = await make_ref(key, 2, "current", now, name)
    previous = await make_ref(key, 2, "previous", old, name)
    for uri, raw in ((current, now), (previous, old)):
        await read_link(uri, raw)
        await denied_read(unrelated, uri)
        await check_get(owner, uri, raw, name)
        await check_get(api, uri, raw, name)
        await expect_denied(anon, uri)
        await expect_denied(second, uri)
        await expect_denied(unrelated, uri)
        await expect_denied(owner, uri, headers={"Authorization": "Bearer invalid"})
        await expect_denied(owner, uri + "?copy=previous")
        assert (await api.post(uri)).status_code == 403
    await expect_denied(owner, current.replace("/current/", "/previous/"))
    await expect_denied(owner, current[:-1] + ("a" if current[-1] != "a" else "b"))
    await expect_denied(owner, current.replace("/2/current/", "/1/current/"))
    for changed in (
        current.replace("/current/", "/previous/"),
        current.replace("/2/current/", "/1/current/"),
        current + "a",
        current + "?copy=previous",
        current + "#fragment",
        current.replace(p.origin, "https://example.invalid"),
        current.replace("https:", "http:"),
        p.origin + "/workspace/",
    ):
        assert changed != current
        await denied_read(api, changed)
    print(
        "PASS both owners, authorization, grant, method, selection and stale revision"
    )
    inline = await call("download_workspace_file", file_id=key, copy="previous")
    assert inline.content[0].type == "resource"
    assert base64.b64decode(inline.content[0].resource.blob, validate=True) == old
    after = (await call("get_storage_usage")).structuredContent
    assert {k: v for k, v in before.items() if k != "request_id"} == {
        k: v for k, v in after.items() if k != "request_id"
    }
    print("PASS original embedded mode and quota", after["used_bytes"])
    family = (
        await StageIdentity.objects.aget(
            owner_id=1, channel=StageIdentity.Channel.DIRECT
        )
    ).subject
    async with p.client() as sibling:
        await p.mcp_auth(owner, sibling)
        assert sibling.headers["Authorization"] != api.headers["Authorization"]
        await denied_read(sibling, current)
    print("PASS protocol read for both copies, private grant, foreign URL and tampering")
    r = await owner.post(
        reverse("chatgpt_revoke", args=[family]),
        headers={"Origin": p.origin, "X-CSRFToken": owner.cookies["csrftoken"]},
    )
    assert r.status_code == 302, r.status_code
    await denied_read(api, current, unauthenticated=True)
    await expect_denied(owner, current)
    await expect_denied(api, current)
    print("PASS revoked grant", len(receipts))


async def main():
    first = Path(sys.argv[1])
    second = first if "--png" in sys.argv else Path(sys.argv[2])
    expiry_only = "--expiry" in sys.argv
    life = p.ApplicationCommunicator(p.application, {"type": "lifespan"})
    await life.send_input({"type": "lifespan.startup"})
    assert (await life.receive_output())["type"] == "lifespan.startup.complete"
    try:
        audit = CheckPrivatePaths()
        for logger in ("django.request", "django.security.csrf"):
            logging.getLogger(logger).addHandler(audit)
        async with (
            p.client() as c,
            p.client() as api,
            p.client() as other,
            p.client() as unrelated,
            p.client() as anon,
        ):
            await p.login(c, 1)
            await p.mcp_auth(c, api)
            await p.login(other, 2)
            await p.mcp_auth(other, unrelated)
            assert not api.cookies.get("sessionid")
            async with (
                streamable_http_client(
                    p.origin + "/mcp", http_client=api, terminate_on_close=False
                ) as (read, write, _),
                ClientSession(read, write) as session,
            ):
                await exercise(
                    c, api, other, unrelated, anon, session, first, second, expiry_only
                )
                assert "django.request" in audit.masked
                if "--png" not in sys.argv and not expiry_only:
                    assert "django.security.csrf" in audit.masked
                print("PASS private paths", sorted(audit.masked))
    finally:
        for logger in ("django.request", "django.security.csrf"):
            logging.getLogger(logger).removeHandler(audit)
        await life.send_input({"type": "lifespan.shutdown"})
        await life.receive_output()


if __name__ == "__main__":
    p.setup()
    asyncio.run(main())
