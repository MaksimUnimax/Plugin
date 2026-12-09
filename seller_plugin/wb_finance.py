"""Read one bounded page of WB's daily sales report."""

from datetime import date, datetime, timedelta, timezone
from http.client import HTTPException, HTTPSConnection
import json
import re

from .market_access import VerificationError


MOSCOW = timezone(timedelta(hours=3))
HOST = "finance-api.wildberries.ru"
PATH = "/api/finance/v1/sales-reports/detailed"
MAX_PAGE = 1000
MAX_RESPONSE = 1024 * 1024
MAX_ID = 2**63 - 1
FIELDS = ("rrdId", "reportId", "rrDate", "currency", "docTypeName", "sellerOperName", "quantity", "forPay")
AMOUNT = re.compile(r"-?[0-9]{1,22}(?:\.[0-9]{1,12})?")


def latest_reporting_day():
    return datetime.now(MOSCOW).date() - timedelta(days=1)


def parse_cursor(cursor):
    if not isinstance(cursor, str) or (cursor and not re.fullmatch(r"[1-9][0-9]{0,18}", cursor)):
        raise ValueError("Invalid WB report cursor")
    result = int(cursor or "0")
    if result > MAX_ID:
        raise ValueError("Invalid WB report cursor")
    return result


def _row_id(value):
    if type(value) is not int or not 1 <= value <= MAX_ID:
        raise VerificationError("provider_response")
    return value


def read_page(token, day, limit, cursor):
    stamp = day.isoformat()
    body = {"dateFrom": stamp, "dateTo": stamp, "period": "daily", "limit": limit,
            "rrdId": cursor, "fields": FIELDS}
    headers = {"Authorization": token, "Content-Type": "application/json", "Accept": "application/json"}
    connection = HTTPSConnection(HOST, timeout=25)
    try:
        connection.request("POST", PATH, body=json.dumps(body), headers=headers)
        response = connection.getresponse()
        if response.status == 204:
            return {"rows": [], "next_cursor": None}
        if response.status != 200:
            raise VerificationError("provider_http", response.status)
        raw = response.read(MAX_RESPONSE + 1)
    except (OSError, HTTPException):
        raise VerificationError("provider_unavailable") from None
    finally:
        connection.close()
    if len(raw) > MAX_RESPONSE:
        raise VerificationError("provider_response")
    try:
        rows = json.loads(raw)
    except (ValueError, RecursionError):
        raise VerificationError("provider_response") from None
    if not isinstance(rows, list) or not 1 <= len(rows) <= limit:
        raise VerificationError("provider_response")

    result = []
    for row in rows:
        if not isinstance(row, dict):
            raise VerificationError("provider_response")
        identifier = _row_id(row.get("rrdId"))
        if identifier <= cursor:
            raise VerificationError("provider_response")
        cursor = identifier
        currency = row.get("currency")
        amount = row.get("forPay")
        strings = (row.get("rrDate"), row.get("docTypeName"), row.get("sellerOperName"))
        quantity = row.get("quantity")
        if (not isinstance(currency, str) or not re.fullmatch("[A-Z]{3}", currency)
                or not isinstance(amount, str) or not AMOUNT.fullmatch(amount)
                or not all(isinstance(value, str) and len(value) <= 200 for value in strings)
                or type(quantity) is not int or abs(quantity) > MAX_ID):
            raise VerificationError("provider_response")
        try:
            report_day = date.fromisoformat(strings[0])
        except ValueError:
            raise VerificationError("provider_response") from None
        if report_day.isoformat() != strings[0]:
            raise VerificationError("provider_response")
        result.append({
            "row_id": str(identifier), "report_id": str(_row_id(row.get("reportId"))),
            "report_date": strings[0], "currency": currency, "document_type": strings[1],
            "operation": strings[2], "quantity": quantity, "for_pay": amount,
        })
    return {"rows": result, "next_cursor": str(cursor)}
