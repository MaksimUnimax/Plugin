"""Private, revision-bound binary transfers for the Sellrum file picker.

Only the widget receives a short-lived proof. The public RPC result and the URL
never carry it. A PUT can only create the exact file selected by the user.
"""

import logging
from asyncio import to_thread
from hashlib import sha256
from tempfile import TemporaryFile
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

from asgiref.sync import sync_to_async
from django.conf import settings
from django.core import signing
from django.db import connections
from django.urls import reverse
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response

from .. import native_attachment
from ..workspace_contract import EXPORT_LINK_SECONDS
from . import blocks
from .files import Disk, describe, filename
from .ledger import DiskError, locked, quota

LOG = logging.getLogger("seller_plugin.direct_mcp")
SALT = "sellrum.file-transfer.v1"
SCHEME = "Sellrum-Transfer "
PRIVATE = {
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Vary": "Origin, Authorization",
}


def widget_origin():
    # OpenAI hashes the exact registered URL, including its path and trailing slash.
    tag = sha256(settings.CHATGPT_MCP_URL.encode()).hexdigest()[:32]
    return f"https://mcp-endpoint-{tag}.web-sandbox.oaiusercontent.com"


def _active(owner, identity):
    from ..direct_oauth import workspace_link_active

    if not workspace_link_active(owner, identity):
        raise DiskError("transfer_unavailable", 403)


def _signed(owner, identity, method, **fields):
    return signing.dumps(
        dict(
            owner=owner,
            identity=identity,
            method=method,
            audience=settings.CHATGPT_MCP_URL,
            **fields,
        ),
        salt=SALT,
    )


def _claims(token, method):
    try:
        data = signing.loads(token, salt=SALT, max_age=EXPORT_LINK_SECONDS)
    except (signing.BadSignature, ValueError, TypeError):
        raise DiskError("transfer_unavailable", 403) from None
    if data["method"] != method or data["audience"] != settings.CHATGPT_MCP_URL:
        raise DiskError("transfer_unavailable", 403)
    _active(data["owner"], data["identity"])
    return data


def present(disk, identity, key, copy):
    _active(disk.owner, identity)
    if copy not in ("previous", "current"):
        raise DiskError("invalid_request")
    if key is None:
        if copy != "current":
            raise DiskError("invalid_request")
        return {"mode": "upload", "_proof": _signed(disk.owner, identity, "select")}
    row = disk.get(key)
    old = copy == "previous"
    size, digest = (
        (row.previous_size, row.previous_digest) if old else (row.size, row.digest)
    )
    if not digest:
        raise DiskError("no_previous", 409)
    params = {"copy": copy, "revision": row.revision}
    target = reverse("workspace_download", kwargs={"file_id": key})
    return dict(
        mode="download",
        id=str(key),
        name=row.name,
        size=size,
        sha256=digest,
        **params,
        device_url=settings.PUBLIC_ORIGIN + target + "?" + urlencode(params),
        _proof=_signed(
            disk.owner, identity, "GET", id=str(key), digest=digest, **params
        ),
    )


def authorize_upload(disk, identity, args):
    card = _claims(args["card"], "select")
    if (card["owner"], card["identity"]) != (disk.owner, identity):
        raise DiskError("transfer_unavailable", 403)
    name = filename(args["name"])
    size, digest = args["size"], args["sha256"]
    if (
        type(size) is not int
        or size < 0
        or len(digest) != 64
        or any(c not in "0123456789abcdef" for c in digest)
    ):
        raise DiskError("invalid_request")
    existing = disk.rows.filter(name=name).first()
    if existing is not None:
        if existing.digest != digest or existing.size != size:
            raise DiskError("name_taken", 409)
    elif size > quota(disk.owner)["remaining_bytes"]:
        raise DiskError("quota_exceeded", 413)
    return {
        "mode": "upload",
        "name": name,
        "size": size,
        "sha256": digest,
        "_proof": _signed(
            disk.owner, identity, "PUT", name=name, size=size, digest=digest
        ),
    }


def _open(token):
    c = _claims(token, "GET")
    row = Disk(c["owner"]).get(c["id"], revision=c["revision"])
    old = c["copy"] == "previous"
    if (row.previous_digest if old else row.digest) != c["digest"]:
        raise DiskError("changed_file", 409)
    file = blocks.snapshot(row, old)
    try:
        mime = native_attachment.detect_type(row.name, file)
        file.seek(0)
        _claims(token, "GET")
        return file, row.previous_size if old else row.size, mime
    except BaseException:
        file.close()
        raise


def _commit(token, file):
    c = _claims(token, "PUT")
    with locked(c["owner"]):
        _claims(token, "PUT")
        row, created = Disk(c["owner"]).create(c["name"], file)
        if row.digest != c["digest"] or row.size != c["size"]:
            raise DiskError("transfer_mismatch", 422)
        _claims(token, "PUT")
        return {"file": describe(row), "created": created, "quota": quota(c["owner"])}


@sync_to_async(thread_sensitive=False)
def _db(fn, *args):
    try:
        return fn(*args)
    finally:
        connections.close_all()


async def _put(request, token):
    c = await _db(_claims, token, "PUT")
    declared = request.headers.get("content-length")
    if declared is not None and declared != str(c["size"]):
        raise DiskError("transfer_mismatch", 422)
    digest, count = sha256(), 0
    with TemporaryFile() as output:
        async for part in request.stream():
            count += len(part)
            if count > c["size"]:
                raise DiskError("transfer_mismatch", 422)
            digest.update(part)
            await to_thread(output.write, part)
        if count != c["size"] or digest.hexdigest() != c["digest"]:
            raise DiskError("transfer_mismatch", 422)
        return await _db(_commit, token, output)


async def _get(request, token, headers, send):
    stream, size, mime = await _db(_open, token)
    with stream:
        headers.update(
            {
                "Content-Length": str(size),
                "Content-Type": mime,
                "Content-Disposition": "attachment",
            }
        )
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": Response(headers=headers).raw_headers,
            }
        )
        while part := await to_thread(stream.read, blocks.BLOCK):
            await send({"type": "http.response.body", "body": part, "more_body": True})
        await send({"type": "http.response.body", "body": b""})


def wrap(application):
    """Use the existing unbounded /workspace/ ingress. Never accept a session cookie as proof."""
    path = reverse("workspace")
    origin = widget_origin()
    host = urlsplit(settings.PUBLIC_ORIGIN).netloc

    async def dispatch(scope, receive, send):
        if scope["type"] != "http" or scope["path"] != path:
            return await application(scope, receive, send)
        request = Request(scope, receive)
        auth = request.headers.get("authorization", "")
        if request.method not in ("OPTIONS", "PUT") and not auth.startswith(SCHEME):
            return await application(scope, receive, send)
        if (
            scope["scheme"] != "https"
            or request.headers.get("host") != host
            or request.headers.getlist("origin") != [origin]
        ):
            return await Response(status_code=403, headers=PRIVATE)(
                scope, receive, send
            )
        headers = {
            **PRIVATE,
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Expose-Headers": "X-Request-ID",
        }
        if request.method == "OPTIONS":
            headers.update(
                {
                    "Access-Control-Allow-Methods": "GET, PUT",
                    "Access-Control-Allow-Headers": "Authorization, Content-Type",
                }
            )
            return await Response(status_code=204, headers=headers)(
                scope, receive, send
            )
        receipt = uuid4().hex
        headers["X-Request-ID"] = receipt
        try:
            if (
                not auth.startswith(SCHEME)
                or len(request.headers.getlist("authorization")) != 1
                or "content-encoding" in request.headers
            ):
                raise DiskError("transfer_unavailable", 403)
            token = auth[len(SCHEME) :]
            if request.method == "GET":
                await _get(request, token, headers, send)
                LOG.info("request_id=%s action=transfer_get status=ok", receipt)
                return
            if (
                request.method != "PUT"
                or request.headers.get("content-type") != "application/octet-stream"
            ):
                raise DiskError("invalid_request", 400)
            result = await _put(request, token)
        except ClientDisconnect:
            LOG.info("request_id=%s action=transfer status=disconnected", receipt)
            return
        except DiskError as error:
            LOG.info("request_id=%s action=transfer status=%s", receipt, error.code)
            return await JSONResponse(
                {"error": error.code, "request_id": receipt},
                error.status,
                headers=headers,
            )(scope, receive, send)
        LOG.info("request_id=%s action=transfer_put status=ok", receipt)
        return await JSONResponse(dict(**result, request_id=receipt), headers=headers)(
            scope, receive, send
        )

    return dispatch


def install(server, send):
    """Only direct OAuth servers publish the app. No grant reaches model content."""
    from json import dumps
    from pathlib import Path
    from typing import Literal
    from uuid import UUID

    from mcp.types import CallToolResult, TextContent, ToolAnnotations

    uri = "ui://sellrum/original-v2.html"
    domain = settings.PUBLIC_ORIGIN
    csp = {"connectDomains": [domain], "resourceDomains": []}

    async def transfer_panel() -> str:
        """Choose a local original or retrieve the selected Sellrum revision."""
        html = Path(__file__).with_name("transfer.html").read_text(encoding="utf-8")
        return html.replace("__SELLRUM_ORIGIN__", dumps(domain).replace("<", r"\u003c"))

    # Older tool catalogs can still request v1. Both serve the same current UI.
    for address in (uri, "ui://sellrum/original-v1.html"):
        server.resource(
            address,
            mime_type="text/html;profile=mcp-app",
            meta={
                "ui": {"domain": domain, "csp": csp},
                "openai/widgetCSP": {
                    "connect_domains": [domain],
                    "resource_domains": [],
                    "redirect_domains": [domain],
                },
            },
        )(transfer_panel)

    def panel(data):
        proof = data.pop("_proof")
        text = (
            "Choose a file and confirm in the Sellrum card. No upload has been made."
            if data["mode"] == "upload"
            else "Use the Sellrum card to retrieve the selected revision. No bytes transferred yet."
        )
        return CallToolResult(
            content=[TextContent(type="text", text=text)],
            structuredContent=data,
            _meta={"sellrumProof": proof},
        )

    @server.tool(
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            openWorldHint=False,
            idempotentHint=True,
        ),
        structured_output=False,
        meta={
            "ui": {"resourceUri": uri},
            "openai/outputTemplate": uri,
            "openai/widgetAccessible": True,
        },
    )
    async def open_workspace_transfer(
        file_id: UUID | None = None, copy: Literal["current", "previous"] = "current"
    ) -> CallToolResult:
        """Open the original-file card. Omit file_id to choose a file directly on the device.
        With file_id, offer that copy for download or transfer to ChatGPT without inline binary data.
        The user must confirm in the card. Opening it does not save or download a file.
        """
        return panel(
            await send(
                "transfer_view", file_id=str(file_id) if file_id else None, copy=copy
            )
        )

    @server.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False,
            destructiveHint=False,
            openWorldHint=False,
            idempotentHint=True,
        ),
        structured_output=False,
        meta={
            "ui": {"visibility": ["app"]},
            "openai/visibility": "private",
            "openai/widgetAccessible": True,
        },
    )
    async def prepare_workspace_upload(
        card: str, name: str, size: int, sha256: str
    ) -> CallToolResult:
        """Authorize only the user-selected file for creation in the same Sellrum account."""
        return panel(
            await send(
                "transfer_upload", card=card, name=name, size=size, sha256=sha256
            )
        )
