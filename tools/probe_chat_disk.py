"""SR15-211. Two isolated API trees, one disposable DB. No real account or browser."""

import asyncio
import base64
import hashlib
import json
import sqlite3
import sys
import uuid
from pathlib import Path

import probe_workspace_quota as p
from django.db import connection

OLD = {"open_workspace_transfer", "prepare_workspace_upload"}
PANELS = {f"ui://sellrum/original-v{n}.html" for n in (1, 2)}
root = Path(sys.argv[2])
db = root / "state.sqlite"
source = Path(sys.argv[3])
old = sys.argv[1] == "before"


async def control(api, method, params):
    r = await api.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": uuid.uuid4().hex,
            "method": method,
            "params": params,
        },
    )
    assert r.status_code == 200
    response = r.json()
    assert "error" in response or response["result"].get("isError"), method


async def run():
    life = p.ApplicationCommunicator(p.application, {"type": "lifespan"})
    await life.send_input({"type": "lifespan.startup"})
    assert (await life.receive_output())["type"] == "lifespan.startup.complete"
    try:
        async with p.client() as c, p.client() as api:
            await p.login(c, 1)
            await p.mcp_auth(c, api)
            items = (await p.rpc(api, "tools/list", {}))["tools"]
            tools = {o["name"]: o for o in items}
            assert len(tools) == len(items)
            uris = {
                o["uri"] for o in (await p.rpc(api, "resources/list", {}))["resources"]
            }
            data = source.read_bytes()
            if old:
                assert OLD <= tools.keys() and PANELS <= uris
                print("210: old commands and both UI resources present", len(tools))
                (root / "direct.json").write_text(
                    json.dumps({k: v for k, v in tools.items() if k not in OLD})
                )
                s = await p.invoke(
                    api,
                    "create_workspace_file",
                    name=source.name,
                    content=base64.b64encode(data).decode(),
                    encoding="base64",
                )
                assert not s.get("isError")
                record = s["structuredContent"]["file"]
                assert record["sha256"] == hashlib.sha256(data).hexdigest()
                (root / "record.json").write_text(json.dumps(record))
                return
            assert not OLD.intersection(tools) and not PANELS.intersection(uris), (
                "card remains"
            )
            assert tools == json.loads((root / "direct.json").read_text())
            print("211-M", len(tools), "unchanged definitions; no card")
            for op in OLD:
                await control(api, "tools/call", {"name": op, "arguments": {}})
            for uri in PANELS:
                await control(api, "resources/read", {"uri": uri})
            print("211-M old tools and URIs rejected 4/4")
            saved = json.loads((root / "record.json").read_text())
            assert await p.WorkspaceFile.objects.acount() == 1
            r = await p.invoke(
                api, "download_workspace_file", file_id=saved["id"], copy="current"
            )
            row = r["structuredContent"]
            raw = base64.b64decode(r["content"][0]["resource"]["blob"], validate=True)
            assert (
                raw == data
                and row["sha256"] == saved["sha256"] == hashlib.sha256(raw).hexdigest()
            )
            assert (
                row["size"] == len(raw) == saved["size"]
                and row["revision"] == saved["revision"] == 1
            )
            assert row["id"] == saved["id"]
            usage = await p.invoke(api, "get_storage_usage")
            assert usage["structuredContent"]["used_bytes"] == len(raw)
            print("211-M original intact", row["id"], len(raw), row["sha256"])
    finally:
        await life.send_input({"type": "lifespan.shutdown"})
        assert (await life.receive_output())["type"] == "lifespan.shutdown.complete"


if __name__ == "__main__":
    assert sys.argv[1] in ("before", "after")
    if old:
        assert not db.exists()
        p.setup()
    else:
        with sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True) as src:
            connection.ensure_connection()
            src.backup(connection.connection)
        # Each local probe process generates a fresh password for its disposable user.
        owner = p.get_user_model().objects.get(username="quota-1@example.test")
        owner.set_password(p.password)
        owner.save(update_fields=["password"])
    asyncio.run(run())
    if old:
        with sqlite3.connect(db) as out:
            connection.ensure_connection()
            connection.connection.backup(out)
    connection.close()
