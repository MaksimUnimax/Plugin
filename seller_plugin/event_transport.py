"""MCP Events over authenticated, stateless Streamable HTTP."""

import base64
from datetime import timedelta, timezone as utc
import hashlib
import hmac
import json
import logging
import secrets
import socket
import ssl
import time
from http.client import HTTPException, HTTPSConnection
from ipaddress import ip_address
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from asgiref.sync import sync_to_async
from django.db import transaction
from django.utils import timezone
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from .accounts import consume_request_budget
from .automation import Invalid, check_link
from .models import EventSubscription, EventDelivery, PersonalScript
from .permissions import AccessDenied, _cipher

LOG = logging.getLogger("seller_plugin.direct_mcp")
NAME = "script.completed"
EVENT = {
    "name": NAME,
    "description": "Sellrum finished a scheduled calculation. Read the saved script for its result.",
    "delivery": ["webhook"],
    "inputSchema": {
        "type": "object",
        "properties": {"script_id": {"type": "string", "description": "Optional script UUID"}},
        "additionalProperties": False,
    },
    "payloadSchema": {
        "type": "object",
        "properties": {
            "script_id": {"type": "string"},
            "schedule_id": {"type": "string"},
            "run_id": {"type": "string"},
            "version": {"type": "integer"},
        },
        "required": ["script_id", "schedule_id", "run_id", "version"],
        "additionalProperties": False,
    },
}


def iso(t):
    return t.astimezone(utc.utc).isoformat().replace("+00:00", "Z")


def encode(obj):
    return json.dumps(obj, separators=(",", ":"), sort_keys=True, allow_nan=False).encode()


def destination(url):
    if (
        not isinstance(url, str)
        or not 1 <= len(url) <= 4096
        or not url.isascii()
        or any(ord(c) <= 32 or ord(c) == 127 for c in url)
        or "\\" in url
    ):
        raise Invalid("invalid_callback")
    target = urlsplit(url)
    host = target.hostname
    if (
        target.scheme != "https"
        or not host
        or target.port not in (443, None)
        or target.username is not None
        or target.password is not None
        or target.fragment
        or not any(host == zone or host.endswith("." + zone) for zone in ("chatgpt.com", "openai.com"))
    ):
        raise Invalid("invalid_callback")
    return host, (target.path or "/") + ("?" + target.query if target.query else "")


class PublicTLS(HTTPSConnection):
    def connect(self):
        addresses = socket.getaddrinfo(self.host, 443, type=socket.SOCK_STREAM)
        for *_, addr in addresses:
            ip = ip_address(addr[0])
            if not ip.is_global or ip.is_multicast or ip.is_reserved or getattr(ip, "ipv4_mapped", None):
                raise Invalid("invalid_callback")
        deadline = time.monotonic() + self.timeout
        for family, kind, proto, _, addr in addresses:
            if time.monotonic() >= deadline:
                break
            sock = socket.socket(family, kind, proto)
            try:
                sock.settimeout(max(0.1, deadline - time.monotonic()))
                sock.connect(addr)
                self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
                return
            except OSError:
                sock.close()
        raise Invalid("unreachable")


def seal(identifier, details):
    nonce = secrets.token_bytes(12)
    return nonce + _cipher().encrypt(nonce, encode(details), identifier.encode())


def decrypt(row):
    raw = bytes(row.encrypted)
    return json.loads(_cipher().decrypt(raw[:12], raw[12:], row.pk.encode()))


def post(identifier, details, key, body):
    host, path = destination(details["url"])
    data = encode(body)
    ts = str(int(time.time()))
    payload = f"{key}.{ts}.".encode() + data
    keys = [details["secret"]]
    if details.get("rotate_until", 0) > time.time():
        keys.append(details["previous"])
    signatures = [
        "v1," + base64.b64encode(hmac.digest(base64.b64decode(k), payload, "sha256")).decode() for k in keys
    ]
    conn = PublicTLS(host, timeout=5, context=ssl.create_default_context())
    try:
        conn.request(
            "POST",
            path,
            body=data,
            headers={
                "Content-Type": "application/json",
                "webhook-id": key,
                "webhook-timestamp": ts,
                "webhook-signature": " ".join(signatures),
                "X-MCP-Subscription-Id": identifier,
            },
        )
        response = conn.getresponse()
        return response.status, response.read(8193)
    finally:
        conn.close()


def handle(owner, identity, method, params):
    link = check_link(owner, identity)
    if method == "events/list":
        return {"events": [EVENT]}
    if method not in ("events/subscribe", "events/unsubscribe") or params.get("name") != NAME:
        raise ValueError
    args = params.get("arguments", {})
    if not isinstance(args, dict) or set(args) - {"script_id"}:
        raise ValueError
    if "script_id" in args:
        value = args["script_id"]
        if not isinstance(value, str) or str(UUID(value)) != value:
            raise ValueError
        if (
            method == "events/subscribe"
            and not PersonalScript.objects.filter(pk=value, owner_id=owner).exists()
        ):
            raise ValueError
    delivery = params.get("delivery")
    if not isinstance(delivery, dict) or delivery.get("mode") != "webhook":
        raise ValueError
    if method == "events/subscribe":
        raw = delivery.get("secret")
        if not isinstance(raw, str) or not raw.startswith("whsec_") or len(raw) > 94:
            raise ValueError
        secret = raw[6:]
        decoded = base64.b64decode(secret, validate=True)
        if not 24 <= len(decoded) <= 64 or base64.b64encode(decoded).decode("ascii") != secret:
            raise ValueError
    url = delivery.get("url")
    destination(url)
    sub_id = hashlib.sha256(encode([owner, link.subject, NAME, args, url])).hexdigest()
    matches = EventSubscription.objects.filter(pk=sub_id, identity=link)
    if method == "events/unsubscribe":
        matches.delete()
        return {}
    ttl = params.get("ttlMs")
    if ttl is not None and (type(ttl) is not int or ttl <= 0):
        raise ValueError
    if not consume_request_budget("event_setup", owner, 30, 60):
        raise Invalid("rate_limited")
    now = timezone.now()
    old = matches.first()
    details = {"url": url, "secret": secret}
    if old:
        previous = decrypt(old)
        if previous["secret"] != secret:
            details.update(previous=previous["secret"], rotate_until=time.time() + 300)
        elif previous.get("rotate_until", 0) > time.time():
            details = previous
    if old and old.verified_at > now - timedelta(minutes=10) and old.expires > now:
        verified = old.verified_at
    else:
        challenge = secrets.token_urlsafe(32)
        code, reply = post(sub_id, details, uuid4().hex, {"type": "verification", "challenge": challenge})
        try:
            echo = json.loads(reply)["challenge"]
            if not (
                200 <= code < 300
                and isinstance(echo, str)
                and hmac.compare_digest(echo.encode(), challenge.encode())
            ):
                raise Invalid("challenge_failed")
        except (ValueError, TypeError, KeyError):
            raise Invalid("challenge_failed") from None
        verified = timezone.now()
    expires = timezone.now() + timedelta(milliseconds=min(ttl or 86400000, 604800000))
    with transaction.atomic():
        check_link(owner, identity)
        if not old and EventSubscription.objects.filter(identity=link).count() >= 50:
            raise Invalid("rate_limited")
        if old and not matches.filter(verified_at=old.verified_at, expires=old.expires).exists():
            raise Invalid("subscription_changed")
        EventSubscription.objects.update_or_create(
            id=sub_id,
            identity=link,
            defaults={
                "arguments": args,
                "expires": expires,
                "verified_at": verified,
                "encrypted": seal(sub_id, details),
            },
        )
    return {
        "id": sub_id,
        "refreshBefore": iso(expires),
        "cursor": None,
        "truncated": params.get("cursor") is not None,
    }


@transaction.atomic
def deliver():
    row = (
        EventDelivery.objects.select_for_update()
        .filter(due_at__lte=timezone.now())
        .order_by("due_at")
        .first()
    )
    if not row:
        return False
    sub = row.subscription
    tick = row.tick
    job = tick.schedule
    row.due_at = None
    try:
        if job is None or job.script_id != tick.script_id:
            raise Invalid("inactive")
        check_link(job.script.owner_id, sub.identity_id)
        if job.store_id:
            from .automation import key_for

            try:
                key_for(job.script.owner_id, sub.identity_id, job.store_id, job.store_revision)
            except AccessDenied:
                raise Invalid("inactive") from None
        if (
            job.identity_id != sub.identity_id
            or sub.expires <= timezone.now()
            or not job.enabled
            or job.revision != tick.revision
            or tick.status != "ok"
        ):
            raise Invalid("inactive")
        body = {
            "name": NAME,
            "eventId": tick.id.hex,
            "timestamp": iso(tick.completed_at),
            "cursor": None,
            "data": {
                "script_id": str(job.script_id),
                "version": tick.version,
                "run_id": str(tick.pk),
                "schedule_id": str(job.pk),
            },
        }
        row.attempts += 1
        try:
            status, _ = post(sub.pk, decrypt(sub), tick.id.hex, body)
        except (OSError, HTTPException, Invalid):
            status = 503
        row.status = "received" if 200 <= status < 300 else "http_" + str(status)
        if status == 410:
            sub.expires = timezone.now()
            sub.save(update_fields=["expires"])
        elif row.attempts < 5 and (status in (408, 429) or status >= 500):
            row.due_at = timezone.now() + timedelta(seconds=2**row.attempts)
    except Invalid:
        row.status = "inactive"
    row.save()
    LOG.info("event=%s attempt=%s status=%s", tick.id.hex, row.attempts, row.status)
    return True


def event_app(server, resource, verifier):
    original = server._mcp_server.get_capabilities

    def capabilities(*args, **kwargs):
        return original(*args, **kwargs).model_copy(update={"events": {}})

    server._mcp_server.get_capabilities = capabilities
    app = server.streamable_http_app()

    async def dispatch(scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST":
            return await app(scope, receive, send)
        req = Request(scope, receive)
        raw = bytearray()
        async for chunk in req.stream():
            raw.extend(chunk)
            if len(raw) > 512 * 1024:
                return await Response(status_code=413)(scope, receive, send)
        try:
            msg = json.loads(raw)
        except (ValueError, RecursionError):
            msg = None
        if not isinstance(msg, dict) or not str(msg.get("method", "")).startswith("events/"):
            queue = [{"type": "http.request", "body": bytes(raw), "more_body": False}]

            async def replay():
                return queue.pop() if queue else await receive()

            return await app(scope, replay, send)
        if (
            req.headers.get("host") != resource.netloc
            or req.headers.get("origin") not in (None, "https://chatgpt.com", "https://" + resource.netloc)
            or req.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json"
        ):
            return await Response(status_code=403)(scope, receive, send)
        scheme, _, token = req.headers.get("authorization", "").partition(" ")
        auth = await verifier.verify_token(token) if scheme.lower() == "bearer" else None
        if not auth:
            return await Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})(
                scope, receive, send
            )
        method = msg.get("method")
        payload = {"jsonrpc": "2.0", "id": msg.get("id")}
        try:
            if (
                msg.get("jsonrpc") != "2.0"
                or type(msg.get("id")) not in (int, str)
                or not isinstance(msg.get("params", {}), dict)
            ):
                raise ValueError
            payload["result"] = await sync_to_async(handle)(
                int(auth.subject), auth.identity_id, method, msg.get("params", {})
            )
        except (ValueError, TypeError, KeyError):
            payload["error"] = {"code": -32602, "message": "Invalid parameters"}
        except (Invalid, OSError, HTTPException) as exc:
            reason = (
                exc.code
                if isinstance(exc, Invalid)
                else "timeout"
                if isinstance(exc, TimeoutError)
                else "unreachable"
            )
            payload["error"] = {
                "code": -32015,
                "message": "Subscription unavailable",
                "data": {"reason": reason},
            }
        LOG.info(
            "event_method=%s status=%s",
            method if method in ("events/list", "events/subscribe", "events/unsubscribe") else "unknown",
            "error" if "error" in payload else "ok",
        )
        return await JSONResponse(payload)(scope, receive, send)

    return dispatch
