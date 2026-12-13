"""Data-driven read transport. API responses never define the host or enable an effect."""
from dataclasses import dataclass
from http.client import HTTPSConnection, HTTPException
from pathlib import Path
from urllib.parse import urlencode
from uuid import uuid4
import json
import logging
import re

from jsonschema import Draft202012Validator
from seller_plugin.accounts import consume_request_budget
from seller_plugin.models import Provider
from .context import Fault, stamp
from .storage import encode

LOG = logging.getLogger("seller_plugin.direct_mcp")
SELLER, ADS, WB = Provider.OZON_SELLER, Provider.OZON_PERFORMANCE, Provider.WB
HOSTS = {SELLER: "api-seller.ozon.ru", ADS: "api-performance.ozon.ru", WB: "advert-api.wildberries.ru"}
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
                Draft202012Validator.check_schema(entry["input"])
        catalog[provider] = entries
    return catalog


CATALOG = definitions()
READS = {(provider, op["path"]): op for provider, rows in CATALOG.items()
         for op in rows if "input" in op and op.get("effect") == "read"}


class VerificationError(Fault):
    def __init__(self, code, status=None):
        super().__init__(code, status)


def send(host, verb, path, headers, body=None):
    connection = HTTPSConnection(host, timeout=15)
    try:
        connection.request(verb, path, body=encode(body) if body is not None else None,
                           headers={"Accept": "application/json", "Content-Type": "application/json", **headers})
        response = connection.getresponse()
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


def reference(ctx, key_id, query="", offset=0, limit=20, operation=None):
    grant = ctx.grant(key_id)
    key = grant.key
    provider = key.provider
    advertised = None
    if provider == SELLER:
        if not consume_request_budget("market.discovery", key.pk, 30, 60):
            raise Fault("rate_limited", 429)
        try:
            advertised = set(roles(checked_headers(key)))
        except VerificationError as exc:
            raise provider_fault(exc) from None
        ctx.grant(key.pk, stamp(grant))
    rows = []
    matched = set()
    for definition in CATALOG[provider]:
        path = definition["path"]
        matched.add(path)
        if operation is not None and path != operation:
            continue
        if query.casefold() not in (path + " " + definition["name"]).casefold():
            continue
        item = {k:v for k,v in definition.items() if k != "input" or operation}
        item["advertised"] = None if advertised is None else path in advertised
        item["read_supported"] = "input" in definition
        rows.append(item)
    for path in sorted((advertised or set()) - matched):
        if (operation is None or operation == path) and query.casefold() in path.casefold():
            rows.append(dict(path=path, read_supported=False, advertised=True))
    return dict(provider=provider, revision=key.revision, methods=rows[offset:offset+limit],
                count=len(rows), advertised_count=None if advertised is None else len(advertised),
                matching_reads=sum(r["read_supported"] and r["advertised"] is not False for r in rows),
                next_offset=offset+limit if len(rows)>offset+limit else None)


def prepare(key, path, params):
    operation = READS.get((key.provider, path))
    if not operation:
        raise Fault("method_not_supported", 422)
    if not isinstance(params, dict) or len(encode(params)) > 131072:
        raise Fault("invalid_parameters", 422)
    if not Draft202012Validator(operation["input"]).is_valid(params):
        raise Fault("invalid_parameters", 422)
    route = operation["path"]
    values = params.copy()
    for field in re.findall(r"{(\w+)}", route):
        value = str(values.pop(field, ""))
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", value):
            raise Fault("invalid_parameters", 422)
        route = route.replace("{"+field+"}", value)
    verb = operation["method"]
    if verb == "GET" and values:
        route += "?" + urlencode(values, doseq=True)
    return verb, route, values if verb == "POST" else None


def read(ctx, key_id, operation, params, *, guard=None):
    grant = ctx.grant(key_id)
    key = grant.key
    verb, route, body = prepare(key, operation, params)
    if not consume_request_budget("market.read", key.pk, 60, 60):
        raise Fault("rate_limited", 429)
    host = HOSTS[key.provider]
    if key.provider == WB and operation == "/api/v1/seller-info":
        host = "common-api.wildberries.ru"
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
        data = send(host, verb, route, headers, body)
        recheck()
    except VerificationError as exc:
        LOG.warning("market=%s call=%s status=%s", key.provider, call_id, exc.status)
        raise provider_fault(exc) from None
    LOG.info("provider=%s op=%s call=%s", key.provider, operation, call_id)
    return {"call_id":call_id, "body":data, "operation":operation}
