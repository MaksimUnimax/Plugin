"""Protocol boundary for a single authenticated file operation."""
from base64 import b64decode, b64encode
from urllib.parse import urlencode
from uuid import UUID

from django.conf import settings
from django.core import signing
from django.urls import reverse

from .. import native_attachment
from ..workspace_contract import EXPORT_LINK_SECONDS, EXPORT_NAME, MAX_INLINE_DOWNLOAD_BYTES
from .files import Disk, MAX_FILE_BYTES, describe
from .ledger import DiskError, locked, quota

EXPORT_SALT = "plugin.workspace.export"
READ_BYTES = 16 << 10
WRITE_BYTES = 128 << 10
IMPORTS = {"import_png": "image/png", "import_pdf": "application/pdf", "import_attachment": None}


def _integer(value, low=1, high=2**31 - 1):
    if type(value) is not int or not low <= value <= high:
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


def _bytes(args):
    text = _string(args.get("content"), 4 * ((WRITE_BYTES + 2) // 3), 0)
    try:
        match args.get("encoding", "utf8"):
            case "base64":
                blob = b64decode(text, validate=True)
            case "utf8":
                blob = text.encode()
            case _:
                raise DiskError("invalid_request")
    except ValueError:
        raise DiskError("invalid_request") from None
    if len(blob) > WRITE_BYTES:
        raise DiskError("file_too_large", 413)
    return blob


def _part(disk, key, args):
    start = _integer(args.get("offset", 0), 0, MAX_FILE_BYTES)
    count = _integer(args.get("size", READ_BYTES), 1, READ_BYTES)
    row = disk.get(key, current=True)
    data = bytes(row.content[start:start + count])
    stop = start + len(data)
    try:
        payload = dict(content=data.decode(), encoding="utf8")
    except UnicodeDecodeError:
        payload = dict(content=b64encode(data).decode(), encoding="base64")
    return dict(**payload, file=describe(row), offset=start, next_offset=stop if stop < row.size else None)


def _download(disk, key, version):
    if version not in ("previous", "current"):
        raise DiskError("invalid_request")
    row = disk.get(key)
    old = version == "previous"
    size, digest = (row.previous_size, row.previous_digest) if old else (row.size, row.digest)
    if not digest:
        raise DiskError("no_previous", 409)
    if size > MAX_INLINE_DOWNLOAD_BYTES:
        raise DiskError("file_too_large", 413)
    data = bytes(row.previous_content if old else row.content)
    return dict(id=str(key), name=row.name, copy=version, revision=row.revision, size=size,
                sha256=digest, data=b64encode(data).decode(),
                mime_type=native_attachment.detect_type(row.name, data))


def _zip(disk, identity, selection):
    items = disk.selection(selection)
    revisions = {str(f.pk): f.revision for f in items}
    ticket = signing.dumps(dict(owner=disk.owner, revisions=revisions, identity=identity),
                           salt=EXPORT_SALT, compress=True)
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
        return _zip(disk, identity, args.get("file_ids"))
    if action == "create":
        item, fresh = disk.create(_string(args.get("name"), 255), _bytes(args))
        return dict(file=describe(item), created=fresh)
    key = _key(args.get("file_id"))
    if action == "read":
        return _part(disk, key, args)
    if action == "download":
        return _download(disk, key, args.get("copy", "current"))
    version = _integer(args.get("revision"))
    value = None
    if action == "rename":
        value = _string(args.get("name"), 255)
    if action == "update":
        value = _bytes(args)
    changed = disk.change(key, version, action, value)
    return dict(deleted=changed) if action == "delete" else dict(file=describe(changed))


def execute(owner, identity, action, args, receipt, authorize, record=None):
    """Fetch originals before locking. Revalidate the grant and commit the receipt with the data."""
    if not isinstance(action, str) or not isinstance(args, dict):
        raise DiskError("invalid_request")
    documents = None
    if action in IMPORTS:
        documents = [native_attachment.read_attachment(args.get("file"), IMPORTS[action], receipt)]
    elif action == "import_attachment_batch":
        documents = native_attachment.read_attachment_batch(args.get("files"), receipt)
    with locked(owner):
        authorize()
        if action == "quota":
            response = quota(owner)
        else:
            response = _apply(Disk(owner), identity, action, args, documents)
            if action not in ("download", "export", "read"):
                response["quota"] = quota(owner)
        if record:
            record()
        return response
