"""Exercise the actual ASGI cabinet, OAuth and MCP with installed fonts in a fresh database."""

import asyncio
import base64
import datetime
import hashlib
import logging
import os
import secrets
import sys
import tempfile
import uuid
from io import BytesIO
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from probe_disk import ledger
from asgiref.sync import sync_to_async
from asgiref.testing import ApplicationCommunicator
import httpx
from probe_direct_mcp import HiddenFields

tmp = tempfile.TemporaryDirectory()
origin = "https://127.0.0.1"
os.environ.update(
    DJANGO_SETTINGS_MODULE="seller_plugin.settings",
    PLUGIN_DJANGO_SECRET=secrets.token_urlsafe(48),
    PLUGIN_DB_PATH=tmp.name + "/db.sqlite3",
    PLUGIN_ALLOWED_HOSTS="127.0.0.1",
    PLUGIN_PUBLIC_ORIGIN=origin,
    PLUGIN_LOOPBACK_STAGE="0",
    PLUGIN_WORKSPACE_DEFAULT_BYTES="200000000",
    PLUGIN_CHATGPT_LINK_ENABLED="1",
    PLUGIN_CHATGPT_OAUTH_ENABLED="1",
    PLUGIN_CHATGPT_MCP_URL=origin + "/mcp",
)
import django

django.setup()
logging.getLogger("httpx").setLevel(logging.WARNING)
from django.core.management import call_command
from django.contrib.auth import get_user_model
from seller_plugin.models import CustomerAccount, WorkspaceFile
from seller_plugin.asgi import application
from seller_plugin.direct_oauth import CALLBACK
from seller_plugin.disk.ledger import set_quota, quota, DiskError
from seller_plugin.disk.files import Disk


def setup():
    call_command("check")
    call_command("migrate", verbosity=0)
    call_command("makemigrations", check=True, dry_run=True, verbosity=1)
    for i in [1, 2, 3]:
        email = f"quota-{i}@example.test"
        u = get_user_model().objects.create_user(
            email, password=password, is_staff=i == 3, is_superuser=i == 3
        )
        CustomerAccount.objects.create(owner=u, email=email)


password = secrets.token_urlsafe(32)


def client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=application), base_url=origin)


async def login(c, i):
    a = await c.get("/login/")
    r = await c.post(
        "/login/",
        headers={"Origin": origin},
        data={**HiddenFields(a.text).fields, "username": f"quota-{i}@example.test", "password": password},
    )
    assert r.status_code == 302, r.status_code


async def mcp_auth(c, api):
    meta = (await c.get("/.well-known/oauth-authorization-server")).json()
    reg = await api.post(
        meta["registration_endpoint"],
        json={
            "redirect_uris": [CALLBACK],
            "grant_types": ["authorization_code", "refresh_token"],
            "token_endpoint_auth_method": "none",
            "response_types": ["code"],
            "client_name": "Sellrum disk acceptance",
        },
    )
    key = reg.json()["client_id"]
    v = secrets.token_urlsafe(48)
    params = {
        "client_id": key,
        "redirect_uri": CALLBACK,
        "resource": origin + "/mcp",
        "state": secrets.token_hex(18),
        "response_type": "code",
        "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest())
        .decode()
        .rstrip("="),
        "code_challenge_method": "S256",
        "scope": "sellrum.workspace offline_access",
    }
    form = await c.get(meta["authorization_endpoint"], params=params)
    res = await c.post(
        meta["authorization_endpoint"],
        headers={"Origin": origin},
        data={**HiddenFields(form.text).fields, "allow": "true"},
    )
    code = parse_qs(urlsplit(res.headers["location"]).query)["code"][0]
    tok = await api.post(
        meta["token_endpoint"],
        data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": key,
            "redirect_uri": CALLBACK,
            "code_verifier": v,
            "resource": origin + "/mcp",
        },
    )
    api.headers.update(
        {
            "Authorization": "Bearer " + tok.json()["access_token"],
            "Accept": "application/json, text/event-stream",
        }
    )
    info = await rpc(
        api,
        "initialize",
        {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "quota-test", "version": "1"},
        },
    )
    api.headers["MCP-Protocol-Version"] = info["protocolVersion"]


async def rpc(api, method, params):
    r = await api.post(
        "/mcp", json={"jsonrpc": "2.0", "method": method, "params": params, "id": uuid.uuid4().hex}
    )
    assert r.status_code == 200, r.status_code
    msg = r.json()
    assert "result" in msg, str(msg.get("error"))[:250]
    return msg["result"]


async def invoke(api, op, **kw):
    d = await rpc(api, "tools/call", {"name": op, "arguments": kw})
    print(
        op,
        (d.get("structuredContent") or {}).get("request_id"),
        str(d["content"][0]["text"])[:115] if d.get("isError") else "ok",
    )
    return d


async def upload(c, p, url="/workspace/", **fields):
    token = (await c.get("/workspace/")).cookies.get("csrftoken") or c.cookies["csrftoken"]
    with p.open("rb") as src:
        return await c.post(
            url,
            data=fields,
            files={"file": (p.name, src)},
            headers={"Origin": origin, "X-CSRFToken": token},
        )


def sha(data):
    return hashlib.sha256(data).hexdigest()


fonts = Path(os.environ.get("SELLRUM_TEST_FONTS", "/usr/share/fonts"))
big = next(fonts.rglob("NotoColorEmoji.ttf"))
small = next(fonts.rglob("NotoSansMath-Regular.ttf"))


async def verify(c, other, api):
    print(
        datetime.datetime.now(datetime.timezone.utc).isoformat(),
        django.get_version(),
        [(p.name, p.stat().st_size, sha(p.read_bytes())) for p in (big, small)],
    )
    p = await upload(c, big)
    print("Q1 large web", p.status_code)
    r = await upload(c, small)
    assert r.status_code == 302
    fid = r.headers["location"].split("/")[-2]
    dl = await invoke(api, "download_workspace_file", file_id=fid)
    rd = await invoke(api, "read_workspace_file", file_id=fid, size=small.stat().st_size)
    cr = await invoke(
        api,
        "create_workspace_file",
        name="copy.ttf",
        content=base64.b64encode(small.read_bytes()).decode(),
        encoding="base64",
    )
    if "base" in sys.argv:
        assert p.status_code == 413 and all(x.get("isError") for x in (dl, rd, cr))
        print("BASELINE reproduced")
        return
    assert p.status_code == 302
    assert all(not x.get("isError") for x in (dl, rd, cr))
    assert base64.b64decode(dl["content"][0]["resource"]["blob"]) == small.read_bytes()
    assert base64.b64decode(rd["structuredContent"]["content"]) == small.read_bytes()
    xy = p.headers["location"]
    assert (await c.get(xy + "download/")).content == big.read_bytes()
    assert (await other.get(xy + "download/")).status_code == 404
    dl = await invoke(api, "download_workspace_file", file_id=xy.split("/")[-2])
    assert base64.b64decode(dl["content"][0]["resource"]["blob"]) == big.read_bytes()
    print("Q1 PASS")
    # A replacement needs room only for its new bytes. Keep the prior current version.
    large = xy.split("/")[-2]
    base = big.stat().st_size + 2 * small.stat().st_size
    assert (await sync_to_async(quota)(1))["used_bytes"] == base
    await sync_to_async(set_quota)(1, base + small.stat().st_size - 1)
    denied = await upload(c, small, xy, action="replace", revision="1")
    assert denied.status_code == 413, denied.status_code
    assert (await c.get(xy + "download/")).content == big.read_bytes()
    assert (await c.get(xy + "download/?copy=previous")).status_code == 404
    await sync_to_async(set_quota)(1, base + small.stat().st_size)
    assert (await upload(c, small, xy, action="replace", revision="1")).status_code == 302
    assert (await sync_to_async(quota)(1))["remaining_bytes"] == 0
    assert (await c.get(xy + "download/?copy=previous")).content == big.read_bytes()
    old = await invoke(api, "download_workspace_file", file_id=large, copy="previous")
    assert base64.b64decode(old["content"][0]["resource"]["blob"]) == big.read_bytes()
    replaced = await invoke(
        api,
        "update_workspace_file",
        file_id=large,
        revision=2,
        encoding="base64",
        content=base64.b64encode(big.read_bytes()).decode(),
    )
    assert not replaced.get("isError"), replaced["content"][0]["text"]
    assert replaced["structuredContent"]["file"]["revision"] == 3
    assert replaced["structuredContent"]["quota"]["remaining_bytes"] == 0
    restored = await invoke(api, "restore_workspace_file", file_id=large, revision=3)
    assert restored["structuredContent"]["file"]["revision"] == 4
    await sync_to_async(set_quota)(1, 0)
    assert (await c.get(xy + "download/")).content == small.read_bytes()
    assert (await other.get(xy + "download/?copy=previous")).status_code == 404
    assert (await upload(c, small)).status_code == 302
    denied = await invoke(
        api,
        "create_workspace_file",
        name="over.txt",
        content=Path("docs/WORKSPACE-CONTRACT.md").read_text(),
    )
    assert denied["isError"] and "quota_exceeded" in denied["content"][0]["text"]
    assert (await sync_to_async(quota)(1))["used_bytes"] == base + small.stat().st_size
    await sync_to_async(set_quota)(2, big.stat().st_size - 1)
    assert (await upload(other, big)).status_code == 413
    assert (await sync_to_async(quota)(2))["used_bytes"] == 0
    await sync_to_async(set_quota)(2, big.stat().st_size)
    first, second = await asyncio.gather(
        upload(other, big, name="first.ttf"), upload(other, big, name="second.ttf")
    )
    assert sorted([first.status_code, second.status_code]) == [302, 413]
    assert (await sync_to_async(quota)(2))["used_bytes"] == big.stat().st_size
    copies = ledger(Path(tmp.name) / "db.sqlite3", 2)
    assert copies == [(big.read_bytes(), b"", 1)]
    print("Q2 PASS", first.status_code, second.status_code)

    # Export an actual directory of documents. Pick only distinct portable names.
    await sync_to_async(set_quota)(1, None)
    by_name = {f.name: f for f in sorted(fonts.rglob("*.ttf")) if f.name not in (small.name, big.name)}
    chosen = sorted(by_name.values(), key=lambda f: -f.stat().st_size)[:180]
    total = sum(f.stat().st_size for f in chosen)
    assert total > 64 * 1024**2 and len(chosen) > 50

    def batch():
        for path in chosen:
            with path.open("rb") as stream:
                yield path.name, stream, "application/octet-stream"

    inputs = await sync_to_async(Disk(1).attach)(batch())
    keys = [it["file"]["id"] for it in inputs]
    reply = await invoke(api, "export_workspace_data", file_ids=keys)
    link = reply["structuredContent"]["download_url"]
    assert (await other.get(link)).status_code == 404
    result = await c.get(link)
    assert result.status_code == 200, result.status_code
    with ZipFile(BytesIO(result.content)) as archive:
        assert sorted(archive.namelist()) == sorted(p.name for p in chosen)
        for f in chosen:
            assert archive.read(f.name) == f.read_bytes()
    print("Q3 PASS", total, len(chosen), sha(result.content))
    renamed = await invoke(api, "rename_workspace_file", file_id=keys[0], name="renamed.ttf", revision=1)
    assert renamed["structuredContent"]["file"]["revision"] == 2
    assert (await c.get(link)).status_code == 409
    await sync_to_async(atomicity)(large)
    print("Q4 PASS")


async def admin_roundtrip(c, api):
    """Raise this account's quota through the actual staff form, then fill it exactly."""
    path = Path(tmp.name) / "installed-fonts.zip"
    with ZipFile(path, "w", strict_timestamps=False) as archive:
        for f in sorted(fonts.rglob("*")):
            if f.is_file() and not f.is_symlink():
                archive.write(f, f.relative_to(fonts))
    size = path.stat().st_size
    with path.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    before = await sync_to_async(quota)(1)
    amount = before["used_bytes"] + size
    assert size > 200_000_000, "Supply a complete directory of installed fonts for Q6"
    assert (await upload(c, path)).status_code == 413
    assert await sync_to_async(quota)(1) == before
    owner = await CustomerAccount.objects.aget(owner_id=1)
    target = f"/admin/workspace/{owner.pk}/"
    assert (await c.get(target)).status_code == 403
    async with client() as admin:
        await login(admin, 3)
        form = await admin.get(target)
        assert form.status_code == 200
        result = await admin.post(
            target,
            headers={"Origin": origin, "X-CSRFToken": admin.cookies["csrftoken"]},
            data={"action": "save", "expected": str(before["limit_bytes"]), "limit_bytes": str(amount)},
        )
        assert result.status_code == 302
    assert (await sync_to_async(quota)(1))["limit_bytes"] == amount
    res = await upload(c, path)
    assert res.status_code == 302
    url = res.headers["location"]
    get = await c.get(url + "download/")
    assert get.status_code == 200 and len(get.content) == size and sha(get.content) == digest
    del get
    assert (await sync_to_async(quota)(1))["remaining_bytes"] == 0
    data = await invoke(api, "download_workspace_file", file_id=url.split("/")[-2])
    assert data["structuredContent"]["sha256"] == digest
    raw = base64.b64decode(data["content"][0]["resource"]["blob"], validate=True)
    assert len(raw) == size and sha(raw) == digest
    print("Q6 PASS", size, digest, before["used_bytes"], amount)


def atomicity(key):
    from django.db import transaction
    from seller_plugin.models import WorkspaceBlock
    from seller_plugin.disk import blocks

    row = Disk(1).get(key)
    refs = WorkspaceBlock.objects.filter(file=row, digest=row.previous_digest)
    last = refs.order_by("-offset").first()
    with transaction.atomic():
        last.delete()
        try:
            blocks.snapshot(row, True)
        except DiskError as e:
            assert e.code == "changed_file"
        else:
            raise AssertionError("a truncated copy was returned")
        transaction.set_rollback(True)
    with big.open("rb") as source:
        size, digest, _ = blocks.scan(source, big.stat().st_size)
        source.seek(1)
        try:
            with transaction.atomic():
                refs.delete()
                row.size, row.digest = size, digest
                blocks.save(row, source)
        except DiskError as e:
            assert e.code == "changed_file"
        else:
            raise AssertionError("source changed between scan and save")
    restored = Disk(1).get(key)
    assert b"".join(blocks.parts(restored, True)) == big.read_bytes()
    assert b"".join(blocks.parts(restored)) == small.read_bytes()
    assert restored.revision == 4


def migration():
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor
    from seller_plugin.disk import blocks

    def apply(version):
        targets = [("seller_plugin", version)]
        migrator = MigrationExecutor(connection)
        migrator.migrate(targets)
        return migrator.loader.project_state(targets).apps.get_model("seller_plugin", "WorkspaceFile")

    old, new = "0012_unified_workspace", "0013_workspace_blocks"
    legacy = apply(old)
    a = small.read_bytes()
    b = Path("docs/WORKSPACE-CONTRACT.md").read_bytes()
    ref = legacy.objects.create(
        owner_id=1,
        name=small.name,
        size=len(a),
        digest=sha(a),
        content=a,
        previous_content=b,
        previous_size=len(b),
        previous_digest=sha(b),
        revision=2,
    )
    apply(new)
    row = WorkspaceFile.objects.get(pk=ref.pk)
    assert row.updated_at == ref.updated_at and row.previous_text_indexed
    assert b"".join(blocks.parts(row)) == a and b"".join(blocks.parts(row, True)) == b
    original = apply(old).objects.get(pk=ref.pk)
    assert (original.content, original.previous_content, original.revision) == (a, b, 2)
    original.delete()
    apply(new)
    print("Q5 PASS", sha(a), sha(b))


async def original_files(c, api):
    from PIL import Image

    root = Path("/usr/share/wallpapers/Next/contents/images")
    # The former write check counted decoded bytes, separately from schema length.
    text = Path("/usr/share/iso-codes/json/iso_639-3.json").read_bytes()
    copy = await invoke(
        api, "create_workspace_file", name="iso-excerpt.txt", content=text[:131072].decode()
    )
    key = copy["structuredContent"]["file"]["id"]
    change = await invoke(
        api, "update_workspace_file", file_id=key, revision=1, content=text[:131073].decode()
    )
    if "base" in sys.argv:
        assert change["isError"] and "file_too_large" in change["content"][0]["text"]
    else:
        assert change["structuredContent"]["file"]["size"] == 131073
        read = await invoke(api, "read_workspace_file", file_id=key)
        assert read["structuredContent"]["content"].encode() == text[:131073]
        assert read["structuredContent"]["next_offset"] is None
        assert (await invoke(api, "delete_workspace_file", file_id=key, revision=2))["structuredContent"][
            "deleted"
        ] == key
        print("Q7 PASS 131072 -> 131073", sha(text[:131073]))
    for path in [
        root / "3200x1800.png",
        root / "3840x2160.png",
        Path("/usr/share/iso-codes/json/iso_639-3.json"),
    ]:
        size = path.stat().st_size
        resp = await upload(c, path)
        assert resp.status_code == 302
        fid = resp.headers["location"].split("/")[-2]
        result = await invoke(api, "download_workspace_file", file_id=fid)
        if "base" in sys.argv:
            assert result["isError"] and "file_too_large" in result["content"][0]["text"]
            print("Q7 BASELINE", path.name, size)
            continue
        data = base64.b64decode(result["content"][0]["resource"]["blob"], validate=True)
        meta = result["structuredContent"]
        assert (
            path.read_bytes() == data and len(data) == meta["size"] == size and sha(data) == meta["sha256"]
        )
        if path.suffix == ".png":
            assert meta["mime_type"] == "image/png"
            with Image.open(BytesIO(data)) as decoded:
                decoded.load()
                assert decoded.format == "PNG"
                print("Q7 PASS", path.name, size, sha(data), decoded.size)
        else:
            assert meta["mime_type"] == "application/json"
            print("Q7 PASS", path.name, size, sha(data), meta["mime_type"])
        offset = 786430
        sliced = await invoke(api, "read_workspace_file", file_id=fid, offset=offset, size=68571)
        payload = sliced["structuredContent"]
        chunk = (
            payload["content"].encode()
            if payload["encoding"] == "utf8"
            else base64.b64decode(payload["content"])
        )
        assert chunk == data[offset : offset + 68571]
        removed = await invoke(api, "delete_workspace_file", file_id=fid, revision=1)
        assert removed["structuredContent"]["deleted"] == fid


async def main():
    life = ApplicationCommunicator(application, {"type": "lifespan"})
    await life.send_input({"type": "lifespan.startup"})
    assert (await life.receive_output())["type"] == "lifespan.startup.complete"
    try:
        async with client() as c, client() as other, client() as api:
            await login(c, 1)
            await login(other, 2)
            await mcp_auth(c, api)
            if "--formats" in sys.argv:
                await original_files(c, api)
            await verify(c, other, api)
            if "--full-size" in sys.argv:
                await admin_roundtrip(c, api)
    finally:
        await life.send_input({"type": "lifespan.shutdown"})
        await life.wait()


if __name__ == "__main__":
    setup()
    if "base" not in sys.argv:
        migration()
    asyncio.run(main())
