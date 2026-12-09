"""Run supported provider reads using the OAuth link's current store grant."""

from dataclasses import asdict
from datetime import date, datetime, timedelta
from urllib.parse import urlencode

from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import permissions, wb_finance
from .market_access import (
    OZON_CAMPAIGNS, OZON_FBS, OZON_FINANCE_ACCRUALS, WB_CAMPAIGN_LIST, WB_FINANCE_REPORT, VerificationError,
    _request, ozon_performance_campaigns, ozon_performance_token,
)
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
    if type(limit) is not int or not 1 <= limit <= max_limit:
        raise ValueError
    return limit, _cursor(values["cursor"])


def _cursor(cursor):
    if not isinstance(cursor, str) or len(cursor) > 2048 or (cursor and not cursor.isprintable()):
        raise ValueError
    return cursor


def _objects(body, key):
    rows = body.get(key)
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise VerificationError("provider_response")
    return rows


def _wb_page(token, limit, cursor):
    query = {"limit": limit}
    if cursor:
        query["next"] = cursor
    body = _request(
        "advert-api.wildberries.ru", "GET", "/api/advert/v3/adverts?" + urlencode(query),
        {"Authorization": token, "Accept": "application/json"},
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


@csrf_exempt  # Authenticated only by the local Stage service.
@never_cache
@require_POST
@record_stage_success
def read(request, key_id, operation):
    try:
        owner_id = authenticate_stage(request)
        access = (owner_id, request._stage_identity_id, key_id, operation)
        if operation == OZON_FBS:
            values = read_calculation_fields(request, {"since", "to", "limit", "cursor"})
            since, to = _time(values["since"]), _time(values["to"])
            if not timedelta(0) <= to - since <= timedelta(days=31):
                raise ValueError
            limit, cursor = _page(values, 100)
            key = permissions.stage_read_key(*access)
            credential = permissions.open_stage_credentials(key)
            client = OzonSellerClient(credential["client_id"], credential["secret"])
            postings, next_cursor = client.list_fbs_page(since, to, limit, cursor)
            result = {"postings": [asdict(posting) for posting in postings], "next_cursor": next_cursor}
        elif operation == OZON_FINANCE_ACCRUALS:
            values = read_calculation_fields(request, {"date", "cursor"})
            raw_date = values["date"]
            if not isinstance(raw_date, str):
                raise ValueError
            day = date.fromisoformat(raw_date)
            if day.isoformat() != raw_date:
                raise ValueError
            cursor = _cursor(values["cursor"])
            key = permissions.stage_read_key(*access)
            credential = permissions.open_stage_credentials(key)
            client = OzonSellerClient(credential["client_id"], credential["secret"])
            accruals, next_cursor = client.list_finance_accruals_page(day, cursor)
            result = {"accruals": [asdict(accrual) for accrual in accruals], "next_cursor": next_cursor}
        elif operation == WB_FINANCE_REPORT:
            values = read_calculation_fields(request, {"date", "limit", "cursor"})
            raw_date = values["date"]
            if not isinstance(raw_date, str):
                raise ValueError
            day = date.fromisoformat(raw_date)
            if day.isoformat() != values["date"] or day < date(2024, 1, 29) or day > wb_finance.latest_reporting_day():
                raise ValueError
            limit, cursor = _page(values, wb_finance.MAX_PAGE)
            cursor = wb_finance.parse_cursor(cursor)
            key = permissions.stage_read_key(*access)
            result = wb_finance.read_page(permissions.open_stage_credentials(key)["secret"], day, limit, cursor)
        elif operation == WB_CAMPAIGN_LIST:
            limit, cursor = _page(read_calculation_fields(request, {"limit", "cursor"}), 50)
            key = permissions.stage_read_key(*access)
            result = _wb_page(permissions.open_stage_credentials(key)["secret"], limit, cursor)
        else:  # The URL configuration maps this route to OZON_CAMPAIGNS.
            read_calculation_fields(request, set())
            key = permissions.stage_read_key(*access)
            credential = permissions.open_stage_credentials(key)
            token = ozon_performance_token(credential["client_id"], credential["secret"])
            permissions.stage_read_key(*access, revision=key.revision)
            result = _performance_list(token)
        permissions.stage_read_key(*access, revision=key.revision)
    except permissions.AccessDenied as error:
        return JsonResponse({"error": error.code}, status=error.http_status)
    except (ValueError, OverflowError):
        return JsonResponse({"error": "invalid_request"}, status=400)
    except (VerificationError, SellerAPIError) as error:
        # Surface failure instead of returning an empty list or provider error text.
        if error.status == 429:
            return JsonResponse({"error": "provider_rate_limited"}, status=429)
        if error.status == 402 and operation == WB_FINANCE_REPORT:
            return JsonResponse({"error": "provider_payment_required"}, status=402)
        if error.status in (401, 403):
            return JsonResponse({"error": "provider_denied"}, status=403)
        return JsonResponse({"error": "provider_read_failed"}, status=502)
    return JsonResponse(result)
