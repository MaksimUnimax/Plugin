"""Read-only provider discovery. Secrets never appear in provider errors."""

from dataclasses import dataclass, field
import base64
from http.client import HTTPSConnection, HTTPException
import json
import re

from .models import Provider

WB_CAMPAIGN_BID = "wb.campaign_bid"
WB_CAMPAIGN_LIST = "wb.campaigns"
WB_TOKEN_ERRORS = frozenset({
    "wb_personal_owner_only", "wb_service_unconfigured", "wb_service_mismatch", "wb_promotion_sandbox_unavailable",
})
OZON_FBS = "ozon.fbs"
OZON_CAMPAIGNS = "ozon.performance_campaigns"
OZON_PERFORMANCE_BID = "ozon.performance_bid"
READ_PROVIDER = {
    WB_CAMPAIGN_LIST: Provider.WB,
    OZON_FBS: Provider.OZON_SELLER,
    OZON_CAMPAIGNS: Provider.OZON_PERFORMANCE,
}
WRITE_PROVIDER = {
    WB_CAMPAIGN_BID: Provider.WB,
    OZON_PERFORMANCE_BID: Provider.OZON_PERFORMANCE,
}

_ACTION_NAMES = {
    WB_CAMPAIGN_BID: ("Ставка кампании WB", "WB науқанының мөлшерлемесі"),
    WB_CAMPAIGN_LIST: ("Кампании WB", "WB науқандары"),
    OZON_FBS: ("Отправления FBS", "FBS жөнелтілімдері"),
    OZON_CAMPAIGNS: ("Кампании Ozon", "Ozon науқандары"),
    OZON_PERFORMANCE_BID: ("Ставка кампании Ozon", "Ozon науқанының мөлшерлемесі"),
}


def name_for(action, language):
    return _ACTION_NAMES[action][int(language == "kk")]


class VerificationError(Exception):
    def __init__(self, code, status=None):
        self.code = code
        self.status = status


@dataclass(frozen=True)
class VerifiedAccess:
    identity: str
    reads: tuple = field(default_factory=tuple)
    writes: tuple = field(default_factory=tuple)
    write_state: str = "unknown"

    def as_dict(self):
        return {"reads": list(self.reads), "writes": list(self.writes), "write_state": self.write_state}


def _request(host, method, path, headers, data=None):
    connection = HTTPSConnection(host, timeout=25)
    try:
        if data is not None:
            headers = {**headers, "Content-Type": "application/json"}
        connection.request(method, path, None if data is None else json.dumps(data), headers)
        response = connection.getresponse()
        if response.status != 200:
            raise VerificationError("provider_http", response.status)
        payload = response.read(2 * 1024 * 1024 + 1)
    except (OSError, HTTPException):
        raise VerificationError("provider_unavailable") from None
    finally:
        connection.close()
    if len(payload) > 2 * 1024 * 1024:
        raise VerificationError("provider_response")
    try:
        result = json.loads(payload)
    except ValueError:
        raise VerificationError("provider_response") from None
    if not isinstance(result, dict):
        raise VerificationError("provider_response")
    return result


def _wb_claims(token):
    # Unsigned claims guide routing. WB must accept the credential before permissions are recorded.
    match = re.fullmatch(r"[A-Za-z0-9_-]+\.([A-Za-z0-9_-]+)\.[A-Za-z0-9_-]+", token)
    if not match:
        raise VerificationError("credential_format")
    blob = match[1]
    try:
        claims = json.loads(base64.urlsafe_b64decode(blob + "=" * (-len(blob) % 4)))
    except (ValueError, UnicodeError):
        raise VerificationError("credential_format") from None
    if not isinstance(claims, dict):
        raise VerificationError("credential_format")
    return claims


def wb_authorization(token, *, owner_id):
    from django.conf import settings

    claims = _wb_claims(token)
    kind = claims.get("acc")
    if kind == 2 and claims.get("t") is True:
        raise VerificationError("wb_promotion_sandbox_unavailable")
    if type(kind) is not int or kind not in (1, 3, 4) or claims.get("t") is not False:
        raise VerificationError("credential_format")

    headers = {"Authorization": token, "Accept": "application/json"}
    target = claims.get("for")
    if kind == 3:
        if target != "self":
            raise VerificationError("credential_format")
        if not settings.LOCAL_STAGE and str(owner_id) != settings.WB_PERSONAL_OWNER_ID:
            raise VerificationError("wb_personal_owner_only")
        return claims, headers
    if kind == 4:
        if not settings.WB_SERVICE_ID or not settings.WB_SERVICE_SECRET:
            raise VerificationError("wb_service_unconfigured")
        if target != f"asid:{settings.WB_SERVICE_ID}":
            raise VerificationError("wb_service_mismatch")
    elif "for" in claims:
        raise VerificationError("credential_format")
    if settings.WB_SERVICE_SECRET:
        headers["X-Client-Secret"] = settings.WB_SERVICE_SECRET
    return claims, headers


def verify_wb(token, *, owner_id):
    claims, headers = wb_authorization(token, owner_id=owner_id)
    _request("common-api.wildberries.ru", "GET", "/api/v1/seller-info", headers)
    seller = claims.get("sid")
    bits = claims.get("s")
    if not isinstance(seller, (str, int)) or type(bits) is not int or not 0 <= bits < 2 ** 63:
        raise VerificationError("provider_response")
    if not bits & (1 << 6):
        return VerifiedAccess(str(seller), write_state="unknown")
    # Check the protected promotion surface before recording the permission.
    try:
        _request("advert-api.wildberries.ru", "GET", "/api/advert/v3/adverts?limit=1", headers)
    except VerificationError as error:
        if error.status in (401, 402, 403, 429):
            return VerifiedAccess(str(seller), write_state="unknown")
        raise
    if bits & (1 << 30):
        return VerifiedAccess(str(seller), (WB_CAMPAIGN_LIST,), write_state="read_only")
    return VerifiedAccess(str(seller), (WB_CAMPAIGN_LIST,), (WB_CAMPAIGN_BID,), "verified")


def verify_ozon_seller(client_id, secret):
    response = _request(
        "api-seller.ozon.ru", "POST", "/v1/roles",
        {"Client-Id": client_id, "Api-Key": secret, "Accept": "application/json"}, {},
    )
    roles = response.get("roles", response.get("result"))
    if not isinstance(roles, list) or not roles:
        raise VerificationError("provider_response")
    methods = {
        path
        for role in roles
        if isinstance(role, dict) and isinstance(role.get("methods"), list)
        for path in role["methods"]
        if isinstance(path, str)
    }
    reads = (OZON_FBS,) if "/v4/posting/fbs/list" in methods else ()
    # Seller profile write operations are outside the current operation catalog.
    return VerifiedAccess(client_id, reads)


PERFORMANCE_HOST = "api-performance.ozon.ru"


def ozon_performance_token(client_id, secret):
    response = _request(
        PERFORMANCE_HOST, "POST", "/api/client/token",
        {"Accept": "application/json"},
        {"client_id": client_id, "client_secret": secret, "grant_type": "client_credentials"},
    )
    token = response.get("access_token")
    if not isinstance(token, str) or not token:
        raise VerificationError("provider_response")
    return token


def ozon_performance_campaigns(token):
    return _request(
        PERFORMANCE_HOST, "GET", "/api/client/campaign",
        {"Authorization": f"Bearer {token}", "Accept": "application/json"},
    )


def verify_ozon_performance(client_id, secret):
    ozon_performance_campaigns(ozon_performance_token(client_id, secret))
    # Listing campaigns does not establish a permission to edit a campaign.
    return VerifiedAccess(client_id, (OZON_CAMPAIGNS,))


def discover(provider, credentials, *, owner_id):
    if provider == Provider.WB:
        return verify_wb(credentials["secret"], owner_id=owner_id)
    if provider == Provider.OZON_SELLER:
        return verify_ozon_seller(credentials["client_id"], credentials["secret"])
    if provider == Provider.OZON_PERFORMANCE:
        return verify_ozon_performance(credentials["client_id"], credentials["secret"])
    raise VerificationError("credential_format")
