#!/usr/bin/env python3
"""One-use browser transfer for the isolated Sellrum QA login link."""
from argparse import ArgumentParser
from base64 import b64encode, urlsafe_b64decode
from functools import partial
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
import json
import os
import re
import secrets
import tempfile
import time


QA_ORIGIN = "https://mcp-stage.78-17-68-165.sslip.io"
AUTH_PATH = "/issuer-onboard-qa/realms/sellrum-dcr-qa/login-actions/action-token"
TRANSFER_PATH = "/issuer-onboard-qa/fresh-browser-transfer"
RUNTIME = Path("/run/sellrum-qa-fresh-transfer")
LIFETIME = 180
TICKET = re.compile(r"[A-Za-z0-9_-]{32}")
SIGNED_LINK = re.compile(re.escape(QA_ORIGIN + AUTH_PATH) + r"\?key=(?:[A-Za-z0-9_-]+\.){2}[A-Za-z0-9_-]+&client_id=account-console")

SCRIPT = """
const status = document.querySelector("#status");
const button = document.querySelector("#continue");
const ticket = location.hash.slice(1);
history.replaceState(null, "", location.pathname);

async function getLink() {
  if (!/^[A-Za-z0-9_-]{32}$/.test(ticket)) {
    status.textContent = "Приглашение отсутствует или введено неверно.";
    return;
  }
  const response = await fetch(location.pathname, {
    method: "POST", credentials: "omit", cache: "no-store", redirect: "error",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({ticket}),
  });
  if (!response.ok) {
    status.textContent = "Приглашение уже использовано, истекло или указано неверно.";
    return;
  }
  const data = await response.json();
  const destination = new URL(data.url);
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(data.url));
  const hex = Array.from(new Uint8Array(digest), n => n.toString(16).padStart(2, "0")).join("");
  if (destination.origin !== __ORIGIN__ || destination.pathname !== __PATH__ ||
      destination.href !== data.url || !/^\\?key=(?:[A-Za-z0-9_-]+\\.){2}[A-Za-z0-9_-]+&client_id=account-console$/.test(destination.search) ||
      destination.hash || !/^[0-9a-f]{64}$/.test(data.sha256) || hex !== data.sha256) {
    status.textContent = "SHA-256 или адрес не совпал. Переход заблокирован.";
    return;
  }

  status.textContent = "SHA-256 совпал. Ссылка готова к однократному открытию.";
  button.disabled = false;
  button.addEventListener("click", () => {
    button.disabled = true;
    if (Date.now() >= data.expires * 1000) {
      status.textContent = "Приглашение истекло. Переход заблокирован.";
      return;
    }
    location.replace(data.url);
  }, {once: true});
}

getLink().catch(() => {
  status.textContent = "Проверка передачи не завершилась. Переход заблокирован.";
});
""".replace("__ORIGIN__", json.dumps(QA_ORIGIN)).replace("__PATH__", json.dumps(AUTH_PATH))
SCRIPT_CSP = b64encode(sha256(SCRIPT.encode()).digest()).decode()
PAGE = ("""<!doctype html>
<html lang="ru">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Вход Sellrum QA</title>
<h1>Вход Sellrum QA</h1>
<p id="status" role="status">Проверяю SHA-256.</p>
<button type="button" id="continue" disabled>Открыть проверенную ссылку</button>
<script>""" + SCRIPT + "</script>\n").encode()


def ticket_path(root, ticket):
    return root / (sha256(ticket.encode("ascii")).hexdigest() + ".json")


def issue(root, path, expected):
    data = path.read_bytes()
    if len(data) > 4096 or sha256(data).hexdigest() != expected:
        raise ValueError("SHA-256 mismatch for the prepared private file")
    url = data.decode("ascii")
    if not SIGNED_LINK.fullmatch(url):
        raise ValueError("Unexpected target for Sellrum QA transfer")
    token = parse_qs(urlsplit(url).query, strict_parsing=True)["key"][0]
    payload = token.split(".")[1]
    claims = json.loads(urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    now = int(time.time())
    expiration = min(now + LIFETIME, int(claims["exp"]))
    if expiration <= now:
        raise ValueError("The login link expired before transfer")
    for existing in root.glob("*.json"):
        try:
            if int(existing.stat().st_mtime) + LIFETIME < now:
                existing.unlink(missing_ok=True)
        except FileNotFoundError:
            pass
    ticket = secrets.token_urlsafe(24)
    owner = root.stat()
    fd, tmp = tempfile.mkstemp(prefix=".issuing-", dir=root)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as f:
            if os.geteuid() == 0:
                os.fchown(f.fileno(), owner.st_uid, owner.st_gid)
            json.dump({"url": url, "sha256": expected, "expires": expiration}, f, ensure_ascii=True)
        os.replace(tmp, ticket_path(root, ticket))
    finally:
        Path(tmp).unlink(missing_ok=True)
    return ticket


class Handler(BaseHTTPRequestHandler):
    def __init__(self, *args, root, origin, **kwargs):
        self.root = root
        self.origin = origin
        super().__init__(*args, **kwargs)

    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def log_message(self, format, *args):
        pass

    def reply(self, status, body=b"", content_type="text/plain; charset=utf-8"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store, private")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; connect-src 'self'; frame-ancestors 'none'; "
                         "base-uri 'none'; form-action 'none'; script-src 'sha256-" + SCRIPT_CSP + "'")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path != TRANSFER_PATH:
            self.reply(404)
            return
        self.reply(200, PAGE, "text/html; charset=utf-8")

    def do_POST(self):
        if (self.path != TRANSFER_PATH or self.headers.get("Origin") != self.origin
                or self.headers.get("Content-Type") != "application/json"):
            self.reply(404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 1 <= length <= 100:
                raise ValueError("Invalid length")
            data = json.loads(self.rfile.read(length))
            ticket = data.get("ticket") if isinstance(data, dict) else None
            if not isinstance(ticket, str) or not TICKET.fullmatch(ticket):
                raise ValueError("Invalid ticket")
        except (ValueError, UnicodeError):
            self.reply(400)
            return

        source = ticket_path(self.root, ticket)
        claimed = source.with_suffix(".redeeming")
        try:
            os.replace(source, claimed)
        except FileNotFoundError:
            self.reply(404)
            return
        try:
            payload = json.loads(claimed.read_bytes())
            if payload["expires"] <= time.time():
                self.reply(410)
                return
            self.reply(200, json.dumps({
                "url": payload["url"], "sha256": payload["sha256"], "expires": payload["expires"],
            }).encode(), "application/json")
        finally:
            claimed.unlink(missing_ok=True)


def main():
    parser = ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    server = sub.add_parser("serve")
    server.add_argument("--state-dir", type=Path, default=RUNTIME)
    server.add_argument("--origin", default=QA_ORIGIN)
    server.add_argument("--port", type=int, default=38478)
    prepare = sub.add_parser("issue")
    prepare.add_argument("--state-dir", type=Path, default=RUNTIME)
    prepare.add_argument("--origin", default=QA_ORIGIN)
    prepare.add_argument("--file", type=Path, required=True)
    prepare.add_argument("--sha256", required=True)
    args = parser.parse_args()
    if args.command == "serve":
        handler = partial(Handler, root=args.state_dir, origin=args.origin)
        with ThreadingHTTPServer(("127.0.0.1", args.port), handler) as http:
            http.serve_forever()
    else:
        handle = issue(args.state_dir, args.file, args.sha256)
        print(args.origin + TRANSFER_PATH + "#" + handle)


if __name__ == "__main__":
    main()
