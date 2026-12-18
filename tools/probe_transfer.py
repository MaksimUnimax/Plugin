"""SR15-208. Exercise new transfer paths only, on an isolated Django ASGI app.

Supply two different real files. An optional third argument is the baseline
tools/list array. No external traffic or replay of historical RPC responses.
"""

import asyncio
import json
import sys
from hashlib import sha256
from pathlib import Path
from uuid import UUID

import probe_workspace_quota as p
from asgiref.sync import sync_to_async

from seller_plugin.disk.transfer import widget_origin
from seller_plugin.models import StageIdentity

VIEW = "open_workspace_transfer"
PREPARE = "prepare_workspace_upload"
ORIGIN = widget_origin()


async def tool(api, op, error=None, **args):
    data = await p.rpc(api, "tools/call", {"name": op, "arguments": args})
    if error:
        assert data.get("isError") and error in data["content"][0]["text"], error
        return
    assert not data.get("isError"), data["content"][0]["text"][:150]
    secret = data.pop("_meta")["sellrumProof"]
    assert (
        secret and secret not in json.dumps(data) and "_proof" not in json.dumps(data)
    )
    return data["structuredContent"], secret


async def wire(c, method, proof, expected, body=None, origin=ORIGIN):
    h = {"Authorization": "Sellrum-Transfer " + proof, "Origin": origin}
    if body is not None:
        h["Content-Type"] = "application/octet-stream"
    r = await c.request(method, "/workspace/", headers=h, content=body)
    assert r.status_code == expected, (
        method,
        r.status_code,
        expected,
        r.text[:100] if r.is_error else "",
    )
    if r.is_success:
        assert (
            r.headers["access-control-allow-origin"] == ORIGIN
            and "no-store" in r.headers["cache-control"]
        )
        assert len(r.headers["x-request-id"]) == 32
    return r


async def check(c, other, api, second, browser, files, baseline):
    await p.login(c, 1)
    await p.login(other, 2)
    await p.mcp_auth(c, api)
    await p.mcp_auth(other, second)
    methods = (await p.rpc(api, "tools/list", {}))["tools"]
    commands = {v["name"]: v for v in methods}
    assert len(commands) == len(methods)
    assert commands.pop(PREPARE)["_meta"]["ui"]["visibility"] == ["app"]
    uri = commands.pop(VIEW)["_meta"]["ui"]["resourceUri"]
    if baseline:
        before = {v["name"]: v for v in json.loads(Path(baseline).read_text())}
        assert before == commands, (
            before.keys() ^ commands.keys(),
            [
                key
                for key in before.keys() & commands.keys()
                if before[key] != commands[key]
            ],
        )
    resources = await p.rpc(api, "resources/read", {"uri": uri})
    (page,) = resources["contents"]
    assert page["mimeType"] == "text/html;profile=mcp-app"
    assert "__SELLRUM_ORIGIN__" not in page["text"] and p.origin in page["text"]
    assert page["_meta"]["ui"]["csp"]["connectDomains"] == [p.origin]
    preflight = await browser.options(
        "/workspace/",
        headers={
            "Origin": ORIGIN,
            "Access-Control-Request-Method": "PUT",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )
    assert (
        preflight.status_code == 204
        and preflight.headers["access-control-allow-origin"] == ORIGIN
    )
    print("208-A", len(commands), "retained, resource, preflight", flush=True)
    views = []
    used = 0
    for f in files:
        body = f.read_bytes()
        digest = sha256(body).hexdigest()
        info, card = await tool(api, VIEW)
        assert info["mode"] == "upload"
        opts = {"card": card, "name": f.name, "size": len(body), "sha256": digest}
        await tool(second, PREPARE, "transfer_unavailable", **opts)
        _, key = await tool(api, PREPARE, **opts)
        await wire(browser, "PUT", key, 403, body, origin=p.origin)
        await wire(browser, "PUT", key, 422, body[:-1])
        await wire(browser, "PUT", key, 422, body[1:] + body[:1])
        await wire(browser, "GET", key, 403)
        assert (await sync_to_async(p.quota)(1))["used_bytes"] == used
        used += len(body)
        await sync_to_async(p.set_quota)(1, used - 1)
        await wire(browser, "PUT", key, 413, body)
        assert (await sync_to_async(p.quota)(1))["used_bytes"] == used - len(body)
        await sync_to_async(p.set_quota)(1, used)
        saved = (await wire(browser, "PUT", key, 200, body)).json()
        row = saved["file"]
        assert saved["created"] and saved["quota"]["used_bytes"] == used
        assert row["size"] == len(body) and row["sha256"] == digest
        again = (await wire(browser, "PUT", key, 200, body)).json()
        assert (
            not again["created"]
            and again["file"] == row
            and again["quota"] == saved["quota"]
        )
        await tool(second, VIEW, "file_missing", file_id=row["id"])
        data, token = await tool(api, VIEW, file_id=row["id"])
        assert (
            data["id"] == row["id"]
            and data["revision"] == 1
            and data["sha256"] == digest
        )
        assert (await other.get(data["device_url"])).status_code == 404
        assert (await c.get(data["device_url"])).content == body
        await wire(browser, "GET", token + "x", 403)
        result = await wire(browser, "GET", token, 200)
        assert result.content == body and sha256(result.content).hexdigest() == digest
        print(
            "208-B",
            f.suffix,
            len(body),
            digest,
            saved["request_id"],
            result.headers["x-request-id"],
            flush=True,
        )
        views.append((data, token, body, key))
        await sync_to_async(p.set_quota)(1, None)
    a, old, source, key = views[0]
    _b, current, other_bytes, _ = views[1]
    await sync_to_async(p.Disk(1).change)(UUID(a["id"]), 1, "update", other_bytes)
    await wire(browser, "GET", old, 409)
    assert (await c.get(a["device_url"])).status_code == 404
    for version, payload in (("current", other_bytes), ("previous", source)):
        data, token = await tool(api, VIEW, file_id=a["id"], copy=version)
        assert data["revision"] == 2 and data["copy"] == version
        assert (await wire(browser, "GET", token, 200)).content == payload
        assert (await c.get(data["device_url"])).content == payload
    family = await sync_to_async(
        lambda: StageIdentity.objects.get(owner_id=1).subject
    )()
    r = await c.post(
        "/chat/connect/" + family + "/revoke/",
        headers={"Origin": p.origin, "X-CSRFToken": c.cookies["csrftoken"]},
    )
    assert r.status_code == 302, r.status_code
    await wire(browser, "GET", current, 403)
    await wire(browser, "PUT", key, 403, source)
    assert (await sync_to_async(p.quota)(2))["used_bytes"] == 0
    assert (await tool(second, VIEW))[0]["mode"] == "upload"
    print(
        "208-B PASS. Owner isolation, binding, both revisions, revoked OAuth grants and quota."
    )


async def main():
    life = p.ApplicationCommunicator(p.application, {"type": "lifespan"})
    await life.send_input({"type": "lifespan.startup"})
    assert (await life.receive_output())["type"] == "lifespan.startup.complete"
    try:
        async with (
            p.client() as c,
            p.client() as other,
            p.client() as api,
            p.client() as second,
            p.client() as browser,
        ):
            await check(
                c,
                other,
                api,
                second,
                browser,
                list(map(Path, sys.argv[1:3])),
                sys.argv[3] if len(sys.argv) > 3 else None,
            )
    finally:
        await life.send_input({"type": "lifespan.shutdown"})
        assert (await life.receive_output())["type"] == "lifespan.shutdown.complete"


if __name__ == "__main__":
    assert len(sys.argv) in (3, 4)
    p.setup()
    asyncio.run(main())
