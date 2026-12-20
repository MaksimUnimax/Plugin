"""Import original attachments through the authenticated ChatGPT file input."""

from codecs import BOM_UTF16_BE, BOM_UTF16_LE, BOM_UTF32_BE, BOM_UTF32_LE
from hashlib import sha256
from codecs import getincrementaldecoder
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from http.client import HTTPSConnection, HTTPException
from ipaddress import ip_address
import ijson
import logging
import re
import socket
from time import monotonic
from urllib.parse import parse_qs, urljoin, urlsplit
from zipfile import BadZipFile, ZipFile

from .disk.archive import matches_zip
from .disk.files import filename
from .disk.ledger import DiskError
from .disk.blocks import BLOCK

_PNG_START = b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR"
_PNG_END = b"\x00\x00\x00\x00IEND\xaeB\x60\x82"
_BINARY_MIME = "application/octet-stream"
_ZIP_MIME = "application/zip"
_ZIP_ALIASES = ("application/x-zip-compressed", "application/x-zip")
_XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
_WORKSPACE_OFFICE_PARTS = {
    _XLSX_MIME: "xl/workbook.xml",
    _DOCX_MIME: "word/document.xml",
    _PPTX_MIME: "ppt/presentation.xml",
}
_TEXT_INPUT_ALIASES = {
    "text/csv": ("text/plain", "application/csv", "application/vnd.ms-excel"),
    "text/tab-separated-values": ("text/plain", "text/tsv"),
    "application/json": ("text/plain", "text/json"),
    "text/plain": (),
    "text/markdown": ("text/plain", "text/x-markdown"),
}
_TEXT_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0e-\x1f\x7f-\x9f]")
_ATTACHMENT_TYPES = {
    _ZIP_MIME: ((".zip",), "attachment_not_zip"),
    "image/png": ((".png",), "attachment_not_png"),
    "image/jpeg": ((".jpg", ".jpeg"), "attachment_not_jpeg"),
    "image/webp": ((".webp",), "attachment_not_webp"),
    "application/pdf": ((".pdf",), "attachment_not_pdf"),
    _XLSX_MIME: ((".xlsx",), "attachment_not_xlsx"),
    _DOCX_MIME: ((".docx",), "attachment_not_docx"),
    _PPTX_MIME: ((".pptx",), "attachment_not_pptx"),
    "text/csv": ((".csv",), "attachment_not_text"),
    "text/tab-separated-values": ((".tsv",), "attachment_not_text"),
    "application/json": ((".json",), "attachment_not_json"),
    "text/plain": ((".txt",), "attachment_not_text"),
    "text/markdown": ((".md", ".markdown"), "attachment_not_text"),
}
_LOG = logging.getLogger(__name__)
_IDLE_SECONDS = 10
_OPENAI_BLOB_HOSTS = frozenset(
    f"oaisdmntpr{region}.blob.core.windows.net"
    for region in (
        "australiaeast", "centralus", "eastus", "eastus2", "japaneast",
        "koreacentral", "northcentralus", "northeurope", "southcentralus",
        "ukwest", "westus", "westus2", "westus3",
    )
)


class _AttachmentConnection(HTTPSConnection):
    """Keep TLS hostname verification while connecting to a checked IP."""

    def connect(self):
        addresses = socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)
        if not addresses or any(not ip_address(addr[0]).is_global for _, _, _, _, addr in addresses):
            raise DiskError("attachment_source_not_allowed", 422)
        deadline = monotonic() + self.timeout
        for family, kind, proto, _, address in addresses:
            timeout = deadline - monotonic()
            if timeout <= 0:
                break
            upstream = socket.socket(family, kind, proto)
            try:
                upstream.settimeout(timeout)
                upstream.connect(address)
                self.sock = self._context.wrap_socket(upstream, server_hostname=self.host)
            except OSError:
                upstream.close()
            else:
                return
        raise OSError("Could not connect to attachment service")


def _reject_source(receipt, hop, reason):
    _LOG.warning("request_id=%s attachment_hop=%d source_rejected=%s", receipt, hop, reason)
    raise DiskError("attachment_source_not_allowed", 422)


def _has_blob_read_signature(path, query):
    parts = path.split("/", 2)
    if len(parts) != 3 or not all(parts[1:]):
        return False
    try:
        fields = parse_qs(query, max_num_fields=64)
    except ValueError:
        return False
    return (
        fields.get("sp") == ["r"] and fields.get("sr") == ["b"]
        and len(fields.get("se", [])) == 1 and len(fields.get("sig", [])) == 1
    )


def _download_target(url, receipt, hop):
    if not isinstance(url, str) or not 1 <= len(url) <= 8192 or not url.isascii() or any(
        not char.isprintable() or char.isspace() for char in url
    ):
        _reject_source(receipt, hop, "url_syntax")
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        _reject_source(receipt, hop, "url_syntax")
    if (parsed.scheme != "https" or port not in (None, 443)
            or "@" in parsed.netloc or parsed.fragment or not host):
        _reject_source(receipt, hop, "url_authority")
    if host in _OPENAI_BLOB_HOSTS:
        if not _has_blob_read_signature(parsed.path, parsed.query):
            _reject_source(receipt, hop, "azure_blob_signature")
        origin = "openai_azure_blob"
    elif host.endswith(".oaiusercontent.com"):
        origin = "openai_file_cdn"
    elif host == "chatgpt.com" and parsed.path == "/backend-api/estuary/content":
        origin = "chatgpt_estuary"
    else:
        reason = "unlisted_azure_blob" if host.endswith(".blob.core.windows.net") else "unlisted_origin"
        _reject_source(receipt, hop, reason)
    path = parsed.path or "/"
    return host, path + ("?" + parsed.query if parsed.query else ""), origin


def _matches_webp(content, size):
    if len(content) < 20 or content[:4] != b"RIFF" or content[8:12] != b"WEBP":
        return False
    if int.from_bytes(content[4:8], "little") != size - 8:
        return False
    chunk = content[12:16]
    chunk_size = int.from_bytes(content[16:20], "little")
    chunk_end = 20 + chunk_size + (chunk_size % 2)
    if chunk_end > size:
        return False
    if chunk == b"VP8 ":
        return chunk_size >= 10 and content[23:26] == b"\x9d\x01\x2a"
    if chunk == b"VP8L":
        return chunk_size >= 5 and content[20] == 0x2F
    return chunk == b"VP8X" and chunk_size == 10 and size >= chunk_end + 8


def _matches_text(stream, mime_type):
    head = stream.read(4)
    stream.seek(0)
    encoding = "utf-8-sig"
    if head.startswith((BOM_UTF32_BE, BOM_UTF32_LE)):
        encoding = "utf-32"
    elif head.startswith((BOM_UTF16_BE, BOM_UTF16_LE)):
        encoding = "utf-16"
    decode = getincrementaldecoder(encoding)()
    try:
        while chunk := stream.read(BLOCK):
            if _TEXT_CONTROLS.search(decode.decode(chunk)):
                return False
        decode.decode(b"", final=True)
        if mime_type == "application/json":
            stream.seek(0)
            decoder = getincrementaldecoder(encoding)()
            with closing(ijson.basic_parse_coro(_discard_events())) as parser:
                while data := stream.read(BLOCK):
                    parser.send(decoder.decode(data).encode())
        return True
    except (ValueError, ijson.JSONError, OverflowError):
        return False


@ijson.coroutine
def _discard_events():
    while True:
        yield


def _matches_format(stream, mime_type):
    stream.seek(0)
    if mime_type == _ZIP_MIME:
        return matches_zip(stream)
    if mime_type in _TEXT_INPUT_ALIASES:
        return _matches_text(stream, mime_type)
    size = stream.seek(0, 2)
    stream.seek(0)
    head = stream.read(32)
    stream.seek(max(0, size - 16))
    tail = stream.read()
    office_part = _WORKSPACE_OFFICE_PARTS.get(mime_type)
    if office_part:
        if not head.startswith(b"PK\x03\x04"):
            return False
        try:
            with ZipFile(stream) as package:
                names = set(package.namelist())
        except (BadZipFile, ValueError, OSError):
            return False
        return (
            {"[Content_Types].xml", "_rels/.rels", office_part} <= names
            and not any(name.lower().endswith("/vbaproject.bin") for name in names)
        )
    if mime_type == "application/pdf":
        if not re.match(rb"%PDF-[12]\.[0-9](?:\r\n|[\r\n])", head):
            return False
        end = size
        while end:
            offset = max(0, end - BLOCK)
            stream.seek(offset)
            data = stream.read(end - offset).rstrip(b" \t\r\n\f")
            if data:
                last = offset + len(data)
                stream.seek(max(0, last - 5))
                return last >= 5 and stream.read(5) == b"%%EOF"
            end = offset
        return False
    if mime_type == "image/jpeg":
        return size >= 12 and head.startswith(b"\xff\xd8\xff") and tail.endswith(b"\xff\xd9")
    if mime_type == "image/webp":
        return _matches_webp(head, size)
    return mime_type == "image/png" and size >= 45 and head.startswith(_PNG_START) and tail.endswith(_PNG_END)


def _compatible_mime(offered_type, mime_type):
    if mime_type == _ZIP_MIME and offered_type in _ZIP_ALIASES:
        return True
    return offered_type in (mime_type, _BINARY_MIME) or (
        mime_type in _WORKSPACE_OFFICE_PARTS and offered_type == "application/zip"
    ) or offered_type in _TEXT_INPUT_ALIASES.get(mime_type, ())


def _read_original(response, stream, budget, mime_type, bad_format):
    offered_type = response.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
    if not _compatible_mime(offered_type, mime_type):
        raise DiskError(bad_format, 422)
    if response.getheader("Content-Encoding", "identity").lower() != "identity":
        raise DiskError("attachment_download_failed", 502)
    declared = response.getheader("Content-Length")
    if declared is not None and (not declared.isascii() or not declared.isdecimal()):
        raise DiskError("attachment_download_failed", 502)
    if declared is not None:
        declared = declared.lstrip("0") or "0"
        if len(declared) > len(str(budget)) or int(declared) > budget:
            raise DiskError("quota_exceeded", 413)
    while True:
        chunk = response.read1(min(BLOCK, budget - stream.tell() + 1))
        if not chunk:
            break
        if stream.tell() + len(chunk) > budget:
            raise DiskError("quota_exceeded", 413)
        stream.write(chunk)
    size = stream.tell()
    if declared is not None and size != int(declared):
        raise DiskError("attachment_download_failed", 502)
    if not _matches_format(stream, mime_type):
        raise DiskError(bad_format, 422)
    return size


def _download_attachment(url, receipt, mime_type, bad_format, stream, budget):
    for hop in range(2):
        host, path, origin = _download_target(url, receipt, hop)
        connection = _AttachmentConnection(host, timeout=_IDLE_SECONDS)
        try:
            connection.request("GET", path, headers={
                "Accept": f"{mime_type}, {_BINARY_MIME}", "Accept-Encoding": "identity",
            })
            with connection.getresponse() as response:
                if response.status == 200:
                    size = _read_original(response, stream, budget, mime_type, bad_format)
                    _LOG.info("request_id=%s attachment_hop=%d source=%s bytes=%d",
                              receipt, hop, origin, size)
                    return size
                location = response.getheader("Location")
                if hop == 0 and response.status in (301, 302, 303, 307, 308) and location:
                    url = urljoin(url, location)
                    continue
                if response.status in (401, 403, 404, 410):
                    raise DiskError("attachment_link_unavailable", 422)
                raise DiskError("attachment_download_failed", 502)
        except DiskError as error:
            if error.code == "attachment_source_not_allowed":
                _LOG.warning("request_id=%s attachment_hop=%d source_rejected=nonpublic_dns", receipt, hop)
            raise
        except (HTTPException, OSError):
            # The temporary signed URL and provider errors must not reach logs or callers.
            raise DiskError("attachment_download_failed", 502) from None
        finally:
            connection.close()


def _attachment_type(name, offered_type):
    if isinstance(name, str):
        for mime_type, (extensions, _) in _ATTACHMENT_TYPES.items():
            if name.lower().endswith(extensions):
                return mime_type
    if name is None and isinstance(offered_type, str):
        if offered_type.lower() in _ZIP_ALIASES:
            return _ZIP_MIME
        if offered_type.lower() in _ATTACHMENT_TYPES:
            return offered_type.lower()
    raise DiskError("attachment_type_unsupported", 422)


def _metadata(attachment, mime_type, receipt):
    if not re.fullmatch(r"[0-9a-f]{32}", receipt):
        receipt = "-"
    if not isinstance(attachment, dict) or not {"download_url", "file_id"} <= attachment.keys():
        raise DiskError("invalid_request", 422)
    file_id = attachment["file_id"]
    if (not isinstance(file_id, str) or not 1 <= len(file_id) <= 255
            or not file_id.isascii() or not file_id.isprintable()):
        raise DiskError("invalid_request", 422)
    offered_type = attachment.get("mime_type")
    name = attachment.get("file_name")
    mime_type = mime_type or _attachment_type(name, offered_type)
    extensions, bad_format = _ATTACHMENT_TYPES[mime_type]
    if offered_type is not None and (
        not isinstance(offered_type, str) or not _compatible_mime(offered_type.lower(), mime_type)
    ):
        raise DiskError(bad_format, 422)
    if name is None:
        name = "attachment-" + sha256(file_id.encode()).hexdigest()[:12] + extensions[0]
    if not isinstance(name, str) or not name.lower().endswith(extensions):
        raise DiskError(bad_format, 422)
    name = filename(name)
    return name, mime_type, bad_format, receipt


@contextmanager
def originals(disk, attachments, receipt, required_type=None):
    """Fetch before acquiring the writer lock. Recheck grant and quota at commit."""
    from .disk.ledger import quota
    if not isinstance(attachments, list) or not attachments:
        raise DiskError("attachment_batch_size")
    free = quota(disk.owner)["remaining_bytes"]
    with TemporaryDirectory(prefix="sellrum-") as directory:
        staged = {}
        batch = []
        for i, item in enumerate(attachments):
            name, mime, bad, rid = _metadata(item, required_type, receipt)
            existing = disk.rows.filter(name=name).values_list("size", flat=True).first()
            budget = max(existing or 0, staged.get(name, 0), free)
            path = Path(directory) / str(i)
            with path.open("w+b") as stream:
                size = _download_attachment(item["download_url"], rid, mime, bad, stream, budget)
            if name not in staged and existing is None:
                free -= size
            staged[name] = size
            batch.append((name, path, mime))

        def files():
            for name, path, mime in batch:
                with path.open("rb") as stream:
                    yield name, stream, mime
        yield files()


def detect_type(name, data):
    """Report a known format only when its extension and bytes agree."""
    for mime, (suffixes, _) in _ATTACHMENT_TYPES.items():
        if name.casefold().endswith(suffixes) and _matches_format(data, mime):
            return mime
    return _BINARY_MIME
