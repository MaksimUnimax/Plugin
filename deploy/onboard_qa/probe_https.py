from base64 import urlsafe_b64encode
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from urllib.request import Request, HTTPRedirectHandler, HTTPCookieProcessor, ProxyHandler, build_opener
import json
import re
import secrets

ROOT = Path("/opt/sellrum-onboard-qa/private")
ORIGIN = "https://mcp-stage.78-17-68-165.sslip.io"
REALM_PATH = "/issuer-onboard-qa/realms/sellrum-dcr-qa"
ISSUER = ORIGIN + REALM_PATH
RESOURCE = ORIGIN + "/mcp-onboard-qa"
CALLBACK = "https://chatgpt.com/connector_platform_oauth_redirect"
EXPECTED_SUBJECTS = frozenset(json.loads((ROOT / "subjects.json").read_text()))
CREDENTIALS = json.loads((ROOT / "probe-login.json").read_text())


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Forms(HTMLParser):
    def __init__(self, source):
        super().__init__()
        self.forms = []
        self.current = None
        self.feed(source)

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "form":
            self.current = (values, {})
            self.forms.append(self.current)
        if tag in ("input", "button") and self.current is not None and values.get("name"):
            self.current[1][values["name"]] = values.get("value", "")

    def handle_endtag(self, tag):
        if tag == "form":
            self.current = None


def request(opener, address, payload=None, form=False, headers=None):
    given = dict(headers or {})
    data = None
    if payload is not None:
        given["Content-Type"] = "application/x-www-form-urlencoded" if form else "application/json"
        data = (urlencode(payload) if form else json.dumps(payload)).encode()
    try:
        with opener.open(Request(address, data=data, headers=given), timeout=8) as result:
            return result.status, result.read(700000).decode(), result.headers
    except HTTPError as exc:
        return exc.code, exc.read(700000).decode(), exc.headers


def issuer_form(opener, page, purpose):
    if purpose == "login":
        proof = next(((a, f) for a, f in Forms(page).forms if a.get("id") == "kc-form-login"), None)
        fields = CREDENTIALS
        path = REALM_PATH + "/login-actions/authenticate"
    else:
        proof = next(((a, f) for a, f in Forms(page).forms if {"code", "accept"}.issubset(f)), None)
        fields = {"code": proof[1]["code"], "accept": proof[1]["accept"]} if proof else {}
        path = REALM_PATH + "/login-actions/consent"
    if proof is None:
        raise RuntimeError(purpose + " form missing")
    action = urljoin(ISSUER + "/", proof[0]["action"])
    address = urlsplit(action)
    if address.scheme != "https" or address.netloc != urlsplit(ORIGIN).netloc or address.path != path:
        raise RuntimeError(purpose + " form action outside QA realm")
    return request(opener, action, fields, form=True)


def follow_issuer(opener, status, body, headers):
    for _ in range(5):
        address = urljoin(ISSUER + "/", headers.get("Location") or "")
        if status not in (302, 303) or not address.startswith(ISSUER + "/"):
            break
        status, body, headers = request(opener, address)
    return status, body, headers


def oauth_login(report, metadata, method, negative_check=False):
    opener = build_opener(ProxyHandler({}), HTTPCookieProcessor(), NoRedirect)
    dcr_data = {
        "client_name": "Sellrum QA external HTTPS probe",
        "redirect_uris": [CALLBACK],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": method,
        "scope": "hub.read",
    }
    registration = metadata["registration_endpoint"]
    if negative_check:
        bad_status, _, _ = request(opener, registration, {**dcr_data, "redirect_uris": ["https://example.org/sellrum-qa-check"]})
        report["untrusted_callback_http"] = bad_status
        if bad_status != 403:
            raise RuntimeError("registration did not reject the untrusted callback")
    status, body, _ = request(opener, registration, dcr_data)
    report["dcr_http"] = status
    if status != 201:
        report["dcr_error"] = json.loads(body).get("error") if body.startswith("{") else "non-json"
        raise RuntimeError("dynamic registration failed")
    client = json.loads(body)
    if client.get("redirect_uris") != [CALLBACK] or client["token_endpoint_auth_method"] != method:
        raise RuntimeError("registration changed callback or client authentication method")
    verifier = secrets.token_urlsafe(48)
    challenge = urlsafe_b64encode(sha256(verifier.encode()).digest()).decode().rstrip("=")
    state = secrets.token_urlsafe(30)
    args = {
        "client_id": client["client_id"], "redirect_uri": CALLBACK, "response_type": "code",
        "scope": "openid hub.read", "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
    }
    status, body, _ = request(opener, metadata["authorization_endpoint"] + "?" + urlencode(args))
    report["authorization_http"] = status
    if status != 200:
        raise RuntimeError("authorization form unavailable")
    status, body, headers = issuer_form(opener, body, "login")
    status, body, headers = follow_issuer(opener, status, body, headers)
    report["consent_form_http"] = status
    if status != 200:
        raise RuntimeError("test login did not reach consent")
    status, _, headers = issuer_form(opener, body, "consent")
    addr = urlsplit(headers.get("Location") or "")
    cb = urlsplit(CALLBACK)
    data = parse_qs(addr.query)
    report["callback_verified"] = status in (302, 303) and (addr.scheme, addr.netloc, addr.path) == (cb.scheme, cb.netloc, cb.path) and data.get("state") == [state] and bool(data.get("code"))
    if not report["callback_verified"]:
        raise RuntimeError("authorization redirect mismatch")
    auth = {"client_id": client["client_id"]}
    if method == "client_secret_post":
        auth["client_secret"] = client["client_secret"]
    status, body, _ = request(opener, metadata["token_endpoint"], {**auth, "grant_type": "authorization_code",
                              "code": data["code"][0], "redirect_uri": CALLBACK, "code_verifier": verifier}, form=True)
    report["token_http"] = status
    if status != 200:
        raise RuntimeError("code exchange failed")
    token = json.loads(body)
    status, body, _ = request(opener, metadata["userinfo_endpoint"], headers={"Authorization": "Bearer " + token["access_token"]})
    report["userinfo_http"] = status
    if status != 200 or json.loads(body).get("sub") not in EXPECTED_SUBJECTS:
        raise RuntimeError("access token did not identify the QA account")
    status, rotated, _ = request(opener, metadata["token_endpoint"], {**auth, "grant_type": "refresh_token",
                                 "refresh_token": token["refresh_token"]}, form=True)
    report["refresh_http"] = status
    if status != 200:
        raise RuntimeError("refresh failed")
    return opener, json.loads(rotated)["access_token"]


def mcp_call(opener, access_token, report, check_issuer=False):
    headers = {"Authorization": "Bearer " + access_token, "Accept": "application/json, text/event-stream"}
    status, body, response_headers = request(opener, RESOURCE, {
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                   "clientInfo": {"name": "sellrum-onboarding-https-probe", "version": "1.0"}},
    }, headers=headers)
    report["initialize_http"] = status
    if status != 200:
        raise RuntimeError("MCP did not accept the QA access token")
    capabilities = json.loads(body)["result"]
    headers["MCP-Protocol-Version"] = capabilities["protocolVersion"]
    if response_headers.get("Mcp-Session-Id"):
        headers["Mcp-Session-Id"] = response_headers["Mcp-Session-Id"]
    status, _, _ = request(opener, RESOURCE, {"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=headers)
    if status not in (200, 202, 204):
        raise RuntimeError("initialize notification failed")
    status, body, _ = request(opener, RESOURCE, {"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}, headers=headers)
    report["tools_list_http"] = status
    if status != 200:
        raise RuntimeError("tool list failed")
    tools = json.loads(body)["result"]["tools"]
    if not any(tool["name"] == "sellrum_onboarding_check" and tool.get("annotations", {}).get("readOnlyHint") for tool in tools):
        raise RuntimeError("read-only onboarding tool is missing")
    status, body, _ = request(opener, RESOURCE, {"jsonrpc":"2.0","id":3,"method":"tools/call",
                           "params":{"name":"sellrum_onboarding_check","arguments":{}}}, headers=headers)
    report["mcp_call_http"] = status
    if status != 200:
        raise RuntimeError("tool call failed")
    result = json.loads(body)["result"]
    payload = result.get("structuredContent", {})
    request_id = payload.get("request_id", "")
    if result.get("isError") or payload.get("status") != "connected" or not re.fullmatch("[a-f0-9]{32}", request_id):
        raise RuntimeError("tool did not confirm connection with a request ID")
    report["request_id"] = request_id
    if check_issuer:
        status, _, _ = request(opener, ORIGIN + "/mcp", {"jsonrpc":"2.0","id":4,"method":"tools/list","params":{}}, headers=headers)
        report["existing_mcp_rejected_qa_token_http"] = status
        if status != 401:
            raise RuntimeError("existing Stage did not reject test realm bearer")
    report["status"] = "PASS"


clock = datetime.now(timezone(timedelta(hours=5))).isoformat(timespec="seconds")
results = {"test": "ONBOARD-03-QA-HTTPS", "resource": RESOURCE, "time_utc_plus_5": clock, "clients": {}}
try:
    opener = build_opener(ProxyHandler({}), NoRedirect)
    status, body, _ = request(opener, ORIGIN + "/.well-known/oauth-authorization-server" + REALM_PATH)
    metadata = json.loads(body)
    if status != 200 or metadata.get("issuer") != ISSUER:
        raise RuntimeError("public issuer discovery failed")
    for i, method in enumerate(("none", "client_secret_post")):
        report = {}
        results["clients"][method] = report
        opener, access_token = oauth_login(report, metadata, method, negative_check=i == 0)
        mcp_call(opener, access_token, report, check_issuer=i == 0)
    results["status"] = "PASS"
except (RuntimeError, KeyError, ValueError, OSError) as exc:
    results.update(status="FAIL", error=str(exc) if isinstance(exc, (RuntimeError, KeyError)) else type(exc).__name__)
output = json.dumps(results, ensure_ascii=False)
(ROOT / "https-proof.json").write_text(output + "\n")
print(output, flush=True)
if results["status"] != "PASS":
    raise SystemExit(1)
