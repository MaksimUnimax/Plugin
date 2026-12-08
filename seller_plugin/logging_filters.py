"""Remove one-time account links from Django request and development logs."""

import logging
import re


_ACCOUNT_LINK = re.compile(r"(/register/confirm/|/password/reset/)[^\s?]+")


class RedactAccountLinks(logging.Filter):
    def filter(self, record):
        message = record.getMessage()
        cleaned = _ACCOUNT_LINK.sub(r"\1[redacted]", message)
        if cleaned != message:
            record.msg = cleaned
            record.args = ()
        return True
