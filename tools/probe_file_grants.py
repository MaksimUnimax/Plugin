"""SR15-244. Isolated account, ZIP snapshot and OAuth lifetime checks for 241."""
import asyncio
import base64
import json
import logging
import os
import re
import secrets
import sys
import tempfile
import uuid
from hashlib import sha256
from pathlib import Path

import httpx
from asgiref.testing import ApplicationCommunicator

from probe_review_cases import MANIFEST, ROOT, authorize, rpc, setup


def second_owner(data):
    from django.contrib.auth import get_user_model
    from seller_plugin.models import CustomerAccount
    from seller_plugin.disk.files import Disk

    email = secrets.token_hex(8) + "@example.test"
    password = secrets.token_urlsafe(42)
    user = get_user_model().objects.create_user(email, email=email, password=password)
    CustomerAccount.objects.create(owner=user, email=email)
    seed, created = Disk(user.pk).create("sizes.csv", data)
    assert created and seed.digest == sha256(data).hexdigest()
    return email, password


async def run(accounts, auth, origin, data):
    from seller_plugin.asgi import application

    def client():
        return httpx.AsyncClient(base_url=origin, trust_env=False, follow_redirects=False,
                                 transport=httpx.ASGITransport(app=application))

    receipts = set()

    async def connect(api, index):
        async with client() as web:
            grant = await authorize(web, api, accounts[index], auth, origin)
        negotiated = await rpc(api, "initialize", dict(protocolVersion="2025-11-25",
                               capabilities={}, clientInfo=dict(name="sr15-244", version="1")))
        api.headers["MCP-Protocol-Version"] = negotiated["protocolVersion"]
        return grant

    async def call(api, name, /, rejection=None, **args):
        reply = await rpc(api, "tools/call", dict(name=name, arguments=args))
        if rejection:
            assert reply.get("isError") and not reply.get("structuredContent"), name
            one, = reply["content"]
            assert one["type"] == "text" and rejection in one["text"], name
            assert not any(word in one["text"] for word in ("snapshot", "https:", "Bearer ", "sizes.csv", "SR15-220"))
            rid = re.search(r"Request ID ([0-9a-f]{32})", one["text"]).group(1)
        else:
            assert not reply.get("isError"), name
            rid = reply["structuredContent"]["request_id"]
        assert rid not in receipts and re.fullmatch(r"[a-f0-9]{32}", rid)
        receipts.add(rid)
        print(name, rejection or "ok", rid, flush=True)
        return reply.get("structuredContent")

    async def verify(api, expected, revision=1, file_id=None):
        listed = await call(api, "list_workspace_files")
        row, = listed["files"]
        assert listed.get("next_page") is None
        assert row["name"] == ("sizes.csv" if revision == 1 else "after.csv")
        assert row["revision"] == revision and row["size"] == len(expected)
        assert not row.get("previous_size") and (file_id is None or row["id"] == file_id)
        quota = await call(api, "get_storage_usage")
        storage = quota.get("storage", quota)
        assert storage["used_bytes"] == len(expected)
        assert storage["remaining_bytes"] == 200000000 - len(expected)
        item = await call(api, "read_workspace_file", file_id=row["id"], revision=revision)
        assert item["content"].encode() == expected and item["next_offset"] is None
        assert item["selection"]["sha256"] == sha256(expected).hexdigest()
        return row["id"]

    life = ApplicationCommunicator(application, {"type": "lifespan"})
    await life.send_input({"type": "lifespan.startup"})
    assert (await life.receive_output())["type"] == "lifespan.startup.complete"
    try:
        async with client() as a, client() as b, client() as issuer:
            meta, cid, refresh = await connect(a, 0)
            await connect(b, 1)
            first = await verify(a, data[0])
            other = await verify(b, data[1])
            assert first != other
            if "--continue-b" not in sys.argv:
                for name in ("read_workspace_file", "download_workspace_file"):
                    await call(b, name, "file_missing", file_id=first, revision=1)
                await call(b, "export_workspace_data", "file_missing", file_ids=[other, first], delivery="mcp")
                await call(b, "update_workspace_file", "file_missing", file_id=first, revision=1,
                           content=data[1].decode(), encoding="utf8")
                await verify(a, data[0], file_id=first)
                await verify(b, data[1], file_id=other)
                print("244-A PASS", list(map(len, data)))
            start = await call(a, "export_workspace_data", file_ids=[first], delivery="mcp", size=32)
            assert start["byte_count"] == start["next_offset"] == 32
            assert base64.b64decode(start["content"], validate=True).startswith(b"PK\x03\x04")
            await call(a, "rename_workspace_file", file_id=first, revision=1, name="after.csv")
            await call(a, "export_workspace_data", "changed_file", file_ids=[first], delivery="mcp",
                       snapshot=start["snapshot"], offset=start["next_offset"])
            await verify(a, data[0], 2, first)
            print("244-B PASS")
            async def renew(value):
                response = await issuer.post(meta["token_endpoint"], data=dict(grant_type="refresh_token",
                        client_id=cid, refresh_token=value, resource=origin+"/mcp"))
                assert "Cookie" not in response.request.headers
                return response
            updated = await renew(refresh)
            assert updated.status_code == 200 and updated.json()["refresh_token"] != refresh
            token = updated.json()["access_token"]
            a.headers["Authorization"] = "Bearer " + token
            checked = await call(a, "read_workspace_file", file_id=first, revision=2)
            assert checked["content"].encode() == data[0]
            revoked = await issuer.post(meta["revocation_endpoint"],
                    data=dict(token=token, client_id=cid, token_type_hint="access_token"))
            assert revoked.status_code == 200
            denied = await a.post("/mcp", json=dict(jsonrpc="2.0", method="tools/call", id=uuid.uuid4().hex,
                        params=dict(name="read_workspace_file", arguments=dict(file_id=first, revision=2))))
            assert denied.status_code == 401 and data[0] not in denied.content
            refused = await renew(updated.json()["refresh_token"])
            assert refused.status_code == 400 and refused.json().get("error") == "invalid_grant"
            assert (await call(b, "read_workspace_file", file_id=other, revision=1))["content"].encode() == data[1]
            print("244-C PASS OAuth 200 200 MCP 401 OAuth 400 invalid_grant")
            async with client() as fresh:
                await connect(fresh, 0)
                await verify(fresh, data[0], 2, first)
                await verify(b, data[1], 1, other)
            print("244-D PASS", len(receipts), "unique receipts")
    finally:
        await life.send_input({"type": "lifespan.shutdown"})
        await life.wait()


if __name__ == "__main__":
    if not __debug__ or os.getuid() == 0 or not str(ROOT).startswith("/tmp/") or any(
            key.startswith(("DJANGO_", "PLUGIN_", "SELLRUM_")) for key in os.environ):
        raise SystemExit("use a non-root private scratch copy and clean environment")
    assert sha256((ROOT.parent/"site.sha256").read_bytes()).hexdigest() == MANIFEST
    with tempfile.TemporaryDirectory() as temp:
        config = json.loads((ROOT/"packaging/sellrum/mcp.json").read_text())["mcpServers"]["sellrum"]
        origin = config["url"].removesuffix("/mcp")
        assert origin == "https://sellrum.kz"
        csv = (ROOT/"packaging/sizes.csv").read_bytes()
        assert sha256(csv).hexdigest() == "ac8a8e73eb2ed3f728350e499ceaee00b7498460a9cf247ff4d393a47ab55601"
        logging.disable(logging.CRITICAL)
        data = (csv, csv.splitlines()[0])
        accounts = (setup(origin, Path(temp)/"grants.sqlite3", csv), second_owner(data[1]))
        asyncio.run(run(accounts, config["extensions"]["com.openai"]["auth"], origin, data))
