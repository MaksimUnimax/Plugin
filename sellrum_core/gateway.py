"""Credential-bound delivery. The marketplace decides what its key permits."""
from dataclasses import dataclass
from http.client import HTTPSConnection, HTTPException
import base64
import json
import logging
import re
from urllib.parse import urlencode
from uuid import uuid4

from cryptography.exceptions import InvalidTag
from django.db.models import F

from seller_plugin.accounts import consume_request_budget
from seller_plugin.models import MarketReadObservation, Provider
from .context import Fault, stamp
from .storage import encode

MARKET_LIMIT = 60
MAX_RESPONSE = 2 * 1024**2
SELLER, ADS, WB = Provider.OZON_SELLER, Provider.OZON_PERFORMANCE, Provider.WB
LOG = logging.getLogger("seller_plugin.direct_mcp")
WB_TOKEN_ERRORS = frozenset({"wb_personal_owner_only", "wb_service_unconfigured",
                             "wb_service_mismatch", "wb_promotion_sandbox_unavailable"})

# Only the API host is bound to the credential. Clients supply relative paths.
ORIGINS = {
    SELLER: {"default": "api-seller.ozon.ru"},
    ADS: {"default": "api-performance.ozon.ru"},
    WB: {name: name+"-api.wildberries.ru" for name in (
        "advert", "advert-media", "common", "content", "discounts-prices", "dp-calendar",
        "feedbacks", "finance", "marketplace", "seller-analytics", "statistics",
        "supplies", "documents", "user-management",
    )},
}


class VerificationError(Fault):
    def __init__(self, code, status=None):
        super().__init__(code, status)


def send(host, method, route, auth, payload):
    """One HTTP exchange, no redirects and no implicit repeat on an uncertain outcome."""
    connection = HTTPSConnection(host, timeout=15)
    try:
        headers = {"Accept": "application/json", **auth}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        connection.request(method, route, body=payload, headers=headers)
        response = connection.getresponse()
        raw = response.read(MAX_RESPONSE+1)
        if len(raw) > MAX_RESPONSE:
            return response.status, None, "response_limit"
        if not raw:
            return response.status, None, "empty"
        try:
            value = json.loads(raw)
            encode(value)
            return response.status, value, "json"
        except (ValueError, RecursionError):
            return response.status, base64.b64encode(raw).decode("ascii"), "base64"
    except (HTTPException, OSError):
        raise VerificationError("outcome_unknown") from None
    finally:
        connection.close()


def identity_request(host, verb, route, headers, body=None):
    status, data, form = send(host, verb, route, headers, None if body is None else encode(body))
    if status != 200:
        raise VerificationError("provider_http", status)
    if form != "json" or not isinstance(data, dict):
        raise VerificationError("provider_response")
    return data


def authenticate(provider, values, owner):
    if provider == WB:
        from seller_plugin.wb_identity import wb_authorization
        return wb_authorization(values["secret"], owner_id=owner)
    if provider == SELLER:
        return {}, {"Client-Id": values["client_id"], "Api-Key": values["secret"]}
    if provider != ADS:
        raise VerificationError("unsupported_provider")
    payload = identity_request(ORIGINS[ADS]["default"], "POST", "/api/client/token", {},
                               {"grant_type": "client_credentials", "client_id": values["client_id"],
                                "client_secret": values["secret"]})
    token = payload.get("access_token")
    if not isinstance(token, str) or not token:
        raise VerificationError("provider_response")
    return {}, {"Authorization": "Bearer " + token}


@dataclass(frozen=True)
class Access:
    identity: str

    def as_dict(self):
        return {"authority": "marketplace_key"}


def discover(provider, credentials, *, owner_id):
    """Validate the connection only when a key is entered or refreshed."""
    try:
        claims, auth = authenticate(provider, credentials, owner_id)
        if provider == WB:
            identity_request(ORIGINS[WB]["common"], "GET", "/api/v1/seller-info", auth)
            if not claims.get("sid"):
                raise VerificationError("provider_response")
            return Access(str(claims["sid"]))
        if provider == SELLER:
            identity_request(ORIGINS[SELLER]["default"], "POST", "/v1/roles", auth, {})
        return Access(credentials["client_id"])
    except VerificationError as exc:
        if exc.code == "outcome_unknown":
            raise VerificationError("provider_unavailable") from None
        raise


def observations(owner):
    """Historical diagnostics remain visible without participating in dispatch."""
    grouped = {}
    current = MarketReadObservation.objects.filter(key__owner_id=owner, key_revision=F("key__revision"))
    for row in current.order_by("-observed_at"):
        grouped.setdefault(str(row.key_id), []).append(dict(
            operation=row.operation, http_status=row.http_status, call_id=row.call_id.hex,
            observed_at=row.observed_at.isoformat()))
    return grouped


def route_for(provider, method, path, options):
    if not isinstance(method, str) or not re.fullmatch("[A-Z]{3,16}", method):
        raise Fault("invalid_method", 422)
    if (not isinstance(path, str) or not path.startswith("/") or "//" in path
            or not re.fullmatch(r"/[A-Za-z0-9._~!$&'()*+,=:@/-]*", path)
            or set(path.split("/")) & {".", ".."}):
        raise Fault("relative_api_path_required", 422)
    if not isinstance(options, dict) or set(options) - {"service", "query", "body"}:
        raise Fault("invalid_options", 422)
    service = options.get("service", "common" if provider == WB else "default")
    if not isinstance(service, str) or service not in ORIGINS.get(provider, {}):
        raise Fault("unknown_service", 422)
    query = options.get("query", {})
    if not isinstance(query, dict):
        raise Fault("invalid_query", 422)
    pairs = []
    for field, raw in query.items():
        for item in raw if isinstance(raw, list) else [raw]:
            if type(item) not in (str, bool, int, float):
                raise Fault("invalid_query", 422)
            pairs.append((field, str(item).lower() if isinstance(item, bool) else str(item)))
    route = path + ("?" + urlencode(pairs) if pairs else "")
    body = encode(options["body"]) if "body" in options else None
    if len(route) > 8192 or (body and len(body)>131072):
        raise Fault("too_large", 413)
    return ORIGINS[provider][service], route, body


def request(ctx, key_id, method, path, options, *, guard=None):
    from seller_plugin.permissions import _open
    grant = ctx.grant(key_id)
    key = grant.key
    host, route, payload = route_for(key.provider, method, path, options)

    def verify():
        if guard:
            guard()
        ctx.check()
        ctx.grant(key.pk, stamp(grant))

    verify()
    if not consume_request_budget("market.request", key.pk, MARKET_LIMIT, 60):
        raise Fault("rate_limited", 429)
    try:
        _, headers = authenticate(key.provider, _open(key), key.owner_id)
    except VerificationError as exc:
        raise Fault("provider_authentication_failed", 502) from exc
    except (ValueError, KeyError, InvalidTag):
        raise Fault("credential_unavailable", 503) from None
    verify()
    receipt = uuid4().hex
    meta = dict(key_id=str(key.pk), provider=key.provider, call_id=receipt)
    try:
        status, data, form = send(host, method, route, headers, payload)
    except VerificationError:
        LOG.warning("provider=%s call=%s outcome=unknown", key.provider, receipt)
        result = dict(**meta, ok=False, http_status=None, error="outcome_unknown", body=None)
    else:
        LOG.info("provider=%s call=%s status=%s", key.provider, receipt, status)
        result = dict(**meta, ok=200 <= status < 300 and form != "response_limit",
                      http_status=status, body=data, encoding=form)
        if form == "response_limit" or len(encode(result)) > MAX_RESPONSE:
            result.update(ok=False, body=None, error="response_limit")
    verify()
    return result
