"""Authenticated ranges of the same stored ZIP used by the owner download."""
from base64 import b64encode
from hashlib import file_digest, sha256
from json import dumps
from re import fullmatch

from django.core.cache.backends.locmem import LocMemCache

from ..workspace_contract import EXPORT_LINK_SECONDS, EXPORT_NAME
from . import blocks
from .files import describe
from .ledger import DiskError

# Cache only offsets, length and digest. No filenames, file bytes, URLs or grants.
# A different worker or a cache miss can reproduce the exact ZIP from the database.
_layouts = LocMemCache("sellrum-zip-layouts", {"TIMEOUT": EXPORT_LINK_SECONDS, "MAX_ENTRIES": 32})


def _snapshot(key, digest):
    return sha256((key + digest).encode("ascii")).hexdigest()


def _read(disk, items, key, start, count):
    # ZIP_STORED payloads are byte-identical to their source. A range inside one
    # member needs only the requested blocks, even when the file is very large.
    layout = _layouts.get(key)
    if layout is not None:
        length, digest, offsets = layout
        if start >= length:
            return length, digest, b""
        for row, base in zip(items, offsets, strict=True):
            if base <= start and start + count <= base + row.size:
                data = b"".join(blocks.parts(row, start=start - base, count=count))
                return length, digest, data

    # Use the actual ZIP writer for headers, member boundaries and the directory.
    offsets = []
    with disk.archive(items, payload_offsets=offsets) as stream:
        digest = file_digest(stream, "sha256").hexdigest()
        length = stream.seek(0, 2)
        stream.seek(min(start, length))
        data = stream.read(min(count, max(0, length - start)))
    _layouts.set(key, (length, digest, offsets))
    return length, digest, data


def archive_range(disk, identity, selection, snapshot, start, count):
    """Called under the owner lock after grant validation on every request."""
    if snapshot is None:
        if start:
            raise DiskError("invalid_request")
    elif not isinstance(snapshot, str) or not fullmatch(r"[a-f0-9]{64}", snapshot):
        raise DiskError("invalid_request")
    items = disk.selection(selection)
    # Bind revisions even if an intervening change restored identical bytes.
    manifest = [(str(r.pk), r.revision, r.name, r.size, r.digest) for r in items]
    key = sha256(dumps([disk.owner, str(identity), manifest], separators=(",", ":")).encode()).hexdigest()
    length, digest, data = _read(disk, items, key, start, count)
    current = _snapshot(key, digest)
    if snapshot is not None and snapshot != current:
        raise DiskError("changed_file", 409)
    stop = start + len(data)
    return dict(filename=EXPORT_NAME, mime_type="application/zip", snapshot=current,
                files=[describe(item) for item in items], size=length, sha256=digest,
                offset=start, byte_count=len(data), next_offset=stop if stop < length else None,
                encoding="base64", content=b64encode(data).decode("ascii"))
