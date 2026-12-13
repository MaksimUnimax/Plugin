"""Data-driven read transport. API responses never define the host or enable an effect."""
from dataclasses import dataclass
from http.client import HTTPSConnection, HTTPException
from pathlib import Path
from urllib.parse import urlencode
from uuid import uuid4
import json
import logging
import re

from jsonschema import Draft202012Validator, FormatChecker
from seller_plugin.accounts import consume_request_budget
from django.db import transaction
from django.utils import timezone
from seller_plugin.models import MarketReadObservation, Provider, StoreKey
from .context import Fault, stamp
from .storage import encode

MARKET_LIMIT = 60
DISCOVERY_LIMIT = 30
LOG = logging.getLogger("seller_plugin.direct_mcp")
SELLER, ADS, WB = Provider.OZON_SELLER, Provider.OZON_PERFORMANCE, Provider.WB
HOSTS = {SELLER: "api-seller.ozon.ru", ADS: "api-performance.ozon.ru", WB: "advert-api.wildberries.ru"}
WB_HOSTS = frozenset(prefix + ".wildberries.ru" for prefix in (
    "advert-api", "advert-media-api", "common-api", "content-api", "discounts-prices-api",
    "dp-calendar-api", "feedbacks-api", "finance-api", "marketplace-api", "seller-analytics-api",
    "statistics-api", "supplies-api", "documents-api",
))
WB_TOKEN_ERRORS = frozenset(("wb_personal_owner_only", "wb_service_unconfigured",
                             "wb_service_mismatch", "wb_promotion_sandbox_unavailable"))
WRITE_PROVIDER = {"wb.campaign_bid": WB, "ozon.performance_bid": ADS}


def name_for(action, language):
    return action


def definitions():
    catalog = {}
    for provider in HOSTS:
        path = Path(__file__).with_name("api_specs") / (provider + ".json")
        entries = json.loads(path.read_text())
        for entry in entries:
            if "input" in entry:
                if entry.get("effect") != "read" or entry["method"] not in {"GET", "POST"}:
                    raise RuntimeError("unclassified operation")
                if provider == WB and (entry["host"] not in WB_HOSTS or
                        entry["operation"] != entry["method"] + " " + entry["path"]):
                    raise RuntimeError("unapproved WB route")
                Draft202012Validator.check_schema(entry["input"])
        catalog[provider] = entries
    return catalog


CATALOG = definitions()


def read_index():
    index = {}
    for provider, entries in CATALOG.items():
        for op in entries:
            if "input" not in op or op.get("effect") != "read":
                continue
            # Preserve a bare path only when there is exactly one readable variant.
            name = op.get("operation", op["path"])
            if (provider, name) in index:
                raise RuntimeError("duplicate operation")
            index[provider, name] = op
        if provider == WB:
            for op in entries:
                if "input" not in op:
                    continue
                choices = [item for item in entries if item["path"] == op["path"] and "input" in item]
                if len(choices) == 1:
                    index[provider, op["path"]] = op
    return index


READS = read_index()
FORMATS = FormatChecker(formats=("date",))


class VerificationError(Fault):
    def __init__(self, code, status=None):
        super().__init__(code, status)


def send(host, verb, path, headers, body=None, *, allows_empty=False):
    connection = HTTPSConnection(host, timeout=15)
    try:
        connection.request(verb, path, body=encode(body) if body is not None else None,
                           headers={"Accept": "application/json", "Content-Type": "application/json", **headers})
        response = connection.getresponse()
        if allows_empty and response.status == 204:
            return None
        if response.status != 200:
            raise VerificationError("provider_http", response.status)
        raw = response.read(2*1024**2 + 1)
        if len(raw) > 2*1024**2:
            raise VerificationError("response_limit")
        data = json.loads(raw)
        if not isinstance(data, (dict, list)):
            raise VerificationError("provider_response")
        return data
    except (HTTPException, OSError):
        raise VerificationError("provider_unavailable") from None
    except (ValueError, RecursionError):
        raise VerificationError("provider_response") from None
    finally:
        connection.close()


def authorize(provider, values, owner):
    if provider == SELLER:
        return {"Client-Id": values["client_id"], "Api-Key": values["secret"]}
    if provider == ADS:
        result = send(HOSTS[ADS], "POST", "/api/client/token", {},
                      dict(client_id=values["client_id"], client_secret=values["secret"],
                           grant_type="client_credentials"))
        if not isinstance(result, dict) or not isinstance(result.get("access_token"), str):
            raise VerificationError("provider_response")
        return {"Authorization": "Bearer " + result["access_token"]}
    from seller_plugin.wb_identity import wb_authorization
    return wb_authorization(values["secret"], owner_id=owner)[1]


def roles(headers):
    reply = send(HOSTS[SELLER], "POST", "/v1/roles", headers, {})
    rows = reply.get("roles", reply.get("result")) if isinstance(reply, dict) else None
    if not isinstance(rows, list) or not rows:
        raise VerificationError("provider_response")
    paths = {path for role in rows if isinstance(role, dict) and isinstance(role.get("methods"), list)
             for path in role["methods"] if isinstance(path, str) and path.startswith("/")}
    return sorted(paths)


@dataclass
class Access:
    identity: str
    paths: list
    reads: list
    writes: tuple = ()
    write_state: str = "unknown"

    def as_dict(self):
        return dict(paths=self.paths, reads=self.reads, writes=list(self.writes), write_state=self.write_state)


def discover(provider, credentials, *, owner_id):
    headers = authorize(provider, credentials, owner_id)
    if provider == SELLER:
        paths = roles(headers)
        return Access(credentials["client_id"], paths, [p for p in paths if (SELLER, p) in READS])
    if provider == ADS:
        send(HOSTS[ADS], "GET", "/api/client/campaign", headers)
        return Access(credentials["client_id"], [], ["/api/client/campaign"])
    from seller_plugin.wb_identity import wb_authorization
    claims, _ = wb_authorization(credentials["secret"], owner_id=owner_id)
    send("common-api.wildberries.ru", "GET", "/api/v1/seller-info", headers)
    bits = claims.get("s")
    if type(bits) is not int or not isinstance(claims.get("sid"), (str, int)):
        raise VerificationError("provider_response")
    result = Access(str(claims["sid"]), [], ["/api/v1/seller-info"])
    if bits & 64:
        try:
            send(HOSTS[WB], "GET", "/adv/v1/promotion/count", headers)
        except VerificationError as e:
            if e.status in (402, 403):
                return result
            raise
        result.reads.append("/adv/v1/promotion/count")
        if bits & (1 << 30):
            result.write_state = "read_only"
        else:
            result.writes, result.write_state = ("wb.campaign_bid",), "verified"
    return result


def provider_fault(exc):
    if exc.status == 429:
        return Fault("provider_rate_limited", 429)
    if exc.status in (401, 403):
        return Fault("provider_denied", 403)
    return Fault(f"provider_http_{exc.status}" if exc.status else exc.code, 502)


def checked_headers(key):
    from seller_plugin.permissions import _open
    from cryptography.exceptions import InvalidTag
    try:
        return authorize(key.provider, _open(key), key.owner_id)
    except (KeyError, ValueError, InvalidTag):
        raise Fault("credential_unavailable", 503) from None


def route_name(definition):
    return definition.get("operation", definition["path"])


@transaction.atomic
def observe(key, operation, status, call_id):
    # The latest bounded diagnostic is advisory, never a permission cache.
    if not StoreKey.objects.select_for_update().filter(
            pk=key.pk, owner_id=key.owner_id, revision=key.revision).exists():
        raise Fault("changed_key")
    MarketReadObservation.objects.update_or_create(
        key_id=key.pk, operation=operation,
        defaults=dict(key_revision=key.revision, http_status=status, call_id=call_id,
                      observed_at=timezone.now()))


def last_check(observation):
    if observation is None:
        return None
    status = observation.http_status
    outcome = {200: "ok", 204: "no_content", 401: "provider_denied", 403: "provider_denied",
               402: "provider_payment_required", 429: "provider_rate_limited"}.get(status, "provider_error")
    return dict(outcome=outcome, http_status=status, call_id=observation.call_id.hex,
                observed_at=observation.observed_at.isoformat())


def observations(owner):
    from django.db.models import F
    grouped = {}
    rows = MarketReadObservation.objects.filter(
        key__owner_id=owner, key_revision=F("key__revision")).order_by("-observed_at")
    for row in rows:
        grouped.setdefault(str(row.key_id), []).append(dict(operation=row.operation, **last_check(row)))
    return grouped


def reference(ctx, key_id, query="", offset=0, limit=20, operation=None):
    grant = ctx.grant(key_id)
    key = grant.key
    provider = key.provider
    advertised = None
    if provider == SELLER:
        if not consume_request_budget("market.discovery", key.pk, DISCOVERY_LIMIT, 60):
            raise Fault("rate_limited", 429)
        try:
            advertised = set(roles(checked_headers(key)))
        except VerificationError as exc:
            raise provider_fault(exc) from None
        ctx.grant(key.pk, stamp(grant))
    observed = {o.operation: o for o in MarketReadObservation.objects.filter(
        key_id=key.pk, key_revision=key.revision)}
    rows = []
    matched = set()
    for definition in CATALOG[provider]:
        path = definition["path"]
        matched.add(path)
        if operation is not None and operation not in (path, definition.get("operation")):
            continue
        if query.casefold() not in (path + " " + definition["name"]).casefold():
            continue
        item = {k:v for k,v in definition.items() if k != "input" or operation}
        item["advertised"] = None if advertised is None else path in advertised
        item["read_supported"] = "input" in definition
        item["last_check"] = last_check(observed.get(route_name(definition))) if item["read_supported"] else None
        if not item["read_supported"]:
            item.setdefault("unavailable", "sellrum_no_read_schema")
        elif item["advertised"] is False:
            item["unavailable"] = "provider_role_missing"
        rows.append(item)
    for path in sorted((advertised or set()) - matched):
        if (operation is None or operation == path) and query.casefold() in path.casefold():
            rows.append(dict(path=path, read_supported=False, advertised=True,
                             unavailable="sellrum_missing_operation", last_check=None))
    ctx.grant(key.pk, stamp(grant))
    return dict(provider=provider, revision=key.revision,
                observed_successes=sum(1 for r in rows if (r.get("last_check") or {}).get("http_status") in (200, 204)),
                observed_denials=sum(1 for r in rows if (r.get("last_check") or {}).get("http_status") in (401, 403)),
                methods=rows[offset:offset+limit],
                count=len(rows), advertised_count=None if advertised is None else len(advertised),
                matching_reads=sum(r["read_supported"] and r["advertised"] is not False for r in rows),
                next_offset=offset+limit if len(rows)>offset+limit else None)


def prepare(key, path, params):
    operation = READS.get((key.provider, path))
    if not operation:
        raise Fault("method_not_supported", 422)
    if not isinstance(params, dict) or len(encode(params)) > 131072:
        raise Fault("invalid_parameters", 422)
    if not Draft202012Validator(operation["input"], format_checker=FORMATS).is_valid(params):
        raise Fault("invalid_parameters", 422)
    route = operation["path"]
    values = params.copy()
    for field in re.findall(r"{(\w+)}", route):
        value = str(values.pop(field, ""))
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", value):
            raise Fault("invalid_parameters", 422)
        route = route.replace("{"+field+"}", value)
    verb = operation["method"]
    if key.provider == WB:
        def parameter(v):
            return str(v).lower() if isinstance(v, bool) else str(v)

        query = {}
        for name in operation["query"]:
            if name in values:
                value = values.pop(name)
                if isinstance(value, list):
                    value = [parameter(v) for v in value]
                    query[name] = ",".join(value) if name in operation["csv"] else value
                else:
                    query[name] = parameter(value)
        if query:
            route += "?" + urlencode(query, doseq=True)
        body = values.pop("body", None)
        if values or len(route) > 8192:
            raise Fault("invalid_parameters", 422)
        return verb, route, body
    if verb == "GET" and values:
        route += "?" + urlencode(values, doseq=True)
    return verb, route, values if verb == "POST" else None


def read(ctx, key_id, operation, params, *, guard=None):
    grant = ctx.grant(key_id)
    key = grant.key
    verb, route, body = prepare(key, operation, params)
    if not consume_request_budget("market.read", key.pk, MARKET_LIMIT, 60):
        raise Fault("rate_limited", 429)
    definition = READS[key.provider, operation]
    host = definition["host"] if key.provider == WB else HOSTS[key.provider]
    call_id = uuid4().hex

    def recheck():
        if guard:
            guard()
        ctx.grant(key.pk, stamp(grant))

    try:
        recheck()
        headers = checked_headers(key)
        if key.provider == SELLER and operation != "/v1/roles" and operation not in roles(headers):
            raise Fault("method_not_granted", 403)
        recheck()
        try:
            data = send(host, verb, route, headers, body, allows_empty=definition.get("allows_empty", False))
        except VerificationError as exc:
            recheck()
            if exc.status:
                observe(key, route_name(definition), exc.status, call_id)
            raise
        recheck()
        observe(key, route_name(definition), 204 if data is None else 200, call_id)
        recheck()
    except VerificationError as exc:
        LOG.warning("market=%s call=%s status=%s", key.provider, call_id, exc.status)
        raise provider_fault(exc) from None
    LOG.info("provider=%s op=%s call=%s", key.provider, operation, call_id)
    return {"call_id":call_id, "body":data, "operation":operation, "key_id":str(key.pk),
            "provider":key.provider, "http_status":204 if data is None else 200}
