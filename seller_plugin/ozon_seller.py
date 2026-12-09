"""Read-only Ozon Seller API operations."""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from http.client import HTTPSConnection, HTTPException
import json
import re
from zoneinfo import ZoneInfo


_HOST = "api-seller.ozon.ru"
_LIST_PATH = "/v4/posting/fbs/list"
_DETAIL_PATH = "/v3/posting/fbs/get"
FINANCE_ACCRUAL_DAY_PATH = "/v1/finance/accrual/by-day"
_PAGE_SIZE = 100
_MAX_RESPONSE_BYTES = 8 * 1024 * 1024


class SellerAPIError(RuntimeError):
    """A provider or contract error safe to propagate without provider data."""

    def __init__(self, message: str, *, status: int | None = None):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class FbsPosting:
    posting_number: str
    status: str


@dataclass(frozen=True)
class FinanceAccrual:
    accrual_id: str
    date: str
    category: str
    amount: str
    currency: str


class OzonSellerClient:
    def __init__(self, client_id: str, api_key: str, *, timeout: float = 15):
        if not client_id or not api_key:
            raise ValueError("Ozon Seller credentials are required")
        self._headers = {
            "Client-Id": client_id,
            "Api-Key": api_key,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        self._timeout = timeout

    def _post(self, path: str, payload: dict) -> dict:
        connection = HTTPSConnection(_HOST, timeout=self._timeout)
        try:
            connection.request("POST", path, json.dumps(payload), self._headers)
            response = connection.getresponse()
            if response.status != 200:
                raise SellerAPIError(
                    f"Ozon Seller returned HTTP {response.status}", status=response.status
                )
            data = response.read(_MAX_RESPONSE_BYTES + 1)
        except (OSError, HTTPException):
            raise SellerAPIError("Could not read the Ozon Seller response") from None
        finally:
            connection.close()

        if len(data) > _MAX_RESPONSE_BYTES:
            raise SellerAPIError("Ozon Seller response exceeded the size limit")
        try:
            body = json.loads(data)
        except (ValueError, UnicodeError):
            raise SellerAPIError("Ozon Seller returned invalid JSON") from None
        if not isinstance(body, dict):
            raise SellerAPIError("Ozon Seller returned an unexpected response")
        return body

    def list_fbs_postings(self, day: date, zone: ZoneInfo) -> list[FbsPosting]:
        """Read all postings selected by Ozon's list date filter for a local day."""
        day_start = datetime.combine(day, time.min, tzinfo=zone)
        day_end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone)
        since = day_start.astimezone(timezone.utc)
        to = day_end.astimezone(timezone.utc) - timedelta(seconds=1)
        postings: dict[str, FbsPosting] = {}
        cursor = ""
        consumed_cursors = {cursor}
        while True:
            rows, next_cursor = self.list_fbs_page(since, to, _PAGE_SIZE, cursor)
            for posting in rows:
                if posting.posting_number in postings:
                    raise SellerAPIError("Ozon Seller repeated an FBS posting")
                postings[posting.posting_number] = posting
            if next_cursor is None:
                return list(postings.values())
            if next_cursor in consumed_cursors:
                raise SellerAPIError("Ozon Seller returned a repeated FBS cursor")
            consumed_cursors.add(next_cursor)
            cursor = next_cursor

    def list_fbs_page(
        self, since: datetime, to: datetime, limit: int, cursor: str = "",
    ) -> tuple[list[FbsPosting], str | None]:
        """Read one page from the official list and validate its continuation."""
        body = self._post(_LIST_PATH, {
            "dir": "ASC",
            "filter": {
                "since": since.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
                "to": to.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
            },
            "limit": limit,
            "cursor": cursor,
        })
        rows, has_next = body.get("postings"), body.get("has_next")
        if not isinstance(rows, list) or not isinstance(has_next, bool):
            raise SellerAPIError("Ozon Seller returned an invalid FBS page")
        postings = [_decode_posting(row) for row in rows]
        if not has_next:
            return postings, None
        next_cursor = body.get("cursor")
        if not isinstance(next_cursor, str) or not next_cursor or next_cursor == cursor:
            raise SellerAPIError("Ozon Seller returned a missing or repeated FBS cursor")
        return postings, next_cursor

    def get_fbs_posting(self, posting_number: str) -> FbsPosting:
        """Read one FBS posting independently of the list response."""
        body = self._post(_DETAIL_PATH, {"posting_number": posting_number})
        posting = _decode_posting(body.get("result"))
        if posting.posting_number != posting_number:
            raise SellerAPIError("Ozon Seller returned a different FBS posting")
        return posting

    def list_finance_accruals_page(
        self, day: date, cursor: str = "",
    ) -> tuple[list[FinanceAccrual], str | None]:
        """Read one page of accruals for an Ozon reporting date."""
        body = self._post(FINANCE_ACCRUAL_DAY_PATH, {"date": day.isoformat(), "last_id": cursor})
        rows, next_cursor = body.get("accruals"), body.get("last_id")
        if not isinstance(rows, list) or not isinstance(next_cursor, str):
            raise SellerAPIError("Ozon Seller returned an invalid accrual page")
        if next_cursor and (next_cursor == cursor or len(next_cursor) > 2048 or not next_cursor.isprintable()):
            raise SellerAPIError("Ozon Seller returned an invalid accrual cursor")
        return [_decode_accrual(row) for row in rows], next_cursor or None


def _decode_accrual(value: object) -> FinanceAccrual:
    if isinstance(value, dict):
        identifier = value.get("accrual_id")
        day, category = value.get("date"), value.get("accrued_category")
        total = value.get("total_amount")
        if (type(identifier) in (int, str) and identifier and isinstance(day, str)
                and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day)
                and isinstance(category, str) and category and isinstance(total, dict)):
            amount, currency = total.get("amount"), total.get("currency")
            if (isinstance(amount, str) and re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?", amount)
                    and isinstance(currency, str) and re.fullmatch(r"[A-Z]{3}", currency)):
                return FinanceAccrual(str(identifier), day, category, amount, currency)
    raise SellerAPIError("Ozon Seller returned an accrual without its required fields")


def _decode_posting(value: object) -> FbsPosting:
    if isinstance(value, dict):
        number = value.get("posting_number")
        status = value.get("status")
        if isinstance(number, str) and number and isinstance(status, str) and status:
            return FbsPosting(number, status)
    raise SellerAPIError("Ozon Seller returned an FBS posting without an ID or status")
