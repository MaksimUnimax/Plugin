"""An Ozon accruals input for a closed Stage scheduled calculation."""

import json
from dataclasses import asdict
from datetime import date
from uuid import UUID

from django.conf import settings
from django.utils import timezone

from . import permissions, work_scripts
from .market_access import OZON_FINANCE_ACCRUALS
from .ozon_seller import OzonSellerClient, SellerAPIError
from .sandbox import MAX_REQUEST_BYTES

MAX_PAGES = 20


def parse_day(value):
    try:
        day = date.fromisoformat(value)
        if day.isoformat() != value:
            raise ValueError
    except (TypeError, ValueError):
        raise work_scripts.ScriptProblem("invalid_source_date", 422) from None
    return day


def _read_key(owner_id, identity_id, key_id, *, revision=None):
    if not settings.STAGE_LINK_ENABLED:
        raise permissions.AccessDenied("stage_source_disabled")
    return permissions.stage_read_key(owner_id, identity_id, key_id, OZON_FINANCE_ACCRUALS, revision=revision)


def describe(owner_id, identity_id, key_id, day):
    key = _read_key(owner_id, identity_id, key_id)
    return {
        "identity_id": identity_id, "key_id": str(key.id), "key_revision": key.revision,
        "date": day.isoformat(),
    }


def check_access(owner_id, source):
    _read_key(owner_id, source["identity_id"], UUID(source["key_id"]), revision=source["key_revision"])


def read(owner_id, source, deadline):
    key = _read_key(owner_id, source["identity_id"], UUID(source["key_id"]))
    if key.revision != source["key_revision"]:
        raise permissions.AccessDenied("changed_key", 409)
    credentials = permissions.open_stage_credentials(key)
    client = OzonSellerClient(credentials["client_id"], credentials["secret"])
    day = parse_day(source["date"])
    data = {"date": day.isoformat(), "accruals": []}
    seen_ids = set()
    consumed_cursors = {""}
    cursor = ""
    for page in range(1, MAX_PAGES + 1):
        check_access(owner_id, source)
        ensure_fresh(deadline)
        try:
            rows, next_cursor = client.list_finance_accruals_page(day, cursor)
        except SellerAPIError as error:
            if error.status == 429:
                raise work_scripts.ScriptProblem("provider_rate_limited", 429) from None
            if error.status in (401, 403):
                raise work_scripts.ScriptProblem("provider_denied", 403) from None
            raise work_scripts.ScriptProblem("provider_read_failed", 502) from None

        for row in rows:
            if row.date != data["date"] or row.accrual_id in seen_ids:
                raise work_scripts.ScriptProblem("invalid_provider_data", 502)
            seen_ids.add(row.accrual_id)
            data["accruals"].append(asdict(row))
        if len(json.dumps(data, ensure_ascii=False).encode("utf-8")) > MAX_REQUEST_BYTES:
            raise work_scripts.ScriptProblem("too_large", 422)
        if next_cursor is None:
            check_access(owner_id, source)
            ensure_fresh(deadline)
            meta = {
                "provider": "ozon_seller", "date": data["date"], "pages": page, "rows": len(seen_ids),
                "collected_at": timezone.now().isoformat(),
            }
            return data, meta
        if next_cursor in consumed_cursors:
            raise work_scripts.ScriptProblem("invalid_provider_data", 502)
        consumed_cursors.add(next_cursor)
        cursor = next_cursor
    raise work_scripts.ScriptProblem("provider_page_limit", 422)


def ensure_fresh(deadline):
    if timezone.now() >= deadline:
        raise work_scripts.ScriptProblem("stale_source", 409)
