"""Verify direct MCP download metadata and both copies using two distinct real PDFs."""

import asyncio
import base64
import hashlib
import re
import sys
from pathlib import Path

import probe_workspace_quota as p
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

TOOL = "download_workspace_file"
FIELDS = {"id", "name", "copy", "revision", "size", "sha256", "mime_type", "request_id"}


def inspect_catalog(tools):
    matches = [t for t in tools if t.name == TOOL]
    assert len(matches) == 1
    schema = matches[0].outputSchema
    assert schema and schema["type"] == "object", "missing outputSchema"
    assert schema["additionalProperties"] is False
    assert set(schema["properties"]) == set(schema["required"]) == FIELDS
    for key, entry in schema["properties"].items():
        assert entry["type"] == ("integer" if key in {"size", "revision"} else "string")
    assert set(schema["properties"]["copy"]["enum"]) == {"previous", "current"}


async def exercise(session, earlier, latest):
    await session.initialize()
    inspect_catalog((await session.list_tools()).tools)
    ids = set()

    async def call(tool, **kwargs):
        result = await session.call_tool(tool, kwargs)
        if result.isError:
            assert not result.structuredContent
            assert all(c.type == "text" for c in result.content)
            raise AssertionError(
                f"{tool} rejected, no file returned: {result.content[0].text[:160]}"
            )
        receipt = result.structuredContent["request_id"]
        assert re.fullmatch("[0-9a-f]{32}", receipt) and receipt not in ids
        ids.add(receipt)
        print(tool, receipt)
        return result

    name = latest.name
    old, new = earlier.read_bytes(), latest.read_bytes()
    assert old != new and all(x.startswith(b"%PDF-") for x in (old, new))
    created = await call(
        "create_workspace_file",
        name=name,
        encoding="base64",
        content=base64.b64encode(old).decode("ascii"),
    )
    assert created.structuredContent["created"]
    key = created.structuredContent["file"]["id"]
    missing = await session.call_tool(TOOL, {"file_id": key, "copy": "previous"})
    assert missing.isError and not missing.structuredContent
    assert len(missing.content) == 1 and missing.content[0].type == "text"
    assert "no_previous" in missing.content[0].text, missing.content[0].text[:100]
    print("no_previous", missing.content[0].text[-50:])
    changed = await call(
        "update_workspace_file",
        file_id=key,
        revision=1,
        encoding="base64",
        content=base64.b64encode(new).decode("ascii"),
    )
    assert changed.structuredContent["file"]["revision"] == 2

    for copy, raw in (("current", new), ("previous", old)):
        result = await call(TOOL, file_id=key, copy=copy)
        meta = result.structuredContent
        assert meta == {
            "id": key,
            "name": name,
            "copy": copy,
            "revision": 2,
            "size": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "mime_type": "application/pdf",
            "request_id": meta["request_id"],
        }
        assert len(result.content) == 1 and result.content[0].type == "resource"
        res = result.content[0].resource
        assert str(res.uri) == f"sellrum://workspace/files/{key}?copy={copy}"
        assert res.mimeType == meta["mime_type"]
        assert base64.b64decode(res.blob, validate=True) == raw
        print(copy, key, len(raw), meta["sha256"])

    quota = (await call("get_storage_usage")).structuredContent
    assert quota["used_bytes"] == len(old) + len(new)
    assert quota["remaining_bytes"] == quota["limit_bytes"] - quota["used_bytes"]
    print("PASS", quota["used_bytes"], "bytes")


async def run(earlier, latest):
    life = p.ApplicationCommunicator(p.application, {"type": "lifespan"})
    await life.send_input({"type": "lifespan.startup"})
    assert (await life.receive_output())["type"] == "lifespan.startup.complete"
    try:
        async with p.client() as c, p.client() as api:
            await p.login(c, 1)
            await p.mcp_auth(c, api)
            async with (
                streamable_http_client(
                    p.origin + "/mcp", http_client=api, terminate_on_close=False
                ) as (read, write, _),
                ClientSession(read, write) as session,
            ):
                await exercise(session, earlier, latest)
    finally:
        await life.send_input({"type": "lifespan.shutdown"})
        await life.receive_output()


if __name__ == "__main__":
    first, second = map(Path, sys.argv[1:])
    p.setup()
    asyncio.run(run(first, second))
