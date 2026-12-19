"""Real ASGI, SQLite, OAuth and MCP ZIP transfer. No external service or sockets.

Run python tools/probe_mcp_zip.py /path/to/small.jpg /path/to/large.ttf
Use --baseline on the parent revision and --catalog <file> to save its tool list.
"""
import argparse
import asyncio
import base64
import datetime
import io
import json
from pathlib import Path
from zipfile import ZipFile

import probe_workspace_quota as p
from django.urls import reverse
from seller_plugin.models import StageIdentity, WorkspaceExport

TOOL = "export_workspace_data"


def verify_archive(data, originals):
    with ZipFile(io.BytesIO(data)) as archive:
        assert archive.testzip() is None
        assert archive.namelist() == sorted(originals)
        for name, source in originals.items():
            assert archive.read(name) == source


async def run(web, api, second, args):
    print(datetime.datetime.now(datetime.timezone.utc).isoformat())
    originals = {path.name: path.read_bytes() for path in args.paths}
    assert len(originals) == 2 and args.paths[0].stat().st_size < 786432 < args.paths[1].stat().st_size
    catalog = {tool["name"]: tool for tool in (await p.rpc(api, "tools/list", {}))["tools"]}
    if args.catalog:
        args.catalog.write_text(json.dumps(catalog, sort_keys=True))
    fields = catalog[TOOL]["inputSchema"]["properties"]
    print("Catalog", len(catalog), sorted(fields))
    ids = []
    for path in args.paths:
        print(path.name, len(originals[path.name]), p.sha(originals[path.name]))
        result = await p.upload(web, path)
        assert result.status_code == 302, result.status_code
        ids.append(result.headers["location"].split("/")[-2])
    total = sum(map(len, originals.values()))
    await p.sync_to_async(p.set_quota)(1, total)

    async def inventory():
        listing = (await p.invoke(api, "list_workspace_files"))["structuredContent"]
        assert listing["quota"] == dict(used_bytes=total, limit_bytes=total, remaining_bytes=0)
        assert {f["id"] for f in listing["files"]} == set(ids)
        return listing["files"]

    before = await inventory()
    link = await p.invoke(api, TOOL, file_ids=ids)
    info = link["structuredContent"]
    assert info["download_url"] and not {"content", "data", "blob"} & info.keys()
    assert all(c["type"] == "text" for c in link["content"])
    response = await web.get(info["download_url"])
    assert response.status_code == 200
    verify_archive(response.content, originals)
    print("Original method", sorted(info), response.status_code, len(response.content), p.sha(response.content))
    if args.baseline:
        assert "delivery" not in fields
        print("238-A link only")
        return
    await check_bytes(web, api, second, ids, originals, response.content, before, inventory)


async def check_bytes(web, api, second, ids, originals, expected, before, inventory):
    from seller_plugin.disk.export import _layouts

    async def get(actor=api, keys=ids, **fields):
        return await p.invoke(actor, TOOL, file_ids=keys, delivery="mcp", **fields)

    def rejected(reply, code):
        assert reply.get("isError") and not reply.get("structuredContent"), f"unexpected success: {code}"
        assert all(c["type"] == "text" for c in reply["content"])
        assert code in reply["content"][0]["text"] and "download_url" not in str(reply)

    def read(reply, offset=0):
        assert not reply.get("isError")
        part = reply["structuredContent"]
        assert part["encoding"] == "base64" and part["mime_type"] == "application/zip"
        assert "download_url" not in part and "ticket=" not in str(reply)
        data = base64.b64decode(part["content"], validate=True)
        assert part["offset"] == offset and part["byte_count"] == len(data)
        stop = offset + len(data)
        assert part["next_offset"] == (stop if stop < part["size"] else None)
        return part, data

    tickets = await WorkspaceExport.objects.acount()
    short, data = read(await get(keys=ids[:1]))
    assert len(data) == short["size"] and p.sha(data) == short["sha256"]
    name = next(iter(originals))
    verify_archive(data, {name: originals[name]})
    print("238-B short", len(data), p.sha(data))

    first, data = read(await get(size=103))
    snapshot = first["snapshot"]
    assert len(data) == 103 and data == expected[:103]
    assert first["size"] == len(expected) and first["sha256"] == p.sha(expected)
    assert len(first["files"]) == len(ids) and {f["id"] for f in first["files"]} == set(ids)
    assert all(f["revision"] == 1 and f["sha256"] == p.sha(originals[f["name"]]) for f in first["files"])
    follow = dict(snapshot=snapshot, offset=first["next_offset"], size=103)
    rejected(await get(second, **follow), "file_missing")
    rejected(await get(offset=103), "invalid_request")
    rejected(await get(keys=ids[:1], **follow), "changed_file")
    rejected(await get(keys=ids + ids[:1]), "invalid_export_selection")
    rejected(await p.invoke(api, TOOL, file_ids=ids, **follow), "invalid_request")
    print("238-C owner, required snapshot, selection, duplicate IDs and mode PASS")

    _layouts.clear()  # A continuation must not depend on process-local state.
    result = bytearray(data)
    cursor = first["next_offset"]
    calls = 1
    while cursor is not None:
        part, piece = read(
            await get(keys=ids[::-1], snapshot=snapshot, offset=cursor, size=1_000_003), cursor
        )
        assert part["snapshot"] == snapshot and part["sha256"] == first["sha256"]
        assert part["size"] == len(expected) and part["files"] == first["files"]
        assert piece == expected[cursor:cursor + 1_000_003] and piece
        result.extend(piece)
        cursor = part["next_offset"]
        calls += 1
    assert result == expected and p.sha(result) == first["sha256"]
    verify_archive(result, originals)
    for position in (len(result), len(result) + 1):
        part, piece = read(await get(snapshot=snapshot, offset=position), position)
        assert not piece and part["next_offset"] is None
    assert await inventory() == before and await WorkspaceExport.objects.acount() == tickets
    print("238-B ZIP identical, calls, bytes, sha256", calls, len(result), p.sha(result))
    print("238-C cold continuation, EOF, no new tickets, full quota, unchanged files PASS")

    # A rename and a rename back preserve both name and bytes but advance revision.
    path = next(iter(originals))
    for rev, new in enumerate(["проверка-" + path, path], 1):
        updated = await p.invoke(api, "rename_workspace_file", file_id=ids[0], revision=rev, name=new)
        assert updated["structuredContent"]["file"]["revision"] == rev + 1
        rejected(await get(**follow), "changed_file")
    new, _ = read(await get(size=103))
    assert new["snapshot"] != snapshot and new["sha256"] == first["sha256"]
    family = (await StageIdentity.objects.aget(owner_id=1, channel=StageIdentity.Channel.DIRECT)).subject
    denied = await web.post(reverse("chatgpt_revoke", args=[family]),
                            headers={"Origin": p.origin, "X-CSRFToken": web.cookies["csrftoken"]})
    assert denied.status_code == 302
    response = await api.post("/mcp", json={
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": TOOL, "arguments": dict(file_ids=ids, delivery="mcp",
                                                     snapshot=new["snapshot"], offset=103, size=103)},
    })
    assert response.status_code == 401 and base64.b64encode(expected[103:206]) not in response.content
    print("238-C stale snapshot after rename and rename back PASS, revoked", response.status_code)


async def main(args):
    life = p.ApplicationCommunicator(p.application, {"type": "lifespan"})
    await life.send_input({"type": "lifespan.startup"})
    assert (await life.receive_output())["type"] == "lifespan.startup.complete"
    try:
        async with p.client() as web, p.client() as api, p.client() as other, p.client() as second:
            await p.login(web, 1)
            await p.mcp_auth(web, api)
            await p.login(other, 2)
            await p.mcp_auth(other, second)
            await run(web, api, second, args)
    finally:
        await life.send_input({"type": "lifespan.shutdown"})
        await life.wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("paths", type=Path, nargs=2)
    parser.add_argument("--baseline", action="store_true")
    parser.add_argument("--catalog", type=Path)
    options = parser.parse_args()
    p.setup()
    asyncio.run(main(options))
