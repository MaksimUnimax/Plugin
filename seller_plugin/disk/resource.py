"""Authenticated HTTPS resources for the ordinary MCP download tool."""

from urllib.parse import urlsplit

from asgiref.sync import async_to_sync
from django.conf import settings
from django.core import signing
from django.http import HttpResponse
from django.urls import path, reverse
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
        try:
            version = _signer(owner, identity, key, revision, copy).unsign(
                proof, max_age=EXPORT_LINK_SECONDS
            )
        except signing.BadSignature:
            continue
        if version == "v1" and workspace_link_active(owner, identity):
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
        row = disk.get(key, revision=revision)
        stream = blocks.snapshot(row, copy == "previous")
        mime = native_attachment.detect_type(row.name, stream)
        stream.seek(0)
        # Revalidate after the potentially slow snapshot. Never serve a
        # replacement or a partial file from an interrupted read.
        disk.get(key, revision=revision)
        if not workspace_link_active(owner, identity):
            return HttpResponse(status=404)
        response = DiskResponse(
            stream, as_attachment=True, filename=row.name, content_type=mime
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
