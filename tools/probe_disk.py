"""Live disk acceptance on loopback HTTPS with two workers and a private database."""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, ExitStack
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
from threading import Barrier
import time
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4
from zipfile import ZipFile

import requests
from probe_direct_mcp import HiddenFields

ROOT = Path(__file__).resolve().parents[1]
RUN = uuid4().hex
DEFAULT = 200_000_000


def event(label, **fields):
    print(json.dumps(dict(time=datetime.now(timezone.utc).isoformat(), run=RUN,
                          step=label, **fields), ensure_ascii=False), flush=True)


def session(cert):
    s = requests.Session()
    s.headers["Connection"] = "close"
    s.trust_env = False
    s.verify = str(cert)
    return s


def login(s, origin, name, password):
    form = s.get(origin + "/login/", timeout=8)
    response = s.post(origin + "/login/", headers={"Origin": origin}, data={
        **HiddenFields(form.text).fields, "username": name, "password": password,
    }, timeout=8, allow_redirects=False)
    assert response.status_code == 302 and "sessionid" in s.cookies


def grant(s, origin):
    from seller_plugin.direct_oauth import CALLBACK
    metadata = s.get(origin + "/.well-known/oauth-authorization-server", timeout=8).json()
    with session(s.verify) as app:
        client = app.post(metadata["registration_endpoint"], json={
            "redirect_uris": [CALLBACK], "grant_types": ["authorization_code", "refresh_token"],
            "token_endpoint_auth_method": "none", "response_types": ["code"],
            "client_name": "Sellrum disk acceptance",
        }, timeout=8)
        assert client.status_code == 201
        key = client.json()["client_id"]
        verifier = secrets.token_urlsafe(48)
        state = secrets.token_urlsafe(32)
        challenge = base64.urlsafe_b64encode(sha256(verifier.encode()).digest()).decode().rstrip("=")
        auth = metadata["authorization_endpoint"]
        page = s.get(auth, params={
            "client_id": key, "redirect_uri": CALLBACK, "resource": origin + "/mcp",
            "state": state, "response_type": "code", "code_challenge": challenge,
            "code_challenge_method": "S256", "scope": "sellrum.workspace offline_access",
        }, timeout=8)
        assert page.status_code == 200 and "Подключать магазин не требуется" in page.text
        approved = s.post(auth, headers={"Origin": origin},
                          data={**HiddenFields(page.text).fields, "allow": "true"},
                          timeout=8, allow_redirects=False)
        assert approved.status_code == 302
        params = parse_qs(urlsplit(approved.headers["Location"]).query)
        assert params["state"] == [state]
        result = app.post(metadata["token_endpoint"], data={
            "grant_type": "authorization_code", "code": params["code"][0], "code_verifier": verifier,
            "client_id": key, "redirect_uri": CALLBACK, "resource": origin + "/mcp",
        }, timeout=8)
        assert result.status_code == 200
        return result.json()["access_token"]


class Client:
    def __init__(self, base, cert, token, label):
        self.session = session(cert)
        self.label = label
        self.base = base
        self.session.headers.update({"Authorization": "Bearer " + token,
                                     "Accept": "application/json, text/event-stream"})
        init = self.rpc("initialize", {
            "protocolVersion": "2025-11-25", "capabilities": {},
            "clientInfo": {"name": "Sellrum disk acceptance", "version": "1"},
        })
        self.session.headers["MCP-Protocol-Version"] = init["protocolVersion"]
        self.rpc("notifications/initialized", {})

    def rpc(self, method, params):
        data = {"jsonrpc": "2.0", "method": method, "params": params}
        if not method.startswith("notifications/"):
            data["id"] = uuid4().hex
        res = self.session.post(self.base + "/mcp", json=data, timeout=30)
        if "id" not in data:
            assert res.status_code == 202
            return
        assert res.status_code == 200, res.status_code
        body = res.json()
        assert body["id"] == data["id"] and "result" in body, list(body)
        return body["result"]

    def call(self, name, /, *, error=None, **args):
        reply = self.rpc("tools/call", {"name": name, "arguments": args})
        if reply.get("isError"):
            msg = reply["content"][0]["text"]
            found = re.search(r"(\w+)\. Request ID ([0-9a-f]{32})", msg)
            assert found, "Unexpected error in " + name
            status, rid = found.groups()
            event(name, client=self.label, status=status, receipt=rid)
            assert status == error or error == "race" and status == "quota_exceeded", (name, status, error)
            return status
        result = reply["structuredContent"]
        assert re.fullmatch("[0-9a-f]{32}", result["request_id"])
        facts = {k: result[k] for k in ("created", "revision", "size", "sha256", "limit_bytes",
                                        "remaining_bytes", "used_bytes", "deleted", "quota") if k in result}
        if "file" in result:
            facts.update({k: result["file"][k] for k in ("id", "revision", "size", "sha256")})
        if "files" in result:
            facts["count"] = len(result["files"])
        event(name, client=self.label, status="ok", receipt=result["request_id"], **facts)
        assert error in (None, "race"), (name, error)
        if name == "download_workspace_file":
            result["bytes"] = base64.b64decode(reply["content"][0]["resource"]["blob"], validate=True)
        return result

    def usage(self, used, limit=DEFAULT):
        data = self.call("get_storage_usage")
        assert (data["used_bytes"], data["limit_bytes"], data["remaining_bytes"]) == (
            used, limit, max(0, limit-used))

    def download(self, fid, raw, copy="current"):
        data = self.call("download_workspace_file", file_id=fid, copy=copy)
        assert data["bytes"] == raw and data["sha256"] == sha256(raw).hexdigest()


@contextmanager
def worker(listener, root):
    listener.listen()
    cmd = [sys.executable, "-B", "-m", "uvicorn", "seller_plugin.asgi:application",
           "--fd", str(listener.fileno()), "--ssl-keyfile", str(root/"key.pem"),
           "--ssl-certfile", str(root/"cert.pem"), "--no-access-log", "--no-proxy-headers",
           "--log-level", "info", "--timeout-graceful-shutdown", "8"]
    proc = subprocess.Popen(cmd, pass_fds=(listener.fileno(),), cwd=ROOT, stdout=sys.stderr)
    origin = "https://127.0.0.1:" + str(listener.getsockname()[1])
    try:
        until = time.monotonic() + 22
        with session(root/"cert.pem") as check:
            while time.monotonic() < until and proc.poll() is None:
                try:
                    if check.get(origin + "/login/", timeout=1).status_code == 200:
                        break
                except requests.RequestException:
                    time.sleep(.1)
            else:
                raise RuntimeError("HTTPS worker failed to start")
        event("worker", pid=proc.pid, port=listener.getsockname()[1])
        yield origin
    finally:
        if proc.poll() is None:
            proc.terminate()
            event("shutdown", pid=proc.pid, code=proc.wait(timeout=18))


def delete_cycle(client, data, db, owner):
    name = "Sellrum-Disk.md"
    updated = data + "Проверено в новом чате\n".encode()
    assert len(data) == 478 and len(updated) == 520
    fid = client.call("create_workspace_file", name=name, content=data.decode())["file"]["id"]
    client.call("update_workspace_file", file_id=fid, revision=1, content=updated.decode())
    renamed = client.call("rename_workspace_file", file_id=fid, revision=2, name="Sellrum-Disk-checked.md")
    assert renamed["file"]["revision"] == 3 and renamed["file"]["previous_size"] == 478
    client.usage(998)
    assert ledger(db, owner) == [(updated, data, 3)]
    schema = next(t for t in client.rpc("tools/list", {})["tools"] if t["name"] == "delete_workspace_file")
    keys = sorted(schema["inputSchema"]["properties"])
    event("delete_schema", fields=keys, destructive=schema["annotations"]["destructiveHint"])
    reply = client.rpc("tools/call", {"name": "delete_workspace_file",
                                     "arguments": {"file_id": fid, "revision": 3}})
    if reply.get("isError"):
        detail = reply["content"][0]["text"]
        event("delete_without_code", status="FAIL", reason=detail[:350])
        assert ledger(db, owner) == [(updated, data, 3)]
        raise AssertionError("Deletion by ID and revision failed")
    result = reply["structuredContent"]
    assert keys == ["file_id", "revision"] and schema["annotations"]["destructiveHint"]
    assert result["deleted"] == fid and result["quota"]["used_bytes"] == 0
    event("delete_workspace_file", status="ok", receipt=result["request_id"], deleted=fid)
    assert not client.call("search_workspace_files", query="Sellrum-Disk-checked.md")["files"]
    client.usage(0)
    assert ledger(db, owner) == []
    client.call("delete_workspace_file", file_id=fid, revision=3, error="file_missing")
    client.usage(0)
    event("delete_without_code", status="PASS", released=998)


def cabinet_cycle(client, user, origin, source, db, owner):
    # Preserve a second, unrelated file with the same byte count as the original QA remainder.
    excerpt = source[:313]
    assert len(excerpt) == 313
    home = origin + "/workspace/"
    form = user.get(home, timeout=8)
    upload = user.post(home, headers={"Origin": origin}, data={
        "csrfmiddlewaretoken": HiddenFields(form.text).fields["csrfmiddlewaretoken"]},
        files={"file": ("keep.bin", excerpt)}, timeout=8)
    assert upload.status_code == 200 and "keep.bin" in upload.text
    assert "delete_code" not in upload.text and "Выдать код" not in upload.text
    keep, = client.call("list_workspace_files")["files"]
    client.download(keep["id"], excerpt)
    content = source + "Проверено в новом чате\n".encode()
    created = client.call("create_workspace_file", name="Sellrum-Disk.md", content=source.decode())
    key = created["file"]["id"]
    client.call("update_workspace_file", file_id=key, revision=1, content=content.decode())
    client.call("rename_workspace_file", file_id=key, revision=2, name="Sellrum-Disk-checked.md")
    client.usage(1311)
    client.call("delete_workspace_file", file_id=key, revision=2, error="changed_file")
    client.download(key, source, "previous")
    client.download(key, content)
    result = client.call("delete_workspace_file", file_id=key, revision=3)
    assert result["deleted"] == key and result["quota"]["used_bytes"] == 313
    assert not client.call("search_workspace_files", query="Sellrum-Disk-checked.md")["files"]
    client.usage(313)
    assert ledger(db, owner) == [(excerpt, b"", 1)]
    client.download(keep["id"], excerpt)
    event("retained_file", status="PASS", before=1311, released=998, after=313, free=199999687,
          sha256=sha256(excerpt).hexdigest())
    changed = client.call("rename_workspace_file", file_id=keep["id"], revision=1, name="retained.bin")
    page = user.get(upload.url, timeout=8)
    assert changed["file"]["revision"] == 2 and "retained.bin" in page.text
    assert user.get(upload.url + "download/", timeout=8).content == excerpt
    fields = dict(action="delete", revision=2, approve="yes",
                  csrfmiddlewaretoken=HiddenFields(page.text).fields["csrfmiddlewaretoken"])
    removed = user.post(upload.url, data=fields, headers={"Origin": origin}, timeout=8, allow_redirects=False)
    assert removed.status_code == 302 and removed.headers["Location"] == "/workspace/"
    client.call("read_workspace_file", file_id=keep["id"], error="file_missing")
    client.usage(0)
    event("cabinet_roundtrip", status="PASS")


def admin_page(browser, origin, password, email):
    context = browser.new_context(ignore_https_errors=True, locale="ru-RU", viewport={"width": 980, "height": 780})
    page = context.new_page()
    page.set_default_timeout(7000)
    page.goto(origin + "/login/")
    page.fill('[name="username"]', "disk-admin")
    page.fill('[name="password"]', password)
    page.click('button[type="submit"]')
    page.click('a[href="/admin/workspace/"]')
    assert page.locator("ul.accounts li").count() == 2
    page.fill("#email", email)
    page.click("form button")
    assert page.locator("#limit").input_value() == str(DEFAULT)
    page.click('a[lang="kk"]')
    assert "Бос орын" in page.inner_text("body")
    page.click('a[lang="ru"]')
    assert email in page.inner_text("body")
    event("admin", browser=browser.version, languages=["ru", "kk"], customers=2)
    return page


def change(page, amount, used, reset=False):
    if not reset:
        page.fill("#limit", str(amount))
    page.click('button[value="reset"]' if reset else 'button[value="save"]')
    receipt = page.locator('[role="status"] code').inner_text()
    assert re.fullmatch("[0-9a-f]{32}", receipt)
    page.reload()
    assert page.locator("#limit").input_value() == str(amount)
    assert page.locator("#used").inner_text() == f"{used} байт"
    assert page.locator("#free").inner_text() == f"{max(0, amount-used)} байт"
    event("admin_reread", limit=amount, used=used, reset=reset, receipt=receipt)


def ledger(db, owner_id):
    with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as dbconn:
        def copy(key, digest):
            if not digest:
                return b""
            result = bytearray()
            for offset, chunk in dbconn.execute(
                "SELECT offset, data FROM seller_plugin_workspaceblock "
                "WHERE file_id=? AND digest=? ORDER BY offset", (key, digest)
            ):
                assert offset == len(result)
                result.extend(chunk)
            assert sha256(result).hexdigest() == digest
            return bytes(result)

        rows = dbconn.execute("SELECT id, digest, previous_digest, revision FROM seller_plugin_workspacefile "
                              "WHERE owner_id=? ORDER BY name", (owner_id,)).fetchall()
        assert not dbconn.execute("SELECT count(*) FROM seller_plugin_storekey").fetchone()[0]
        return [(copy(key, a), copy(key, b), rev) for key, a, b, rev in rows]


def exercise(root, sock, origin, admin, accounts, credentials, pw):
    cert = root/"cert.pem"
    db = root/"disk.sqlite3"
    user, other = accounts
    data = (ROOT/"docs/WORKSPACE-CONTRACT.md").read_bytes()
    updated = (ROOT/"docs/TZ-PLUGIN-MVP-001.md").read_bytes()
    extra = subprocess.check_output(
        ["git", "show", "8355e41978c957bcf816587a12b9fa7098b0ddb7:docs/ROADMAP.md"], cwd=ROOT,
    )
    n, m = len(data), len(updated)
    byte = data[-1:]
    assert byte == b"\n"
    event("sources", documents=[{"size": len(raw), "sha256": sha256(raw).hexdigest()}
                                for raw in (data, updated, extra, byte)])
    name = "Требования Sellrum.md"
    with ExitStack() as stack:
        first = stack.enter_context(worker(sock, root))
        assert first == origin
        a, b = [session(cert) for _ in accounts]
        for s, account, pwd in zip((a, b), accounts, credentials, strict=True):
            login(s, origin, account.username, pwd)
        tokens = [grant(s, origin) for s in (a, b)]
        client = Client(origin, cert, tokens[0], "A-1")
        client.usage(0)
        delete_cycle(client, data, db, user.pk)
        cabinet_cycle(client, a, origin, data, db, user.pk)
        created = client.call("create_workspace_file", name=name, content=data.decode())
        fid = created["file"]["id"]
        assert created["created"] and created["file"]["sha256"] == sha256(data).hexdigest()
        assert ledger(db, user.pk) == [(data, b"", 1)]
        duplicate = client.call("create_workspace_file", name=name, content=data.decode())
        assert not duplicate["created"] and duplicate["file"]["id"] == fid
        client.call("create_workspace_file", name=name, content=updated.decode(), error="name_taken")
        client.session.close()
        for client_session in (a, b):
            client_session.adapters["https://"].close()
    with ExitStack() as stack:
        stack.enter_context(worker(sock, root))
        stack.enter_context(worker(sock, root))
        stack.callback(a.close)
        stack.callback(b.close)
        x = Client(origin, cert, tokens[0], "A-2")
        y = Client(origin, cert, tokens[1], "B")
        z = Client(origin, cert, tokens[0], "A-3")
        for client in (x, y, z):
            stack.callback(client.session.close)
        assert [f["id"] for f in x.call("list_workspace_files")["files"]] == [fid]
        for query in ("Sellrum.md", "песочнице", "требования sellrum.md", "ПЕСОЧНИЦЕ"):
            assert [f["id"] for f in x.call("search_workspace_files", query=query)["files"]] == [fid]
            event("literal_search", query=query, hits=1)
        for literal in (".*", "^.*$"):
            expected = [fid] if literal in data.decode() or literal in name else []
            assert [f["id"] for f in x.call("search_workspace_files", query=literal)["files"]] == expected
            event("literal_search", query=literal, hits=len(expected))
        assert not y.call("search_workspace_files", query="ПЕСОЧНИЦЕ")["files"]
        read = x.call("read_workspace_file", file_id=fid)
        assert read["content"].encode() == data and read["next_offset"] is None
        x.download(fid, data)
        event("DATA-01.restart", status="PASS")
        assert not y.call("list_workspace_files")["files"]
        assert not y.call("search_workspace_files", query=name)["files"]
        y.usage(0)
        for action, args in (
            ("read_workspace_file", {}), ("download_workspace_file", {}),
            ("update_workspace_file", dict(revision=1, content=updated.decode())),
            ("rename_workspace_file", dict(revision=1, name="ТЗ.md")),
            ("restore_workspace_file", dict(revision=1)),
            ("delete_workspace_file", dict(revision=1)),
        ):
            y.call(action, file_id=fid, **args, error="file_missing")
        y.call("export_workspace_data", file_ids=[fid], error="file_missing")
        x.call("create_workspace_file", name="docs/WORKSPACE-CONTRACT.md", content=data.decode(), error="bad_name")
        assert b.get(f"{origin}/workspace/{fid}/", timeout=8).status_code == 404
        assert ledger(db, other.pk) == [] and ledger(db, user.pk) == [(data, b"", 1)]
        x.download(fid, data)
        event("DATA-01.ownership", status="PASS")
        browser = pw.chromium.launch(headless=True, executable_path=os.getenv("CHROMIUM_PATH"))
        stack.callback(browser.close)
        page = admin_page(browser, origin, admin, user.customer_account.email)
        stack.callback(page.context.close)
        assert b.get(page.url, timeout=8).status_code == 403
        assert a.get(origin + "/admin/workspace/", timeout=8).status_code == 403
        stale = page.context.new_page()
        stale.goto(page.url)
        change(page, n+1, n)
        if os.environ.get("SELLRUM_DISK_SCREENSHOT"):
            page.screenshot(path=os.environ["SELLRUM_DISK_SCREENSHOT"], full_page=True)
        x.usage(n, n+1)
        y.usage(0)
        with stale.expect_response(lambda response: response.request.method == "POST") as response:
            stale.click('button[value="save"]')
        assert response.value.status == 409
        assert "Лимит уже изменён" in stale.locator('[role="alert"]').inner_text()
        stale.close()
        page.fill("#limit", str(2**63))
        with page.expect_response(lambda response: response.request.method == "POST") as response:
            page.click('button[value="save"]')
        assert response.value.status == 422
        assert "Введите целое число" in page.locator('[role="alert"]').inner_text()
        assert page.goto(page.url).status == 200
        assert page.locator("#limit").input_value() == str(n+1)
        z.usage(n, n+1)
        event("DATA-02.admin", status="PASS", stale=409, invalid=422, non_admin=403)
        newline = x.call("create_workspace_file", name="line-ending.txt", content=byte.decode())
        assert newline["created"], "exact boundary must fit"
        x.usage(n+1, n+1)
        z.call("create_workspace_file", name="line-ending-copy.txt", content=byte.decode(), error="quota_exceeded")
        x.download(fid, data)
        assert sum(len(c)+len(p) for c, p, _ in ledger(db, user.pk)) == n+1
        z.call("update_workspace_file", file_id=fid, revision=1, content=updated.decode(), error="quota_exceeded")
        x.download(fid, data)
        both = n+m+1
        change(page, both, n+1)
        saved = z.call("update_workspace_file", file_id=fid, revision=1, content=updated.decode())
        assert saved["file"]["revision"] == 2
        x.usage(both, both)
        x.download(fid, updated)
        x.download(fid, data, "previous")
        z.call("update_workspace_file", file_id=fid, revision=2, content=(data+byte).decode(),
               error="quota_exceeded")
        assert (updated, data, 2) in ledger(db, user.pk)
        z.download(fid, updated)
        z.download(fid, data, "previous")
        change(page, 0, both)
        z.usage(both, 0)
        z.call("create_workspace_file", name="line-ending-copy.txt", content=byte.decode(), error="quota_exceeded")
        x.download(fid, updated)
        y.usage(0)
        change(page, both+1, both)
        retry = z.call("update_workspace_file", file_id=fid, revision=2, content=(data+byte).decode())
        assert retry["file"]["revision"] == 3
        z.download(fid, data+byte)
        z.download(fid, updated, "previous")
        event("DATA-02.limit", status="PASS", boundary=n+1, after_retry=both+1)
        x.call("rename_workspace_file", file_id=fid, revision=2, name="ТЗ.md", error="changed_file")
        renamed = x.call("rename_workspace_file", file_id=fid, revision=3, name="ТЗ.md")["file"]
        assert renamed["name"] == "ТЗ.md" and renamed["revision"] == 4
        assert not z.call("search_workspace_files", query=name)["files"]
        assert z.call("search_workspace_files", query="ТЗ.md")["files"][0]["id"] == fid
        restored = z.call("restore_workspace_file", file_id=fid, revision=4)
        assert restored["file"]["revision"] == 5
        x.download(fid, updated)
        x.download(fid, data+byte, "previous")
        link = x.call("export_workspace_data", file_ids=[fid])["download_url"]
        assert link.startswith(origin + "/workspace/export/")
        assert b.get(link, timeout=8).status_code == 404
        archive = a.get(link, timeout=8)
        assert archive.status_code == 200 and archive.headers["X-Plugin-Export-ID"]
        with ZipFile(BytesIO(archive.content)) as bundle:
            assert bundle.namelist() == ["ТЗ.md"] and bundle.read("ТЗ.md") == updated
        event("zip", receipt=archive.headers["X-Plugin-Export-ID"], verified=True)
        budget = both+1+len(extra)
        change(page, budget, both+1)
        barrier = Barrier(2, timeout=10)

        def create(client, number):
            barrier.wait()
            start = time.monotonic_ns()
            reply = client.call("create_workspace_file", name=f"План-{number}.md",
                                content=extra.decode(), error="race")
            return start, time.monotonic_ns(), reply

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(create, client, i) for i, client in enumerate((x, z))]
            race = [f.result() for f in futures]
        overlap_ns = min(v[1] for v in race) - max(v[0] for v in race)
        assert overlap_ns > 0
        assert sum(v[2] == "quota_exceeded" for v in race) == 1
        winner, = [v[2] for v in race if isinstance(v[2], dict) and v[2]["created"]]
        z.download(winner["file"]["id"], extra)
        assert sum(len(c)+len(p) for c, p, _ in ledger(db, user.pk)) == budget
        x.usage(budget, budget)
        y.usage(0)
        event("DATA-02.parallel", status="PASS", overlap_ns=overlap_ns, used=budget)
        change(page, DEFAULT, budget, reset=True)
        x.usage(budget)
        x.call("delete_workspace_file", file_id=fid, revision=4, error="changed_file")
        z.download(fid, updated)
        x.usage(budget)
        for row in x.call("list_workspace_files")["files"]:
            pk, rev = row["id"], row["revision"]
            assert x.call("delete_workspace_file", file_id=pk, revision=rev)["deleted"] == pk
            z.call("read_workspace_file", file_id=pk, error="file_missing")
        assert not x.call("list_workspace_files")["files"]
        assert ledger(db, user.pk) == [] and ledger(db, other.pk) == []
        x.usage(0)
        y.usage(0)
        output = subprocess.check_output(
            [sys.executable, "-B", "-m", "django", "set_workspace_quota", str(user.pk), str(n)],
            cwd=ROOT, text=True, timeout=15,
        )
        assert f"limit={n} used=0 remaining={n}" in output
        event("quota_cli", output=output.strip())
        z.usage(0, n)
        y.usage(0)
        page.reload()
        change(page, DEFAULT, 0, reset=True)
        x.usage(0)
        event("DATA-01.files", status="PASS", stores=0, final_bytes=0)


def main(root, sock):
    from django.core.management import call_command
    origin = f"https://127.0.0.1:{sock.getsockname()[1]}"
    os.environ.update({
        "DJANGO_SETTINGS_MODULE": "seller_plugin.settings", "PLUGIN_DJANGO_SECRET": secrets.token_urlsafe(48),
        "PLUGIN_DB_PATH": str(root/"disk.sqlite3"), "PLUGIN_ALLOWED_HOSTS": "127.0.0.1",
        "PLUGIN_PUBLIC_ORIGIN": origin, "PLUGIN_LOOPBACK_STAGE": "0", "PLUGIN_CUSTOMER_SIGNUP_ENABLED": "0",
        "PLUGIN_CHATGPT_LINK_ENABLED": "1", "PLUGIN_CHATGPT_OAUTH_ENABLED": "1",
        "PLUGIN_CHATGPT_MCP_URL": origin + "/mcp",
    })
    import django
    django.setup()
    from django.contrib.auth import get_user_model
    from seller_plugin.models import CustomerAccount
    from playwright.sync_api import sync_playwright
    event("start", candidate=subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
          django=django.get_version(), python=sys.version.split()[0])
    # Rebuild the public schema in a new empty database, using only the installed
    # migrations. Never open the public database or import its old handlers.
    installed = os.environ.get("SELLRUM_SCHEMA_SOURCE")
    if installed:
        previous = Path(installed) / "seller_plugin" / "migrations"
        current = ROOT / "seller_plugin" / "migrations"
        names = {path.name for path in previous.glob("[0-9]*.py")}
        assert names == {path.name for path in current.glob("[0-9]*.py")}
        for name in sorted(names):
            assert (previous/name).read_bytes() == (current/name).read_bytes(), name
        event("schema", migrations=len(names), last=sorted(names)[-1],
              sha256=sha256((previous/sorted(names)[-1]).read_bytes()).hexdigest())
    call_command("migrate", verbosity=0)
    call_command("makemigrations", check=True, dry_run=True, verbosity=0)
    credentials = [secrets.token_urlsafe(32) for i in range(2)]
    admin = secrets.token_urlsafe(32)
    accounts = []
    for i, pwd in enumerate(credentials):
        email = f"disk-{i}@example.test"
        account = get_user_model().objects.create_user(email, password=pwd)
        CustomerAccount.objects.create(owner=account, email=email)
        accounts.append(account)
    get_user_model().objects.create_superuser("disk-admin", password=admin)
    with sync_playwright() as pw:
        exercise(root, sock, origin, admin, accounts, credentials, pw)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="disk-qa-") as directory, socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        root = Path(directory)
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                        "-out", str(root/"cert.pem"), "-keyout", str(root/"key.pem")],
                       check=True, capture_output=True)
        main(root, sock)
