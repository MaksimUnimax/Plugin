"""Read-only provider discovery. Secrets never appear in provider errors."""

from dataclasses import dataclass, field
import base64
from http.client import HTTPSConnection, HTTPException
import json
import re

from .models import Provider
from .ozon_seller import FINANCE_ACCRUAL_DAY_PATH

WB_CAMPAIGN_BID = "wb.campaign_bid"
WB_CAMPAIGN_LIST = "wb.campaigns"
WB_FINANCE_REPORT = "wb.finance_report"
OZON_FBS = "ozon.fbs"
OZON_FINANCE_ACCRUALS = "ozon.finance_accruals"
OZON_CAMPAIGNS = "ozon.performance_campaigns"
OZON_PERFORMANCE_BID = "ozon.performance_bid"
READ_PROVIDER = {
    WB_CAMPAIGN_LIST: Provider.WB,
    WB_FINANCE_REPORT: Provider.WB,
    OZON_FBS: Provider.OZON_SELLER,
    OZON_FINANCE_ACCRUALS: Provider.OZON_SELLER,
    OZON_CAMPAIGNS: Provider.OZON_PERFORMANCE,
}
WRITE_PROVIDER = {
    WB_CAMPAIGN_BID: Provider.WB,
    OZON_PERFORMANCE_BID: Provider.OZON_PERFORMANCE,
}

_ACTION_NAMES = {
    WB_CAMPAIGN_BID: ("Ставка кампании WB", "WB науқанының мөлшерлемесі"),
    WB_CAMPAIGN_LIST: ("Кампании WB", "WB науқандары"),
    WB_FINANCE_REPORT: ("Отчёт реализации WB", "WB сату есебі"),
    OZON_FBS: ("Отправления FBS", "FBS жөнелтілімдері"),
    OZON_FINANCE_ACCRUALS: ("Начисления Ozon", "Ozon есептеулері"),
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
    # Only use claims after WB accepts the credential itself.
    match = re.fullmatch(r"[A-Za-z0-9_-]+\.([A-Za-z0-9_-]+)\.[A-Za-z0-9_-]+", token)
    if not match:
        raise VerificationError("credential_format")
    blob = match[1]
    try:
        claims = json.loads(base64.urlsafe_b64decode(blob + "=" * (-len(blob) % 4)))
    except (ValueError, UnicodeError):
        raise VerificationError("credential_format") from None
    if not isinstance(claims, dict) or claims.get("t") is not False:
        raise VerificationError("credential_format")
    return claims


def verify_wb(token, *, owner_stage, verify_finance=False):
    claims = _wb_claims(token)
    if claims.get("acc") != 1 and not (owner_stage and claims.get("acc") == 3):
        raise VerificationError("wb_base_required")
    headers = {"Authorization": token, "Accept": "application/json"}
    _request("common-api.wildberries.ru", "GET", "/api/v1/seller-info", headers)
    seller = claims.get("sid")
    bits = claims.get("s")
    if not isinstance(seller, (str, int)) or type(bits) is not int or not 0 <= bits < 2 ** 63:
        raise VerificationError("provider_response")
    reads = ()
    if verify_finance and bits & (1 << 13):
        from .wb_finance import latest_reporting_day, read_page
        try:
            read_page(token, latest_reporting_day(), 1, 0)
        except VerificationError as error:
            if error.status not in (401, 402, 403):
                raise
        else:
            reads = (WB_FINANCE_REPORT,)
    if not bits & (1 << 6):
        return VerifiedAccess(str(seller), reads, write_state="unknown")
    # Check the protected promotion surface before recording the permission.
    try:
        _request("advert-api.wildberries.ru", "GET", "/api/advert/v3/adverts?limit=1", headers)
    except VerificationError as error:
        if error.status in (401, 402, 403, 429):
            return VerifiedAccess(str(seller), reads, write_state="unknown")
        raise
    reads += (WB_CAMPAIGN_LIST,)
    if bits & (1 << 30):
        return VerifiedAccess(str(seller), reads, write_state="read_only")
    return VerifiedAccess(str(seller), reads, (WB_CAMPAIGN_BID,), "verified")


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
    reads = tuple(action for path, action in (
        ("/v4/posting/fbs/list", OZON_FBS),
        (FINANCE_ACCRUAL_DAY_PATH, OZON_FINANCE_ACCRUALS),
    ) if path in methods)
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


def discover(provider, credentials, *, owner_stage=False, verify_wb_finance=False):
    if provider == Provider.WB:
        return verify_wb(credentials["secret"], owner_stage=owner_stage, verify_finance=verify_wb_finance)
    if provider == Provider.OZON_SELLER:
        return verify_ozon_seller(credentials["client_id"], credentials["secret"])
    if provider == Provider.OZON_PERFORMANCE:
        return verify_ozon_performance(credentials["client_id"], credentials["secret"])
    raise VerificationError("credential_format")
