"""Versioned file storage. A block is an I/O unit, never an upload limit."""
from codecs import getincrementaldecoder
from hashlib import sha256
from io import BytesIO
from tempfile import TemporaryFile
from unicodedata import normalize

from ..models import WorkspaceBlock
from .ledger import DiskError

BLOCK = 768 * 1024


def source(data):
    if isinstance(data, (bytes, bytearray, memoryview)):
        return BytesIO(data)
    data.seek(0)
    return data


def scan(stream, budget):
    """Fingerprint a seekable upload without accepting more than the net budget."""
    digest = sha256()
    decoder = getincrementaldecoder("utf-8")()
    size = 0
    while True:
        part = stream.read(min(BLOCK, budget - size + 1))
        if not part:
            break
        size += len(part)
        if size > budget:
            raise DiskError("quota_exceeded", 413)
        digest.update(part)
        if decoder is not None:
            try:
                if b"\0" in part:
                    decoder = None
                else:
                    decoder.decode(part)
            except UnicodeDecodeError:
                decoder = None
    stream.seek(0)
    return size, digest.hexdigest(), decoder is not None and not decoder.getstate()[0]


def save(row, stream):
    """Called under the owner write lock, with the final quota verified at commit."""
    check = sha256()
    offset = 0
    while data := stream.read(BLOCK):
        if offset + len(data) > row.size:
            raise DiskError("changed_file", 409)
        WorkspaceBlock.objects.create(file=row, digest=row.digest, offset=offset, data=data)
        check.update(data)
        offset += len(data)
    if offset != row.size or check.hexdigest() != row.digest:
        raise DiskError("changed_file", 409)


def parts(row, previous=False, start=0, count=None):
    """Read only overlapping blocks. Verify continuity and the hash on full reads."""
    digest = row.previous_digest if previous else row.digest
    size = row.previous_size if previous else row.size
    if not digest:
        raise DiskError("no_previous", 409)
    end = size if count is None else min(size, start + count)
    full = start == 0 and end == size
    check = sha256()
    offset = start
    blocks = WorkspaceBlock.objects.filter(
        file_id=row.pk, digest=digest, offset__gt=start - BLOCK, offset__lt=end,
    ).order_by("offset").values_list("offset", "data")
    for pos, raw in blocks.iterator(chunk_size=1):
        if pos > offset:
            raise DiskError("changed_file", 409)
        if pos + len(raw) <= start:
            continue
        data = bytes(raw)[offset - pos:end - pos]
        offset += len(data)
        if full:
            check.update(data)
        yield data
    if offset < end or (full and check.hexdigest() != digest):
        raise DiskError("changed_file", 409)


def snapshot(row, previous=False):
    """Detach a verified version from the database before serving a slow client."""
    output = TemporaryFile()
    try:
        for part in parts(row, previous):
            output.write(part)
        output.seek(0)
        return output
    except BaseException:
        output.close()
        raise


def contains(row, needle):
    if not row.text_indexed:
        return False
    decoder = getincrementaldecoder("utf-8")()
    tail = ""
    for data in parts(row):
        text = normalize("NFC", tail + decoder.decode(data))
        if needle in text.casefold():
            return True
        tail = text[-len(needle)-1:]
    return False
