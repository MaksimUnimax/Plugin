"""Redact account links and workspace queries in Django request logs."""

import logging
import re


_ORIGINAL_PATH = re.compile(r"(/files/)[0-9a-fA-F-]{36}/[^\s\"]+")
_ACCOUNT_LINK = re.compile(r"(/register/confirm/|/password/reset/)[^\s?]+")
_STAGE_QUERY = re.compile(r"(/chat/connect/return/)\?[^\s\"]+")
_WORKSPACE_QUERY = re.compile(r"(/workspace/)\?[^\s\"]+")
_DIRECT_QUERY = re.compile(r"(/oauth/authorize/|/login/)\?[^\s\"]+")


class RedactAccountLinks(logging.Filter):
    def filter(self, record):
        message = record.getMessage()
        cleaned = _ACCOUNT_LINK.sub(r"\1[redacted]", message)
        cleaned = _ORIGINAL_PATH.sub(r"\1[redacted]", cleaned)
        cleaned = _STAGE_QUERY.sub(r"\1?[redacted]", cleaned)
        cleaned = _WORKSPACE_QUERY.sub(r"\1?[redacted]", cleaned)
        cleaned = _DIRECT_QUERY.sub(r"\1?[redacted]", cleaned)
        if cleaned != message:
            record.msg = cleaned
            record.args = ()
        return True
