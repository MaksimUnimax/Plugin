#!/usr/bin/env python3
"""Issue a private one-use login link for the isolated Sellrum QA owner."""

from base64 import urlsafe_b64encode
from hashlib import sha256
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener
import json
import secrets

PRIVATE = Path("/opt/sellrum-onboard-qa/private")
REALM = "sellrum-dcr-qa"
OPERATOR = "sellrum-qa-operator"
LOCAL = "http://127.0.0.1:18493/issuer-onboard-qa"
PUBLIC = "https://mcp-stage.78-17-68-165.sslip.io/issuer-onboard-qa"
REALM_PATH = f"/realms/{REALM}"
OWNER = "sellrum-onboard-owner"
LINK_LIFETIME_SECONDS = 900


def request(path, *, payload=None, form=False, token=None, method=None):
    headers = {}
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded" if form else "application/json"
        data = (urlencode(payload) if form else json.dumps(payload)).encode()
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    opener = build_opener(ProxyHandler({}))
    try:
        with opener.open(Request(LOCAL + path, data=data, headers=headers, method=method), timeout=8) as response:
            body = response.read()
            return json.loads(body) if body else None
    except HTTPError as error:
        raise RuntimeError(f"QA issuer returned HTTP {error.code} for {method or ('POST' if payload else 'GET')} {path}") from None


def operator_token():
    secret = (PRIVATE / "passwordless-operator-secret").read_text().strip()
    return request("/realms/master/protocol/openid-connect/token", payload={
        "grant_type": "client_credentials",
        "client_id": OPERATOR,
        "client_secret": secret,
    }, form=True)["access_token"]


def owner_link():
    verifier = secrets.token_urlsafe(48)
    challenge = urlsafe_b64encode(sha256(verifier.encode()).digest()).decode().rstrip("=")
    link = request(REALM_PATH + "/magic-link", token=operator_token(), payload={
        "username": OWNER,
        "client_id": "account-console",
        "redirect_uri": PUBLIC + REALM_PATH + "/account/",
        "expiration_seconds": LINK_LIFETIME_SECONDS,
        "reusable": False,
        "code_challenge": challenge,
    })["link"]
    if not link.startswith(PUBLIC + REALM_PATH + "/login-actions/action-token?"):
        raise RuntimeError("QA issuer returned an unexpected login URL")
    return link


if __name__ == "__main__":
    print(owner_link())
