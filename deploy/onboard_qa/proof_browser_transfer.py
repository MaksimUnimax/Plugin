"""Verify a real QA link transfer and its independent SHA-256 check in Chromium."""
from datetime import datetime, timezone
from functools import partial
from hashlib import sha256
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import urlencode, urlsplit
import json
import os
import sys
import tempfile

from playwright.sync_api import Error, sync_playwright

INSTALL = Path("/opt/sellrum-onboard-qa")
sys.path.insert(0, str(INSTALL / "private"))
import issue_qa_link
from issue_qa_link import operator_token, request, REALM
sys.path.insert(0, str(INSTALL))
from fresh_browser_transfer import AUTH_PATH, Handler, issue, QA_ORIGIN, RUNTIME, ticket_path, TRANSFER_PATH


PROBE = "sellrum-onboard-probe"
READY = "SHA-256 совпал. Ссылка готова к однократному открытию."
DENIED = "SHA-256 или адрес не совпал. Переход заблокирован."
GONE = "Приглашение уже использовано, истекло или указано неверно."


def exercise(working, spool, origin, public):
    admin = "/admin/realms/" + REALM
    auth = operator_token()
    users = request(admin + "/users?" + urlencode({"username": PROBE, "exact": "true"}), token=auth)
    assert len(users) == 1 and users[0]["username"] == PROBE
    probe = users[0]["id"]
    issue_qa_link.OWNER = PROBE

    def sessions():
        return {row["id"] for row in request(admin + f"/users/{probe}/sessions", token=auth)}

    before = sessions()

    def stage(name):
        source = working / name
        source.write_bytes(issue_qa_link.owner_link().encode("ascii"))
        source.chmod(0o600)
        digest = sha256(source.read_bytes()).hexdigest()
        ticket = issue(spool, source, digest)
        return ticket, digest

    good, expected = stage("proof-open.url")
    bad, _ = stage("proof-sha.url")
    mutated = ticket_path(spool, bad)
    invalid = json.loads(mutated.read_bytes())
    invalid["sha256"] = ("0" if invalid["sha256"][0] != "0" else "1") + invalid["sha256"][1:]
    mutated.write_text(json.dumps(invalid))
    hits = []

    def observe(response):
        if urlsplit(response.url).path == AUTH_PATH:
            hits.append((response.status, sha256(response.request.url.encode("ascii")).hexdigest()))

    def tab(browser):
        context = browser.new_context()
        allowed = {urlsplit(origin).netloc, urlsplit(QA_ORIGIN).netloc}
        context.route("**/*", lambda route:
                      route.continue_() if urlsplit(route.request.url).netloc in allowed else route.abort())
        page = context.new_page()
        page.on("response", observe)
        return context, page

    try:
        with sync_playwright() as pw:
            chromium = pw.chromium.launch(headless=True)
            bad_ctx, bad_page = tab(chromium)
            bad_page.goto(origin + TRANSFER_PATH + "#" + bad, wait_until="domcontentloaded", timeout=10000)
            bad_page.get_by_text(DENIED, exact=True).wait_for(timeout=7000)
            assert bad_page.get_by_role("button").is_disabled() and not hits
            bad_ctx.close()
            print("digest_mismatch=blocked action_requests=0", flush=True)

            good_ctx, good_page = tab(chromium)
            response = good_page.goto(origin + TRANSFER_PATH + "#" + good, wait_until="domcontentloaded",timeout=10000)
            assert response.status == 200 and "no-store" in response.headers["cache-control"]
            good_page.get_by_text(READY, exact=True).wait_for(timeout=7000)
            assert good_page.url == origin + TRANSFER_PATH and not hits
            print("chrome_digest=match action_requests_before_click=0", flush=True)
            with good_page.expect_response(lambda event: urlsplit(event.url).path == AUTH_PATH, timeout=10000) as ev:
                good_page.get_by_role("button").click()
            assert ev.value.status == 302
            good_page.wait_for_url("**/account/**", timeout=10000, wait_until="domcontentloaded")
            assert hits == [(302, expected)]
            good_ctx.close()
            added = sessions() - before
            assert len(added) == 1 and before <= sessions()
            request(admin + "/sessions/" + added.pop(), token=auth, method="DELETE")
            assert sessions() == before
            print("action_status=302 request_sha256=source_sha256 qa_session_created=1", flush=True)

            replay_ctx, replay_page = tab(chromium)
            replay_page.goto(origin + TRANSFER_PATH + "#" + good, wait_until="domcontentloaded", timeout=10000)
            replay_page.get_by_text(GONE, exact=True).wait_for(timeout=7000)
            assert replay_page.get_by_role("button").is_disabled() and hits == [(302, expected)]
            replay_ctx.close()
            chromium.close()
            print("second_claim=blocked action_requests_total=1", flush=True)
    except Error:
        raise RuntimeError("Chromium transfer probe failed before it collected all assertions") from None
    print("PASS " + ("QA HTTPS" if public else "isolated loopback"), flush=True)


if __name__ == "__main__":
    public = "--public" in sys.argv
    print("ONBOARD-03-FRESH-TRANSFER", datetime.now(timezone.utc).isoformat(timespec="seconds"), flush=True)
    with tempfile.TemporaryDirectory(prefix="sellrum-transfer-proof-") as folder:
        working = Path(folder)
        if public:
            exercise(working, RUNTIME, QA_ORIGIN, True)
        else:
            http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            origin = "http://127.0.0.1:" + str(http.server_port)
            http.RequestHandlerClass = partial(Handler, root=working, origin=origin)
            thread = Thread(target=http.serve_forever, daemon=True)
            thread.start()
            try:
                exercise(working, working, origin, False)
            finally:
                http.shutdown()
                http.server_close()
                thread.join()
