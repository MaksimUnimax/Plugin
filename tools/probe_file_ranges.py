"""Read real file ranges through Django, OAuth and MCP in a fresh temporary database.

Usage: python tools/probe_file_ranges.py first.pdf second.pdf utf8.md [--baseline]
Use distinct PDFs (second larger than 768 KiB). No live service or external HTTP.
"""

import asyncio
import base64
import hashlib
import json
import sys
from pathlib import Path

import probe_workspace_quota as p
from django.urls import reverse

from seller_plugin.models import StageIdentity


def raw(response):
    value = response["content"]
    if response["encoding"] == "base64":
        return base64.b64decode(value, validate=True)
    assert response["encoding"] == "utf8"
    return value.encode()


async def probe(web, api, second_api):
    files = [Path(path) for path in sys.argv[1:3]]
    before, after = [path.read_bytes() for path in files]
    assert (
        len(before) > 400 and len(after) > 786431 and before[200:400] != after[200:400]
    )
    print(
        "SOURCE",
        [(len(blob), hashlib.sha256(blob).hexdigest()) for blob in (before, after)],
    )
    tools = (await p.rpc(api, "tools/list", {}))["tools"]
    catalog = {tool["name"]: tool for tool in tools}
    assert len(tools) == len(catalog)
    print(
        "TOOLS",
        len(tools),
        sorted(catalog["read_workspace_file"]["inputSchema"]["properties"]),
    )
    if "--catalog" in sys.argv:
        Path(sys.argv[sys.argv.index("--catalog") + 1]).write_text(
            json.dumps(catalog, sort_keys=True)
        )
    response = await p.upload(web, files[0])
    assert response.status_code == 302
    loc = response.headers["location"]
    key = loc.split("/")[-2]

    async def read(**args):
        return await p.invoke(api, "read_workspace_file", file_id=key, **args)

    first = (await read(size=200))["structuredContent"]
    assert raw(first) == before[:200] and first["file"]["revision"] == 1
    assert first["next_offset"] == 200
    if "--baseline" not in sys.argv:
        missing = await read(size=1, revision=1, copy="previous")
        assert missing.get("isError") and "no_previous" in missing["content"][0]["text"]
    replace = await p.upload(web, files[1], loc, action="replace", revision="1")
    assert replace.status_code == 302
    if "--baseline" in sys.argv:
        current = (await read(offset=200, size=200))["structuredContent"]
        assert raw(current) == after[200:400] and current["file"]["revision"] == 2
        mixed = raw(first) + raw(current)
        assert mixed not in (before[:400], after[:400])
        for option in ({"revision": 1}, {"copy": "previous"}):
            reply = await read(offset=200, size=200, **option)
            if reply.get("isError"):
                print("BASELINE", option, "rejected", reply["content"][0]["text"][:150])
            else:
                chunk = reply["structuredContent"]
                print(
                    "BASELINE",
                    option,
                    "rev",
                    chunk["file"]["revision"],
                    "new bytes",
                    raw(chunk) == after[200:400],
                )
        print("BASELINE two offsets came from different revisions")
        return

    async def invoke(action, actor=api, **args):
        return await p.invoke(actor, action, file_id=key, **args)

    def rejected(reply, error):
        assert reply.get("isError") and not reply.get("structuredContent"), (
            f"unexpected success: {error}"
        )
        assert all(item["type"] == "text" for item in reply["content"])
        assert error in reply["content"][0]["text"], (
            error,
            reply["content"][0]["text"][:150],
        )

    def segment(reply, expected, copy, rev, offset, size):
        assert not reply.get("isError")
        part = reply["structuredContent"]
        assert part["file"]["id"] == key and part["file"]["revision"] == rev
        assert part["selection"] == {
            "copy": copy,
            "revision": rev,
            "size": len(expected),
            "sha256": hashlib.sha256(expected).hexdigest(),
        }
        data = raw(part)
        assert data == expected[offset : offset + size]
        assert part["offset"] == offset and part["byte_count"] == len(data)
        end = offset + len(data)
        assert part["next_offset"] == (end if end < len(expected) else None)
        return part["next_offset"], data

    rejected(await read(offset=200, size=200, revision=1), "changed_file")
    print("PASS stale continuation")
    for mode in ("embedded", "resource_link"):
        rejected(
            await invoke("download_workspace_file", delivery=mode, revision=1),
            "changed_file",
        )
    for field in ({"revision": 0}, {"revision": True}, {"copy": "invalid"}):
        rejected(await read(size=100, **field), "validation error")
    assert set(catalog["read_workspace_file"]["inputSchema"]["properties"]) == {
        "file_id",
        "copy",
        "revision",
        "size",
        "offset",
    }
    assert "revision" in catalog["download_workspace_file"]["inputSchema"]["properties"]
    assert (await p.sync_to_async(p.quota)(1))["used_bytes"] == len(before) + len(after)
    await p.sync_to_async(p.set_quota)(1, len(before) + len(after))
    full = await p.sync_to_async(p.quota)(1)
    assert full["remaining_bytes"] == 0
    segment(await read(size=200), after, "current", 2, 0, 200)
    for copy, expected in (("current", after), ("previous", before)):
        args = {"copy": copy, "revision": 2}
        for action in ("read_workspace_file", "download_workspace_file"):
            rejected(await invoke(action, second_api, **args), "file_missing")
        for pos, n in [
            (0, 1),
            (len(expected) - 3, 1024),
            (len(expected), 9),
            (len(expected) + 3, 9),
        ]:
            segment(await read(offset=pos, size=n, **args), expected, copy, 2, pos, n)
        offset = 0
        parts = []
        while offset is not None:
            size = 1000003
            reply = await read(offset=offset, size=size, **args)
            offset, data = segment(reply, expected, copy, 2, offset, size)
            parts.append(data)
        assert b"".join(parts) == expected
        print(
            "PASS ranges",
            copy,
            len(parts),
            len(expected),
            hashlib.sha256(expected).hexdigest(),
        )
        embedded = await invoke("download_workspace_file", **args)
        assert (
            base64.b64decode(embedded["content"][0]["resource"]["blob"], validate=True)
            == expected
        )
        assert embedded["structuredContent"]["copy"] == copy
        assert embedded["structuredContent"]["revision"] == 2
        link = await invoke("download_workspace_file", delivery="resource_link", **args)
        assert link["content"][0]["type"] == "resource_link"
        url = link["content"][0]["uri"]
        response = await api.get(url)
        assert response.status_code == 200 and response.content == expected, (
            response.status_code
        )
        other_response = await second_api.get(url)
        assert other_response.status_code == 404 and not other_response.content
        print("PASS embedded and private link", copy)
    assert await p.sync_to_async(p.quota)(1) == full
    assert (await web.get(loc + "download/")).content == after
    assert (await web.get(loc + "download/?copy=previous")).content == before
    assert await p.sync_to_async(p.WorkspaceFile.objects.count)() == 1
    print("PASS both owners, exact quota, independent copies")
    restored = await invoke("restore_workspace_file", revision=2)
    assert restored["structuredContent"]["file"]["revision"] == 3
    for copy, expected in (("previous", after), ("current", before)):
        rejected(await read(offset=200, size=50, revision=2, copy=copy), "changed_file")
        segment(
            await read(offset=200, size=50, revision=3, copy=copy),
            expected,
            copy,
            3,
            200,
            50,
        )
    # The larger file is now previous. Cross block boundaries, then read to EOF.
    head = (await read(size=786431, copy="previous", revision=3))["structuredContent"]
    tail = (await read(offset=head["next_offset"], copy="previous", revision=3))[
        "structuredContent"
    ]
    assert head["next_offset"] == 786431 and tail["next_offset"] is None
    assert raw(head) + raw(tail) == after
    assert await p.sync_to_async(p.quota)(1) == full
    assert (await invoke("delete_workspace_file", revision=3))["structuredContent"][
        "deleted"
    ] == key
    rejected(await read(offset=250, size=4, revision=3), "file_missing")
    assert (await p.sync_to_async(p.quota)(1))["used_bytes"] == 0
    assert await p.sync_to_async(p.WorkspaceFile.objects.count)() == 0
    print("PASS restore, previous across blocks, delete, final quota")

    # Use the real project contract to test a range ending inside a UTF-8 character.
    doc = Path(sys.argv[3])
    source = doc.read_bytes()
    text = source.decode()
    boundary = next(i + 1 for i, c in enumerate(source) if c >= 192)
    create = await p.invoke(api, "create_workspace_file", name=doc.name, content=text)
    key = create["structuredContent"]["file"]["id"]
    one = (await read(size=boundary))["structuredContent"]
    two = (await read(offset=one["next_offset"], revision=1))["structuredContent"]
    assert raw(one) + raw(two) == source
    assert raw((await read())["structuredContent"]) == source
    print("PASS split UTF8 and legacy full read")

    family = (
        await StageIdentity.objects.aget(
            owner_id=1, channel=StageIdentity.Channel.DIRECT
        )
    ).subject
    denied = await web.post(
        reverse("chatgpt_revoke", args=[family]),
        headers={"Origin": p.origin, "X-CSRFToken": web.cookies["csrftoken"]},
    )
    assert denied.status_code == 302
    response = await api.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "read_workspace_file",
                "arguments": {
                    "file_id": key,
                    "revision": 1,
                    "offset": boundary,
                    "size": 50,
                },
            },
        },
    )
    assert (
        response.status_code == 401
        and source[boundary : boundary + 50] not in response.content
    )
    print("PASS grant revoked between reads", response.status_code)


async def main():
    life = p.ApplicationCommunicator(p.application, {"type": "lifespan"})
    await life.send_input({"type": "lifespan.startup"})
    assert (await life.receive_output())["type"] == "lifespan.startup.complete"
    try:
        async with (
            p.client() as web,
            p.client() as api,
            p.client() as other,
            p.client() as second_api,
        ):
            await p.login(web, 1)
            await p.mcp_auth(web, api)
            await p.login(other, 2)
            await p.mcp_auth(other, second_api)
            await probe(web, api, second_api)
    finally:
        await life.send_input({"type": "lifespan.shutdown"})
        await life.wait()


if __name__ == "__main__":
    p.setup()
    asyncio.run(main())
