"""Read-only Ozon Seller API operations for FBS postings."""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from http.client import HTTPSConnection, HTTPException
import json
from zoneinfo import ZoneInfo


_HOST = "api-seller.ozon.ru"
_LIST_PATH = "/v4/posting/fbs/list"
_DETAIL_PATH = "/v3/posting/fbs/get"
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
        payload = {
            "dir": "ASC",
            "filter": {
                "since": since.isoformat(timespec="seconds").replace("+00:00", "Z"),
                "to": to.isoformat(timespec="seconds").replace("+00:00", "Z"),
            },
            "limit": _PAGE_SIZE,
            "cursor": "",
        }
        postings: dict[str, FbsPosting] = {}
        consumed_cursors = {""}
        while True:
            body = self._post(_LIST_PATH, payload)
            rows = body.get("postings")
            has_next = body.get("has_next")
            if not isinstance(rows, list) or not isinstance(has_next, bool):
                raise SellerAPIError("Ozon Seller returned an invalid FBS page")
            for row in rows:
                posting = _decode_posting(row)
                if posting.posting_number in postings:
                    raise SellerAPIError("Ozon Seller repeated an FBS posting")
                postings[posting.posting_number] = posting
            if not has_next:
                return list(postings.values())

            cursor = body.get("cursor")
            if not isinstance(cursor, str) or cursor in consumed_cursors:
                raise SellerAPIError("Ozon Seller returned a missing or repeated FBS cursor")
            consumed_cursors.add(cursor)
            payload["cursor"] = cursor

    def get_fbs_posting(self, posting_number: str) -> FbsPosting:
        """Read one FBS posting independently of the list response."""
        body = self._post(_DETAIL_PATH, {"posting_number": posting_number})
        posting = _decode_posting(body.get("result"))
        if posting.posting_number != posting_number:
            raise SellerAPIError("Ozon Seller returned a different FBS posting")
        return posting


def _decode_posting(value: object) -> FbsPosting:
    if isinstance(value, dict):
        number = value.get("posting_number")
        status = value.get("status")
        if isinstance(number, str) and number and isinstance(status, str) and status:
            return FbsPosting(number, status)
    raise SellerAPIError("Ozon Seller returned an FBS posting without an ID or status")
