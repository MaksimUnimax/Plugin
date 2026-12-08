"""Remove one-time account links from Django request and development logs."""

import logging
import re


_ACCOUNT_LINK = re.compile(r"(/register/confirm/|/password/reset/)[^\s?]+")
_STAGE_QUERY = re.compile(r"(/chat/connect/return/)\?[^\s\"]+")


class RedactAccountLinks(logging.Filter):
    def filter(self, record):
        message = record.getMessage()
        cleaned = _ACCOUNT_LINK.sub(r"\1[redacted]", message)
        cleaned = _STAGE_QUERY.sub(r"\1?[redacted]", cleaned)
        if cleaned != message:
            record.msg = cleaned
            record.args = ()
        return True
