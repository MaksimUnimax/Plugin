"""Resolve the same private original via HTTPS and MCP resources/read."""

from urllib.parse import urlsplit

from asgiref.sync import async_to_sync
from django.conf import settings
from django.core import signing
from django.http import HttpResponse
from django.urls import Resolver404, path, resolve, reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from .. import native_attachment
from ..direct_oauth import workspace_link_active
from ..models import StageIdentity
from ..workspace_contract import EXPORT_LINK_SECONDS
from . import blocks
from .files import Disk
from .ledger import DiskError


def _signer(owner, identity, key, revision, copy):
    # The reference authenticates the selection, never the reader. No OAuth
    # credentials, internal account numbers, names or file contents in URLs.
    return signing.TimestampSigner(
        salt=f"sellrum.original.v1/{owner}/{identity}/{key}/{revision}/{copy}"
    )


def original_url(row, identity, copy):
    if not settings.CHATGPT_OAUTH_ENABLED:
        raise DiskError("resource_unavailable", 404)
    if (
        urlsplit(settings.CHATGPT_MCP_URL).netloc
        != urlsplit(settings.PUBLIC_ORIGIN).netloc
    ):
        raise DiskError("resource_unavailable", 404)
    proof = _signer(row.owner_id, identity, row.pk, row.revision, copy).sign("v1")
    return settings.PUBLIC_ORIGIN + reverse(
        "mcp_original", args=[row.pk, row.revision, copy, proof]
    )


def _permitted(owner, identity, key, revision, copy, proof):
    if copy not in ("previous", "current"):
        return False
    try:
        version = _signer(owner, identity, key, revision, copy).unsign(
            proof, max_age=EXPORT_LINK_SECONDS
        )
    except signing.BadSignature:
        return False
    return version == "v1" and workspace_link_active(owner, identity)


def _open(disk, identity, key, revision, copy, proof):
    """Return a checked snapshot. Its recipient owns the stream."""
    row = disk.get(key, revision=revision)
    stream = blocks.snapshot(row, copy == "previous")
    try:
        mime = native_attachment.detect_type(row.name, stream)
        stream.seek(0)
        disk.get(key, revision=revision)
        if not _permitted(disk.owner, identity, key, revision, copy, proof):
            raise DiskError("resource_unavailable", 404)
        return row.name, mime, stream
    except BaseException:
        stream.close()
        raise


def read_original(disk, identity, uri):
    """A resource URI is a local selector, never a network destination."""
    if not settings.CHATGPT_OAUTH_ENABLED or not isinstance(uri, str):
        raise DiskError("resource_unavailable", 404)
    parts = urlsplit(uri)
    if parts.scheme != "https" or uri != settings.PUBLIC_ORIGIN + parts.path:
        raise DiskError("resource_unavailable", 404)
    try:
        match = resolve(parts.path)
    except (Resolver404, ValueError):
        raise DiskError("resource_unavailable", 404) from None
    if match.func is not original:
        raise DiskError("resource_unavailable", 404)
    fields = match.captured_kwargs
    if not _permitted(disk.owner, identity, **fields):
        raise DiskError("resource_unavailable", 404)
    _, mime, stream = _open(disk, identity, **fields)
    with stream:
        data = stream.read()
    if not _permitted(disk.owner, identity, **fields):
        raise DiskError("resource_unavailable", 404)
    return {"content": data, "mime_type": mime}


def _reader(request, verifier, key, revision, copy, proof):
    # A missing/invalid bearer must never downgrade to an ambient login.
    if "Authorization" in request.headers:
        scheme, _, secret = request.headers["Authorization"].partition(" ")
        if scheme.lower() != "bearer" or not secret:
            return None
        access = async_to_sync(verifier.verify_token)(secret)
        if not access or not access.subject:
            return None
        owner = int(access.subject)
        if request.user.is_authenticated and request.user.pk != owner:
            return None
        identities = [access.identity_id]
    elif request.user.is_authenticated:
        owner = request.user.pk
        identities = StageIdentity.objects.filter(
            owner_id=owner,
            issuer=settings.PUBLIC_ORIGIN,
            channel=StageIdentity.Channel.DIRECT,
            workspace_enabled=True,
        ).values_list("pk", flat=True)
    else:
        return None

    for identity in identities:
        if _permitted(owner, identity, key, revision, copy, proof):
            return owner, identity
    return None


@never_cache
@require_safe
def original(request, key, revision, copy, proof, verifier):
    from ..workspace_views import DiskResponse

    if (
        not request.is_secure()
        or request.GET
        or copy not in ("previous", "current")
        or request.get_host() != urlsplit(settings.PUBLIC_ORIGIN).netloc
    ):
        return HttpResponse(status=404)
    reader = _reader(request, verifier, key, revision, copy, proof)
    if reader is None:
        return HttpResponse(status=404)
    owner, identity = reader
    disk = Disk(owner)
    stream = None
    try:
        name, mime, stream = _open(disk, identity, key, revision, copy, proof)
        response = DiskResponse(
            stream, as_attachment=True, filename=name, content_type=mime
        )
        response["X-Content-Type-Options"] = "nosniff"
        response["Content-Security-Policy"] = "default-src 'none'; sandbox"
        response["Referrer-Policy"] = "no-referrer"
        stream = None  # FileResponse owns it until disconnect or completion.
        return response
    except DiskError:
        return HttpResponse(status=404)
    finally:
        if stream is not None:
            stream.close()


def original_route(verifier):
    prefix = urlsplit(settings.CHATGPT_MCP_URL).path.strip("/")
    return path(
        (prefix + "/" if prefix else "")
        + "files/<uuid:key>/<int:revision>/<str:copy>/<str:proof>",
        original,
        {"verifier": verifier},
        name="mcp_original",
    )
