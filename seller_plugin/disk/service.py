"""Protocol boundary for a single authenticated file operation."""
from base64 import b64decode, b64encode
from contextlib import contextmanager, nullcontext
from datetime import timedelta
from io import BytesIO
from tempfile import TemporaryFile
from urllib.parse import urlencode
from uuid import UUID

from django.conf import settings
from django.utils import timezone
from django.urls import reverse

from .. import native_attachment
from ..workspace_contract import EXPORT_LINK_SECONDS, EXPORT_NAME
from ..models import WorkspaceExport
from . import blocks
from .files import Disk, describe
from .ledger import DiskError, locked, quota

IMPORTS = {"import_png": "image/png", "import_pdf": "application/pdf", "import_attachment": None}


def _integer(value, low=1, high=None):
    if type(value) is not int or value < low or (high is not None and value > high):
        raise DiskError("invalid_request")
    return value


def _string(value, size, minimum=1):
    if not isinstance(value, str) or not minimum <= len(value) <= size:
        raise DiskError("invalid_request")
    return value


def _key(value):
    try:
        return UUID(_string(value, 36, 36))
    except ValueError:
        raise DiskError("invalid_request") from None


@contextmanager
def _inline(args):
    """Decode bounded slices of the SDK string without building a second full copy."""
    text = args.get("content")
    encoding = args.get("encoding", "utf8")
    if not isinstance(text, str) or encoding not in ("utf8", "base64"):
        raise DiskError("invalid_request")
    with TemporaryFile() as stream:
        try:
            # Base64 groups are four characters. Padding can only end the last group.
            width = 4 * (blocks.BLOCK // 3)
            for start in range(0, len(text), width):
                part = text[start:start + width]
                if encoding == "utf8":
                    stream.write(part.encode())
                else:
                    if start + width < len(text) and "=" in part:
                        raise DiskError("invalid_request")
                    stream.write(b64decode(part, validate=True))
        except ValueError:
            raise DiskError("invalid_request") from None
        stream.seek(0)
        yield stream


def _selection(disk, key, args):
    """Resolve the copy and the optional file revision under the same owner lock."""
    copy = args.get("copy", "current")
    if copy not in ("previous", "current"):
        raise DiskError("invalid_request")
    revision = args.get("revision")
    if revision is not None:
        revision = _integer(revision)
    row = disk.get(key, revision=revision)
    size, digest = (row.previous_size, row.previous_digest) if copy == "previous" else (row.size, row.digest)
    if not digest:
        raise DiskError("no_previous", 409)
    return row, {"copy": copy, "revision": row.revision, "size": size, "sha256": digest}


def _part(disk, key, args):
    start = _integer(args.get("offset", 0), 0)
    count = args.get("size")
    if count is not None:
        count = _integer(count)
    row, selection = _selection(disk, key, args)
    size = selection["size"]
    previous = selection["copy"] == "previous"
    data = b"" if start >= size else b"".join(blocks.parts(row, previous, start=start, count=count))
    stop = start + len(data)
    try:
        payload = dict(content=data.decode(), encoding="utf8")
    except UnicodeDecodeError:
        payload = dict(content=b64encode(data).decode(), encoding="base64")
    return dict(**payload, file=describe(row), selection=selection, offset=start,
                byte_count=len(data), next_offset=stop if stop < size else None)


def _download(disk, key, args, identity):
    delivery = args.get("delivery", "embedded")
    if delivery not in ("embedded", "resource_link"):
        raise DiskError("invalid_request")
    row, selection = _selection(disk, key, args)
    version = selection["copy"]
    with blocks.snapshot(row, version == "previous") as stream:
        mime = native_attachment.detect_type(row.name, stream)
        info = dict(id=str(key), name=row.name, **selection, mime_type=mime)
        if delivery == "resource_link":
            from .resource import original_url
            return dict(**info, uri=original_url(row, identity, version))
        stream.seek(0)
        # One MCP embedded resource. Only the transfer encoding belongs in JSON.
        encoded = BytesIO()
        while part := stream.read(blocks.BLOCK):
            encoded.write(b64encode(part))
        return dict(**info, data=encoded.getvalue().decode("ascii"))


def _zip(disk, identity, selection):
    items = disk.selection(selection)
    now = timezone.now()
    WorkspaceExport.objects.filter(expires__lte=now).delete()
    ticket = WorkspaceExport.objects.create(
        identity_id=identity, revisions={str(f.pk): f.revision for f in items},
        expires=now + timedelta(seconds=EXPORT_LINK_SECONDS),
    ).pk.hex
    target = settings.PUBLIC_ORIGIN + reverse("workspace_export")
    return dict(download_url=target + "?" + urlencode(dict(ticket=ticket)), filename=EXPORT_NAME,
                expires_in_seconds=EXPORT_LINK_SECONDS, mime_type="application/zip",
                files=[describe(item) for item in items])


def _apply(disk, identity, action, args, documents):
    if documents is not None:
        files = disk.attach(documents)
        return dict(files=files) if action == "import_attachment_batch" else files[0]
    if action == "list":
        page = _integer(args.get("page", 1), 1, 1_000_000)
        items, more = disk.listing(_string(args.get("query", ""), 120, 0), page)
        return dict(files=list(map(describe, items)), next_page=page + 1 if more else None)
    if action == "export":
        delivery = args.get("delivery", "link")
        start = _integer(args.get("offset", 0), 0)
        size = args.get("size")
        snapshot = args.get("snapshot")
        if delivery == "mcp":
            from .export import archive_range
            return archive_range(disk, identity, args.get("file_ids"), snapshot, start,
                                 blocks.BLOCK if size is None else _integer(size))
        if delivery != "link" or start or size is not None or snapshot is not None:
            raise DiskError("invalid_request")
        return _zip(disk, identity, args.get("file_ids"))
    if action == "read_resource":
        from .resource import read_original
        return read_original(disk, identity, args.get("uri"))
    if action == "create":
        with _inline(args) as stream:
            item, fresh = disk.create(_string(args.get("name"), 255), stream)
        return dict(file=describe(item), created=fresh)
    key = _key(args.get("file_id"))
    if action == "read":
        return _part(disk, key, args)
    if action == "download":
        return _download(disk, key, args, identity)
    version = _integer(args.get("revision"))
    value = None
    if action == "rename":
        value = _string(args.get("name"), 255)
    if action == "update":
        with _inline(args) as stream:
            return dict(file=describe(disk.change(key, version, action, stream)))
    changed = disk.change(key, version, action, value)
    return dict(deleted=changed) if action == "delete" else dict(file=describe(changed))


def execute(owner, identity, action, args, receipt, authorize, record=None):
    """Fetch originals before locking. Revalidate the grant and commit the receipt with the data."""
    if not isinstance(action, str) or not isinstance(args, dict):
        raise DiskError("invalid_request")
    disk = Disk(owner)
    pending = nullcontext(None)
    if action in IMPORTS or action == "import_attachment_batch":
        authorize()
        offered = args.get("files") if action == "import_attachment_batch" else [args.get("file")]
        pending = native_attachment.originals(disk, offered, receipt, IMPORTS.get(action))
    with pending as documents, locked(owner):
        authorize()
        if action == "quota":
            response = quota(owner)
        else:
            response = _apply(disk, identity, action, args, documents)
            if action not in ("download", "export", "read", "read_resource"):
                response["quota"] = quota(owner)
        if record:
            record()
        return response
