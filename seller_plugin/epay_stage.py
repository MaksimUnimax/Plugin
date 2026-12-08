"""Halyk ePay adapter with fixed TEST endpoints. No production credentials or URLs."""

from decimal import Decimal, InvalidOperation
import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from django.conf import settings


API_HOST = "test-epay-api.epayment.kz"
API = f"https://{API_HOST}"
OAUTH = "https://test-epay-oauth.epayment.kz/oauth2/token"


class EpayUnavailable(Exception):
    pass


class PaymentDeclined(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _request(url, data=None, token=None, form=False):
    headers = {"Accept": "application/json"}
    body = None
    if token:
        headers["Authorization"] = "Bearer " + token
    if data is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded" if form else "application/json"
        body = (urlencode(data) if form else json.dumps(data)).encode()
    try:
        with build_opener(NoRedirect()).open(Request(url, data=body, headers=headers), timeout=8) as response:
            reply = json.loads(response.read(256 * 1024), parse_float=Decimal)
    except (HTTPError, URLError, OSError, ValueError) as exc:
        raise EpayUnavailable from exc
    if not isinstance(reply, dict):
        raise EpayUnavailable
    return reply


def _authenticate(scope):
    auth = _request(OAUTH, data={
        "grant_type": "client_credentials", "scope": scope,
        "client_id": settings.EPAY_STAGE_CLIENT_ID, "client_secret": settings.EPAY_STAGE_CLIENT_SECRET,
        "terminal": settings.EPAY_STAGE_TERMINAL,
    }, form=True)
    token = auth.get("access_token")
    if not isinstance(token, str) or not token:
        raise EpayUnavailable
    return token


def _matching_link(reply, checkout):
    url = reply.get("invoice_url")
    if not isinstance(url, str) or len(url) > 1024 or any(ord(ch) < 33 for ch in url):
        raise EpayUnavailable
    try:
        parsed = urlsplit(url)
    except ValueError as exc:
        raise EpayUnavailable from exc
    if (parsed.scheme != "https" or parsed.netloc != API_HOST
            or not parsed.path.startswith("/redirect/invoice-link/") or not _matching_price(reply, checkout)
            or reply.get("shop_id") != settings.EPAY_STAGE_SHOP
            or str(reply.get("invoice_id")) != checkout.invoice_number
            or reply.get("status") != "ACTIVE"):
        raise EpayUnavailable
    return url


def _matching_price(reply, checkout):
    try:
        return reply.get("currency") == "KZT" and Decimal(str(reply["amount"])) == checkout.amount_kzt
    except (KeyError, InvalidOperation):
        return False


def open_form(checkout, lang):
    reply = _request(f"{API}/invoice", data={
        "shop_id": settings.EPAY_STAGE_SHOP, "invoice_id": checkout.invoice_number,
        "amount": float(checkout.amount_kzt), "currency": "KZT",
        "language": "kaz" if lang == "kk" else "rus",
        "description": "Plugin TEST", "expire_period": "1d",
    }, token=_authenticate("payment"))
    return _matching_link(reply, checkout)


def check_payment(checkout):
    reply = _request(f"{API}/check-status/payment/transaction/{checkout.invoice_number}",
                     token=_authenticate("webapi"))
    if str(reply.get("resultCode")) == "101":
        raise PaymentDeclined
    if str(reply.get("resultCode")) in {"102", "107"}:
        return None
    if str(reply.get("resultCode")) != "100":
        raise EpayUnavailable
    record = reply.get("transaction")
    if not isinstance(record, dict):
        raise EpayUnavailable
    status = record.get("statusName")
    if status in {"FAILED", "REJECT", "CANCEL", "CANCEL_OLD", "REFUND"}:
        raise PaymentDeclined
    if status != "CHARGE":
        return None
    if (not _matching_price(record, checkout)
            or record.get("terminalID") != settings.EPAY_STAGE_TERMINAL
            or str(record.get("invoiceID")) != checkout.invoice_number
            or str(record.get("reasonCode")) not in {"0", "00"}):
        raise EpayUnavailable
    operation = record.get("id")
    if not isinstance(operation, str) or not 0 < len(operation) <= 80:
        raise EpayUnavailable
    return operation
