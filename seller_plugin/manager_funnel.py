"""Record public funnel steps at the page and registration boundaries."""

import logging
from urllib.parse import urlencode
from uuid import uuid4

from django.conf import settings
from django.core import signing
from django.db import DatabaseError
from django.urls import reverse
from django.utils.crypto import salted_hmac

from .models import CustomerAccount, ManagerEvent


logger = logging.getLogger(__name__)
LINK_SALT = "sellrum.manager.registration-link"
LINK_MAX_AGE_SECONDS = 3600


def traffic_origin():
    return "test" if settings.MANAGER_TEST_TRAFFIC else "public"


def landing_id(request):
    if settings.MANAGER_DATA_ALLOWED and request.method == "GET" and not request.user.is_authenticated:
        return f"landing:{uuid4().hex}"
    return None


def registration_url(lang, visit_id):
    query = {"lang": lang}
    if visit_id:
        query["via"] = signing.TimestampSigner(salt=LINK_SALT).sign(visit_id)
    return reverse("register") + "?" + urlencode(query)


def record_landing(visit_id, page, lang):
    try:
        ManagerEvent.objects.create(
            event_id=visit_id, mode="guest", origin=traffic_origin(),
            kind="landing_view", details={"page": page, "language": lang},
        )
    except DatabaseError:
        logger.warning("Sellrum landing telemetry unavailable")


def record_registration_click(request):
    if not settings.MANAGER_DATA_ALLOWED or request.method != "GET":
        return
    token = request.GET.get("via", "")
    if not token or len(token) > 160:
        return
    try:
        visit_id = signing.TimestampSigner(salt=LINK_SALT).unsign(token, max_age=LINK_MAX_AGE_SECONDS)
    except signing.BadSignature:
        return
    origin = traffic_origin()
    try:
        visit = ManagerEvent.objects.filter(event_id=visit_id, mode="guest", origin=origin, kind="landing_view").first()
        if visit is not None:
            ManagerEvent.objects.get_or_create(
                event_id=f"register-click:{visit.event_id}",
                defaults={"mode": "guest", "origin": origin, "kind": "register_click", "details": visit.details},
            )
    except DatabaseError:
        logger.warning("Sellrum registration telemetry unavailable")



def record_member_milestone(kind, subject, details, *, verified_owner_id=None):
    if not settings.MANAGER_DATA_ALLOWED:
        return
    event_key = salted_hmac(f"sellrum.manager.{kind}", subject, algorithm="sha256").hexdigest()
    try:
        if verified_owner_id is not None and not CustomerAccount.objects.filter(owner_id=verified_owner_id).exists():
            return
        ManagerEvent.objects.get_or_create(
            event_id=f"{kind}:{event_key}",
            defaults={"mode": "member", "origin": traffic_origin(), "kind": kind, "details": details},
        )
    except DatabaseError:
        logger.warning("Sellrum member telemetry unavailable")


def record_verified_shop(key):
    record_member_milestone(
        "shop_connection_verified", f"{key.owner_id}:{key.provider}:{key.identity}",
        {"provider": key.provider}, verified_owner_id=key.owner_id,
    )
