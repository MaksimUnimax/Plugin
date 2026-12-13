"""Private Telegram binding. Bot tokens, chat IDs and pairing codes stay out of MCP."""

import hashlib
import os
import re
import secrets
from datetime import timedelta
from uuid import uuid4

import requests
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import render, redirect
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .accounts import language_for, consume_request_budget
from sellrum_core.context import Fault as Invalid, check_link
from .models import TelegramBinding, TelegramNotice, ScriptSchedule
from sellrum_core.storage import get_file


def status(owner):
    return {
        "configured": bool(os.getenv("SELLRUM_TELEGRAM_TOKEN")),
        "linked": TelegramBinding.objects.filter(owner_id=owner, destination__isnull=False).exists(),
        "settings_path": "/notifications/",
    }


def api(method, values, files=None):
    token = os.getenv("SELLRUM_TELEGRAM_TOKEN", "")
    if not re.fullmatch(r"[0-9]+:[a-zA-Z0-9_-]{20,}", token):
        raise Invalid("telegram_unconfigured")
    try:
        with requests.Session() as session:
            session.trust_env = False
            reply = session.post(
                "https://api.telegram.org/bot" + token + "/" + method,
                data=values,
                files=files,
                timeout=(3, 8),
                allow_redirects=False,
            )
            payload = reply.json()
        if reply.status_code == 200 and payload.get("ok") is True:
            return payload["result"]
        raise Invalid("telegram_rejected")
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
        raise Invalid("telegram_unknown") from None


def unlink(row):
    row.destination = None
    row.digest = ""
    row.expires = None
    row.generation = uuid4()
    row.save()
    ScriptSchedule.objects.filter(script__owner_id=row.owner_id, notify=True).update(notify=False)


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def panel(request):
    owner = request.user.pk
    lang = language_for(request)
    context = {"lang": lang, "title": "Telegram", **status(owner)}
    if request.method == "POST":
        if request.POST.get("action") == "unlink":
            with transaction.atomic():
                row = TelegramBinding.objects.select_for_update().filter(owner_id=owner).first()
                if row:
                    unlink(row)
            return redirect("notifications")
        if (
            request.POST.get("action") == "link"
            and not context["linked"]
            and consume_request_budget("telegram_link", owner, 6, 600)
        ):
            try:
                username = api("getMe", {})["username"]
                if not re.fullmatch("[a-zA-Z0-9_]{5,32}", username):
                    raise Invalid("telegram_invalid_bot")
                code = secrets.token_urlsafe(24)
                with transaction.atomic():
                    row, _ = TelegramBinding.objects.select_for_update().get_or_create(owner_id=owner)
                    if row.destination:
                        return redirect("notifications")
                    row.digest = hashlib.sha256(code.encode()).hexdigest()
                    row.expires = timezone.now() + timedelta(minutes=5)
                    row.save()
                context["link"] = f"https://t.me/{username}?start={code}"
            except (Invalid, KeyError):
                context["error"] = True
    return render(request, "seller_plugin/notifications.html", context)


def receive(offset):
    updates = api(
        "getUpdates", {"offset": offset, "limit": 20, "timeout": 0, "allowed_updates": '["message"]'}
    )
    for update in updates:
        offset = update["update_id"] + 1
        msg = update.get("message", {})
        chat = msg.get("chat", {})
        sender = msg.get("from", {})
        if (
            chat.get("type") != "private"
            or not chat.get("id")
            or chat["id"] != sender.get("id")
            or sender.get("is_bot")
        ):
            continue
        match = re.fullmatch(r"/start ([A-Za-z0-9_-]{32})", msg.get("text", ""))
        with transaction.atomic():
            bound = TelegramBinding.objects.select_for_update().filter(destination=chat["id"]).first()
            if bound and msg.get("text") == "/stop":
                unlink(bound)
            elif match and not bound:
                TelegramBinding.objects.select_for_update().filter(
                    owner__is_active=True,
                    destination__isnull=True,
                    expires__gt=timezone.now(),
                    digest=hashlib.sha256(match[1].encode()).hexdigest(),
                ).update(destination=chat["id"], generation=uuid4(), digest="", expires=None)
    return offset


def send(owner, identity, request_key, text, file_id=None):
    if not text.strip() or len(text) > (1024 if file_id else 4096):
        raise Invalid("telegram_invalid_text")
    doc = get_file(owner, file_id, content=True) if file_id else None
    digest = hashlib.sha256(
        (text + "\0" + (str(file_id) + ":" + doc.digest if doc else "")).encode()
    ).hexdigest()
    with transaction.atomic():
        check_link(owner, identity)
        row = (
            TelegramBinding.objects.select_for_update()
            .filter(owner_id=owner, destination__isnull=False)
            .first()
        )
        if not row:
            raise Invalid("telegram_not_linked")
        notice, created = TelegramNotice.objects.get_or_create(
            identity_id=identity,
            request_key=request_key,
            defaults={"generation": row.generation, "digest": digest, "status": "unconfirmed"},
        )
        if not created:
            if notice.digest != digest or notice.generation != row.generation:
                raise Invalid("request_key_conflict")
            return {"status": notice.status, "duplicate": True}
        if not consume_request_budget("telegram_send", owner, 15, 60):
            raise Invalid("telegram_rate_limit")
    with transaction.atomic():
        check_link(owner, identity)
        current = (
            TelegramBinding.objects.select_for_update()
            .filter(owner_id=owner, generation=notice.generation, destination__isnull=False)
            .first()
        )
        if not current:
            raise Invalid("telegram_not_linked")
        try:
            if doc:
                if get_file(owner, file_id).revision != doc.revision:
                    raise Invalid("changed_file")
                receipt = api(
                    "sendDocument",
                    {"chat_id": current.destination, "caption": text},
                    {"document": (doc.name, bytes(doc.content), "application/octet-stream")},
                )
            else:
                receipt = api(
                    "sendMessage",
                    {
                        "chat_id": current.destination,
                        "text": text,
                        "link_preview_options": '{"is_disabled":true}',
                    },
                )
            if receipt.get("chat", {}).get("id") == current.destination and receipt.get("message_id"):
                notice.status = "sent"
        except Invalid as exc:
            notice.status = exc.code
        notice.save(update_fields=["status"])
    return {"status": notice.status, "duplicate": False}
