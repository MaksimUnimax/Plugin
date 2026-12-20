"""Verify ordinary ZIP attachments in place. Never extract or execute members."""
import stat
import struct
import zlib
from unicodedata import category, normalize
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile


def _safe_member(entry):
    name = entry.orig_filename
    if name != entry.filename or any(c in ":\\" or category(c) == "Cc" for c in name):
        return False
    parts = name.removesuffix("/").split("/")
    if any(part in ("", ".", "..") for part in parts):
        return False
    kind = stat.S_IFMT(entry.external_attr >> 16)
    if kind and kind != (stat.S_IFDIR if entry.is_dir() else stat.S_IFREG):
        return False
    if entry.flag_bits & (1 | 0x20 | 0x40) or entry.volume:
        return False  # encrypted, patched or multi-disk
    if entry.is_dir() and entry.file_size:
        return False
    if entry.compress_type == ZIP_STORED:
        return entry.file_size == entry.compress_size
    return entry.compress_type == ZIP_DEFLATED


def matches_zip(stream):
    """Keep the original ZIP as a single object, including ZIP64 exports."""
    stream.seek(0)
    signature = stream.read(4)
    if signature not in (b"PK\x03\x04", b"PK\x05\x06"):
        return False
    try:
        with ZipFile(stream) as archive:
            entries = archive.infolist()
            if not entries:
                return signature == b"PK\x05\x06" and archive.start_dir == 0
            if min(entry.header_offset for entry in entries) != 0:
                return False
            names = set()
            for entry in entries:
                if not _safe_member(entry):
                    return False
                key = normalize("NFC", entry.filename.removesuffix("/"))
                if key in names:
                    return False
                names.add(key)
            # Opening each member checks local headers and overlapping entries.
            # Streaming to EOF verifies CRC without retaining expanded contents.
            for entry in entries:
                with archive.open(entry) as part:
                    count = 0
                    while block := part.read(65536):
                        count += len(block)
                    if count != entry.file_size:
                        return False
            return True
    except (BadZipFile, EOFError, NotImplementedError, OSError, OverflowError,
            ValueError, struct.error, zlib.error):
        return False
