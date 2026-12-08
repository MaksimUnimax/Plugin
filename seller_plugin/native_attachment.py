"""Import one original PNG through the authenticated ChatGPT file input."""

from hashlib import sha256
from http.client import HTTPSConnection, HTTPException
from ipaddress import ip_address
import socket
from time import monotonic
from urllib.parse import urljoin, urlsplit

from . import workspace

_PNG_START = b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR"
_PNG_END = b"\x00\x00\x00\x00IEND\xaeB\x60\x82"
_PNG_TYPES = {"image/png", "application/octet-stream"}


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


def _download_target(url):
    if not isinstance(url, str) or not 1 <= len(url) <= 8192 or not url.isascii() or any(
        not char.isprintable() or char.isspace() for char in url
    ):
        raise workspace.WorkspaceProblem("attachment_source_not_allowed", 422)
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        if (parsed.scheme != "https" or parsed.port not in (None, 443)
                or "@" in parsed.netloc or parsed.fragment or not host):
            raise ValueError
    except ValueError:
        raise workspace.WorkspaceProblem("attachment_source_not_allowed", 422) from None
    if not (
        host.endswith(".oaiusercontent.com")
        or (host == "chatgpt.com" and parsed.path == "/backend-api/estuary/content")
    ):
        raise workspace.WorkspaceProblem("attachment_source_not_allowed", 422)
    path = parsed.path or "/"
    return host, path + ("?" + parsed.query if parsed.query else "")


def _read_png(response, deadline):
    mime_type = response.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
    if mime_type not in _PNG_TYPES:
        raise workspace.WorkspaceProblem("attachment_not_png", 422)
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
    if len(content) < 45 or not content.startswith(_PNG_START) or not content.endswith(_PNG_END):
        raise workspace.WorkspaceProblem("attachment_not_png", 422)
    return bytes(content)


def _download_png(url):
    deadline = monotonic() + 10
    for hop in range(2):
        host, path = _download_target(url)
        connection = _AttachmentConnection(host, timeout=max(0.1, deadline - monotonic()))
        try:
            connection.request("GET", path, headers={
                "Accept": "image/png, application/octet-stream", "Accept-Encoding": "identity",
            })
            with connection.getresponse() as response:
                if response.status == 200:
                    return _read_png(response, deadline)
                location = response.getheader("Location")
                if hop == 0 and response.status in (301, 302, 303, 307, 308) and location:
                    url = urljoin(url, location)
                    continue
                if response.status in (401, 403, 404, 410):
                    raise workspace.WorkspaceProblem("attachment_link_unavailable", 422)
                raise workspace.WorkspaceProblem("attachment_download_failed", 502)
        except (HTTPException, OSError):
            # The temporary signed URL and provider errors must not reach logs or callers.
            raise workspace.WorkspaceProblem("attachment_download_failed", 502) from None
        finally:
            connection.close()


def read_png_attachment(attachment):
    if not isinstance(attachment, dict) or not {"download_url", "file_id"} <= attachment.keys():
        raise workspace.WorkspaceProblem("invalid_request", 422)
    file_id = attachment["file_id"]
    if (not isinstance(file_id, str) or not 1 <= len(file_id) <= 255
            or not file_id.isascii() or not file_id.isprintable()):
        raise workspace.WorkspaceProblem("invalid_request", 422)
    mime_type = attachment.get("mime_type")
    if mime_type is not None and (not isinstance(mime_type, str) or mime_type.lower() not in _PNG_TYPES):
        raise workspace.WorkspaceProblem("attachment_not_png", 422)
    name = attachment.get("file_name")
    if name is None:
        name = "attachment-" + sha256(file_id.encode()).hexdigest()[:12] + ".png"
    if not isinstance(name, str) or not name.lower().endswith(".png"):
        raise workspace.WorkspaceProblem("attachment_not_png", 422)
    return workspace._name(name), _download_png(attachment["download_url"])
