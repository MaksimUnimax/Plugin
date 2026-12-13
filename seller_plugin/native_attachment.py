"""Import original attachments through the authenticated ChatGPT file input."""

from codecs import BOM_UTF16_BE, BOM_UTF16_LE, BOM_UTF32_BE, BOM_UTF32_LE
from hashlib import sha256
from io import BytesIO
from http.client import HTTPSConnection, HTTPException
from ipaddress import ip_address
import json
import logging
import re
import socket
from time import monotonic
from urllib.parse import parse_qs, urljoin, urlsplit
from zipfile import BadZipFile, ZipFile

from sellrum_core import storage as workspace
from .workspace_contract import MAX_NATIVE_ATTACHMENTS

_PNG_START = b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR"
_PNG_END = b"\x00\x00\x00\x00IEND\xaeB\x60\x82"
_BINARY_MIME = "application/octet-stream"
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
_DOWNLOAD_SECONDS = 10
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
            raise workspace.WorkspaceProblem("attachment_source_not_allowed", 422)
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
    raise workspace.WorkspaceProblem("attachment_source_not_allowed", 422)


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


def _matches_webp(content):
    if len(content) < 20 or content[:4] != b"RIFF" or content[8:12] != b"WEBP":
        return False
    if int.from_bytes(content[4:8], "little") != len(content) - 8:
        return False
    chunk = content[12:16]
    chunk_size = int.from_bytes(content[16:20], "little")
    chunk_end = 20 + chunk_size + (chunk_size % 2)
    if chunk_end > len(content):
        return False
    if chunk == b"VP8 ":
        return chunk_size >= 10 and content[23:26] == b"\x9d\x01\x2a"
    if chunk == b"VP8L":
        return chunk_size >= 5 and content[20] == 0x2F
    return chunk == b"VP8X" and chunk_size == 10 and len(content) >= chunk_end + 8


def _reject_json_constant(value):
    raise ValueError("Invalid JSON constant: " + value)


def _matches_text(content, mime_type):
    if content.startswith((BOM_UTF32_BE, BOM_UTF32_LE)):
        encoding = "utf-32"
    elif content.startswith((BOM_UTF16_BE, BOM_UTF16_LE)):
        encoding = "utf-16"
    else:
        encoding = "utf-8-sig"
    try:
        decoded = content.decode(encoding)
        if _TEXT_CONTROLS.search(decoded):
            return False
        if mime_type == "application/json":
            json.loads(decoded, parse_constant=_reject_json_constant)
    except (ValueError, RecursionError):
        return False
    return True


def _matches_format(content, mime_type):
    if mime_type in _TEXT_INPUT_ALIASES:
        return _matches_text(content, mime_type)
    office_part = _WORKSPACE_OFFICE_PARTS.get(mime_type)
    if office_part:
        if not content.startswith(b"PK\x03\x04"):
            return False
        try:
            with ZipFile(BytesIO(content)) as package:
                names = set(package.namelist())
        except (BadZipFile, ValueError):
            return False
        return (
            {"[Content_Types].xml", "_rels/.rels", office_part} <= names
            and not any(name.lower().endswith("/vbaproject.bin") for name in names)
        )
    if mime_type == "application/pdf":
        return (
            re.match(rb"%PDF-[12]\.[0-9](?:\r\n|[\r\n])", content) is not None
            and content.rstrip(b" \t\r\n\f").endswith(b"%%EOF")
        )
    if mime_type == "image/jpeg":
        return len(content) >= 12 and content.startswith(b"\xff\xd8\xff") and content.endswith(b"\xff\xd9")
    if mime_type == "image/webp":
        return _matches_webp(content)
    return mime_type == "image/png" and len(content) >= 45 and content.startswith(_PNG_START) and content.endswith(_PNG_END)


def _compatible_mime(offered_type, mime_type):
    return offered_type in (mime_type, _BINARY_MIME) or (
        mime_type in _WORKSPACE_OFFICE_PARTS and offered_type == "application/zip"
    ) or offered_type in _TEXT_INPUT_ALIASES.get(mime_type, ())


def _read_original(response, deadline, mime_type, bad_format):
    offered_type = response.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
    if not _compatible_mime(offered_type, mime_type):
        raise workspace.WorkspaceProblem(bad_format, 422)
    if response.getheader("Content-Encoding", "identity").lower() != "identity":
        raise workspace.WorkspaceProblem("attachment_download_failed", 502)
    declared = response.getheader("Content-Length")
    if declared is not None and (not declared.isascii() or not declared.isdecimal()):
        raise workspace.WorkspaceProblem("attachment_download_failed", 502)
    if declared is not None and (len(declared) > 9 or int(declared) > workspace.MAX_FILE_BYTES):
        raise workspace.WorkspaceProblem("file_too_large", 413)
    content = bytearray()
    while monotonic() < deadline:
        chunk = response.read1(min(65536, workspace.MAX_FILE_BYTES + 1 - len(content)))
        if not chunk:
            break
        content.extend(chunk)
        if len(content) > workspace.MAX_FILE_BYTES:
            raise workspace.WorkspaceProblem("file_too_large", 413)
    else:
        raise workspace.WorkspaceProblem("attachment_download_failed", 502)
    if declared is not None and len(content) != int(declared):
        raise workspace.WorkspaceProblem("attachment_download_failed", 502)
    if not _matches_format(content, mime_type):
        raise workspace.WorkspaceProblem(bad_format, 422)
    return bytes(content)


def _download_attachment(url, receipt, mime_type, bad_format, deadline):
    for hop in range(2):
        host, path, origin = _download_target(url, receipt, hop)
        time_left = deadline - monotonic()
        if time_left <= 0:
            raise workspace.WorkspaceProblem("attachment_download_failed", 502)
        connection = _AttachmentConnection(host, timeout=time_left)
        try:
            connection.request("GET", path, headers={
                "Accept": f"{mime_type}, {_BINARY_MIME}", "Accept-Encoding": "identity",
            })
            with connection.getresponse() as response:
                if response.status == 200:
                    data = _read_original(response, deadline, mime_type, bad_format)
                    _LOG.info("request_id=%s attachment_hop=%d source=%s bytes=%d",
                              receipt, hop, origin, len(data))
                    return data
                location = response.getheader("Location")
                if hop == 0 and response.status in (301, 302, 303, 307, 308) and location:
                    url = urljoin(url, location)
                    continue
                if response.status in (401, 403, 404, 410):
                    raise workspace.WorkspaceProblem("attachment_link_unavailable", 422)
                raise workspace.WorkspaceProblem("attachment_download_failed", 502)
        except workspace.WorkspaceProblem as error:
            if error.code == "attachment_source_not_allowed":
                _LOG.warning("request_id=%s attachment_hop=%d source_rejected=nonpublic_dns", receipt, hop)
            raise
        except (HTTPException, OSError):
            # The temporary signed URL and provider errors must not reach logs or callers.
            raise workspace.WorkspaceProblem("attachment_download_failed", 502) from None
        finally:
            connection.close()


def _attachment_type(name, offered_type):
    if isinstance(name, str):
        for mime_type, (extensions, _) in _ATTACHMENT_TYPES.items():
            if name.lower().endswith(extensions):
                return mime_type
    if name is None and isinstance(offered_type, str) and offered_type.lower() in _ATTACHMENT_TYPES:
        return offered_type.lower()
    raise workspace.WorkspaceProblem("attachment_type_unsupported", 422)


def read_attachment(attachment, mime_type, receipt="", *, deadline=None):
    if not re.fullmatch(r"[0-9a-f]{32}", receipt):
        receipt = "-"
    if not isinstance(attachment, dict) or not {"download_url", "file_id"} <= attachment.keys():
        raise workspace.WorkspaceProblem("invalid_request", 422)
    file_id = attachment["file_id"]
    if (not isinstance(file_id, str) or not 1 <= len(file_id) <= 255
            or not file_id.isascii() or not file_id.isprintable()):
        raise workspace.WorkspaceProblem("invalid_request", 422)
    offered_type = attachment.get("mime_type")
    name = attachment.get("file_name")
    mime_type = mime_type or _attachment_type(name, offered_type)
    extensions, bad_format = _ATTACHMENT_TYPES[mime_type]
    if offered_type is not None and (
        not isinstance(offered_type, str) or not _compatible_mime(offered_type.lower(), mime_type)
    ):
        raise workspace.WorkspaceProblem(bad_format, 422)
    if name is None:
        name = "attachment-" + sha256(file_id.encode()).hexdigest()[:12] + extensions[0]
    if not isinstance(name, str) or not name.lower().endswith(extensions):
        raise workspace.WorkspaceProblem(bad_format, 422)
    name = workspace._name(name)
    if deadline is None:
        deadline = monotonic() + _DOWNLOAD_SECONDS
    content = _download_attachment(attachment["download_url"], receipt, mime_type, bad_format, deadline)
    return name, content, mime_type


def read_attachment_batch(attachments, receipt):
    if not isinstance(attachments, list) or not 2 <= len(attachments) <= MAX_NATIVE_ATTACHMENTS:
        raise workspace.WorkspaceProblem("attachment_batch_size", 422)
    deadline = monotonic() + _DOWNLOAD_SECONDS
    return [read_attachment(item, None, receipt, deadline=deadline) for item in attachments]
