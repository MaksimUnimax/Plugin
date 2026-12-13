"""Operations shared by the client transports. No host paths in the protocol."""
import base64

from seller_plugin.workspace_contract import MAX_INLINE_DOWNLOAD_BYTES
from . import storage
from .context import Fault, uid


def field(values, key, kind, low, high):
    item = values.get(key)
    if type(item) is not kind or not low <= (item if kind is int else len(item)) <= high:
        raise Fault("invalid_request", 422)
    return item


def payload(params):
    raw = field(params, "content", str, 0, (storage.MCP_WRITE_BYTES+2)//3*4)
    form = params.get("encoding", "utf8")
    if form not in ("utf8","base64"):
        raise Fault("invalid_encoding", 422)
    try:
        blob = raw.encode() if form=="utf8" else base64.b64decode(raw, validate=True)
    except ValueError:
        raise Fault("invalid_encoding", 422) from None
    if len(blob)>storage.MCP_WRITE_BYTES:
        raise Fault("file_too_large", 413)
    return blob


def binary(owner, pk, copy):
    from seller_plugin.native_attachment import _ATTACHMENT_TYPES, _matches_format
    if copy not in ("current", "previous"):
        raise Fault("invalid_copy", 422)
    previous = copy=="previous"
    row = storage.get_file(owner, pk, content=not previous, previous=previous)
    raw = row.previous_content if previous else row.content
    if raw is None:
        raise Fault("no_previous")
    if len(raw)>MAX_INLINE_DOWNLOAD_BYTES:
        raise Fault("file_too_large", 413)
    raw = bytes(raw)
    mime = next((name for name, (suffix, _) in _ATTACHMENT_TYPES.items()
                 if row.name.lower().endswith(suffix) and _matches_format(raw, name)), "application/octet-stream")
    return dict(id=str(pk), name=row.name, copy=copy, revision=row.revision, size=len(raw),
                sha256=row.previous_digest if previous else row.digest, mime_type=mime,
                data=base64.b64encode(raw).decode())


def apply(owner, action, values):
    if action=="list":
        query = field(values, "query", str, 0, 120)
        page = field(values, "page", int, 1, 1000000)
        rows, more = storage.list_files(owner, query.strip(), page)
        return dict(files=list(map(storage.metadata, rows)), next_page=page+1 if more else None, quota=storage.quota(owner))
    if action=="create":
        row, created = storage.create_file(owner, field(values, "name", str, 1, 255), payload(values))
        return dict(file=storage.metadata(row), created=created, quota=storage.quota(owner))
    pk = uid(values.get("file_id"))
    if action=="download":
        return binary(owner, pk, values.get("copy", "current"))
    if action=="read":
        offset = field(values, "offset", int, 0, storage.MAX_FILE_BYTES)
        size = field(values, "size", int, 1, storage.MCP_READ_BYTES)
        row = storage.get_file(owner, pk, content=True)
        chunk = bytes(row.content[offset:offset+size])
        try:
            content, encoding = chunk.decode(), "utf8"
        except UnicodeDecodeError:
            content, encoding = base64.b64encode(chunk).decode(), "base64"
        end = offset+len(chunk)
        return dict(file=storage.metadata(row), content=content, encoding=encoding, offset=offset,
                    next_offset=end if end<row.size else None)
    revision = field(values, "revision", int, 1, 2147483647)
    if action=="delete":
        deletion = storage.delete_file(owner, pk, revision, field(values, "confirmation", str, 1, 512))
        return dict(**deletion, quota=storage.quota(owner))
    if action=="update":
        row = storage.update_file(owner, pk, revision, payload(values))
    elif action=="rename":
        row = storage.rename_file(owner, pk, revision, field(values,"name",str,1,255))
    elif action=="restore":
        row = storage.restore_file(owner, pk, revision)
    else:
        raise Fault("invalid_request",422)
    return dict(file=storage.metadata(row),quota=storage.quota(owner))
