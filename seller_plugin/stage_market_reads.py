"""Run supported provider reads using the OAuth link's current store grant."""

from dataclasses import asdict
from datetime import datetime, timedelta
from urllib.parse import urlencode

from cryptography.exceptions import InvalidTag
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import permissions
from .market_limits import OZON_FBS_PAGE, WB_CAMPAIGN_PAGE
from .market_access import (
    OZON_CAMPAIGNS, OZON_FBS, WB_CAMPAIGN_LIST, WB_TOKEN_ERRORS, VerificationError,
    _request, ozon_performance_campaigns, ozon_performance_token, wb_authorization,
)
from .models import Provider
from .ozon_seller import OzonSellerClient, SellerAPIError
from .sandbox import authenticate_stage, read_calculation_fields, record_stage_success


def _time(value):
    if not isinstance(value, str) or len(value) > 40 or "T" not in value:
        raise ValueError
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.microsecond:
        raise ValueError
    return parsed


def _page(values, max_limit):
    limit = values["limit"]
    cursor = values["cursor"]
    if type(limit) is not int or not 1 <= limit <= max_limit:
        raise ValueError
    if not isinstance(cursor, str) or len(cursor) > 2048 or (cursor and not cursor.isprintable()):
        raise ValueError
    return limit, cursor


def _objects(body, key):
    rows = body.get(key)
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise VerificationError("provider_response")
    return rows


def _wb_page(headers, limit, cursor):
    query = {"limit": limit}
    if cursor:
        query["next"] = cursor
    body = _request(
        "advert-api.wildberries.ru", "GET", "/api/advert/v3/adverts?" + urlencode(query),
        headers,
    )
    next_cursor = body.get("next")
    if not isinstance(next_cursor, str) or (next_cursor and next_cursor == cursor):
        raise VerificationError("provider_response")
    campaigns = []
    for row in _objects(body, "adverts"):
        settings = row.get("settings")
        if (type(row.get("advertId")) is not int or type(row.get("status")) is not int
                or not isinstance(settings, dict) or not isinstance(settings.get("name"), str)
                or not isinstance(settings.get("paymentType"), str)):
            raise VerificationError("provider_response")
        campaigns.append({"id": row["advertId"], "status": row["status"],
                          "title": settings["name"], "payment_type": settings["paymentType"]})
    return {"campaigns": campaigns, "next_cursor": next_cursor or None}


def _performance_list(token):
    campaigns = []
    for row in _objects(ozon_performance_campaigns(token), "list"):
        campaign_id = row.get("id")
        if (type(campaign_id) not in (int, str) or not isinstance(row.get("state"), str)
                or not isinstance(row.get("title"), str)):
            raise VerificationError("provider_response")
        campaigns.append({"id": str(campaign_id), "state": row["state"], "title": row["title"]})
    return {"campaigns": campaigns}


def _credentials(key):
    try:
        values = permissions._open(key)
    except (InvalidTag, KeyError, TypeError, ValueError):
        raise permissions.AccessDenied("credential_unavailable", 503) from None
    fields = ("secret",) if key.provider == Provider.WB else ("client_id", "secret")
    if not isinstance(values, dict) or any(
        not isinstance(values.get(field), str) or not values[field] for field in fields
    ):
        raise permissions.AccessDenied("credential_unavailable", 503)
    return values


def read_ozon_fbs_page(owner_id, identity_id, key_id, values):
    since, to = _time(values["since"]), _time(values["to"])
    if not timedelta(0) <= to - since <= timedelta(days=31):
        raise ValueError
    limit, cursor = _page(values, OZON_FBS_PAGE)
    access = (owner_id, identity_id, key_id, OZON_FBS)
    key = permissions.stage_read_key(*access)
    credential = _credentials(key)
    client = OzonSellerClient(credential["client_id"], credential["secret"])
    postings, next_cursor = client.list_fbs_page(since, to, limit, cursor)
    permissions.stage_read_key(*access, revision=key.revision)
    return {"postings": [asdict(posting) for posting in postings], "next_cursor": next_cursor}


def read_ozon_performance_campaigns(owner_id, identity_id, key_id):
    access = (owner_id, identity_id, key_id, OZON_CAMPAIGNS)
    key = permissions.stage_read_key(*access)
    credential = _credentials(key)
    token = ozon_performance_token(credential["client_id"], credential["secret"])
    permissions.stage_read_key(*access, revision=key.revision)
    result = _performance_list(token)
    permissions.stage_read_key(*access, revision=key.revision)
    return result


def read_wb_campaign_page(owner_id, identity_id, key_id, values):
    limit, cursor = _page(values, WB_CAMPAIGN_PAGE)
    access = (owner_id, identity_id, key_id, WB_CAMPAIGN_LIST)
    key = permissions.stage_read_key(*access)
    token = _credentials(key)["secret"]
    _, headers = wb_authorization(token, owner_id=owner_id)
    result = _wb_page(headers, limit, cursor)
    permissions.stage_read_key(*access, revision=key.revision)
    return result


def provider_read_error(error):
    if isinstance(error, VerificationError) and error.code in WB_TOKEN_ERRORS:
        return error.code, 403
    if error.status == 429:
        return "provider_rate_limited", 429
    if error.status in (401, 403):
        return "provider_denied", 403
    return "provider_read_failed", 502


@csrf_exempt  # Authenticated only by the local Stage service.
@never_cache
@require_POST
@record_stage_success(business_operation="marketplace_read")
def read(request, key_id, operation):
    try:
        owner_id = authenticate_stage(request)
        if operation == OZON_FBS:
            values = read_calculation_fields(request, {"since", "to", "limit", "cursor"})
            return JsonResponse(read_ozon_fbs_page(owner_id, request._stage_identity_id, key_id, values))
        if operation == OZON_CAMPAIGNS:
            read_calculation_fields(request, set())
            return JsonResponse(read_ozon_performance_campaigns(owner_id, request._stage_identity_id, key_id))
        if operation == WB_CAMPAIGN_LIST:
            values = read_calculation_fields(request, {"limit", "cursor"})
            return JsonResponse(read_wb_campaign_page(owner_id, request._stage_identity_id, key_id, values))
        raise ValueError
    except permissions.AccessDenied as error:
        return JsonResponse({"error": error.code}, status=error.http_status)
    except (ValueError, OverflowError):
        return JsonResponse({"error": "invalid_request"}, status=400)
    except (VerificationError, SellerAPIError) as error:
        # Surface failure instead of returning an empty list or provider error text.
        code, status = provider_read_error(error)
        return JsonResponse({"error": code}, status=status)
