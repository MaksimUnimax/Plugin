from argparse import ArgumentParser
from datetime import datetime, timezone
from http.client import HTTPConnection, HTTPSConnection
import os
from pathlib import Path
import re
import secrets
import ssl
import subprocess
import sys
import tempfile
import threading
from urllib.parse import urlencode, urlsplit
from wsgiref.simple_server import WSGIRequestHandler, make_server


def serve(mode, scratch, mcp_url, issuer):
    tls = mode != "loopback"
    root = Path(scratch)
    os.environ.update({
        "DJANGO_SETTINGS_MODULE": "seller_plugin.settings",
        "PLUGIN_DJANGO_SECRET": secrets.token_urlsafe(48),
        "PLUGIN_DB_PATH": str(root / f"{mode}.sqlite3"),
        "PLUGIN_ALLOWED_HOSTS": "127.0.0.1",
        "PLUGIN_LOOPBACK_STAGE": "0" if tls else "1",
        "PLUGIN_STAGE_LINK_ENABLED": "1" if not tls else "0",
        "PLUGIN_CHATGPT_LINK_ENABLED": "1" if mode == "https-enabled" else "0",
        "PLUGIN_STAGE_OIDC_ISSUER": issuer,
        "PLUGIN_STAGE_OIDC_CLIENT_ID": "account-console",
        "PLUGIN_STAGE_CALC_SERVICE_TOKEN": secrets.token_urlsafe(48),
        "PLUGIN_STAGE_MCP_URL": mcp_url,
        "PLUGIN_CHATGPT_MCP_URL": mcp_url,
        "PLUGIN_CUSTOMER_SIGNUP_ENABLED": "0",
    })
    from django.contrib.auth import get_user_model
    from django.core.management import call_command
    from django.core.wsgi import get_wsgi_application

    class Quiet(WSGIRequestHandler):
        def log_message(self, *_):
            pass

    with make_server("127.0.0.1", 0, None, handler_class=Quiet) as server:
        scheme = "https" if tls else "http"
        origin = f"{scheme}://127.0.0.1:{server.server_port}"
        os.environ["PLUGIN_PUBLIC_ORIGIN"] = origin
        django_application = get_wsgi_application()
        call_command("migrate", verbosity=0)
        password = secrets.token_urlsafe(30)
        get_user_model().objects.create_user("cabinet-test", password=password)

        def application(environ, start_response):
            environ["wsgi.url_scheme"] = scheme
            return django_application(environ, start_response)

        server.set_app(application)
        if tls:
            listener = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            listener.load_cert_chain(root / "certificate.pem", root / "key.pem")
            server.socket = listener.wrap_socket(server.socket, server_side=True)
            context = ssl.create_default_context(cafile=str(root / "certificate.pem"))

        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        cookies = {}

        def request(method, path, data=None):
            conn = (HTTPSConnection("127.0.0.1", server.server_port, context=context, timeout=5) if tls
                    else HTTPConnection("127.0.0.1", server.server_port, timeout=5))
            headers = {"Cookie": "; ".join(f"{key}={value}" for key, value in cookies.items())}
            if data is not None:
                headers.update({"Content-Type": "application/x-www-form-urlencoded", "Origin": origin})
            try:
                conn.request(method, path, urlencode(data) if data is not None else None, headers)
                response = conn.getresponse()
                for key, value in response.getheaders():
                    if key.lower() == "set-cookie":
                        name, val = value.split(";", 1)[0].split("=", 1)
                        cookies[name] = val
                return response.status, response.read().decode(), dict(response.getheaders())
            finally:
                conn.close()

        try:
            status, _, headers = request("GET", "/chat/connect/")
            print(mode, "anonymous", status, urlsplit(headers.get("Location", "")).path or "-", flush=True)
            assert status == (404 if mode == "https-disabled" else 302)
            if status == 302:
                assert urlsplit(headers["Location"]).path == "/login/"
            code, page, _ = request("GET", "/login/")
            assert code == 200
            csrf = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page)[1]
            code, _, _ = request("POST", "/login/", {
                "username": "cabinet-test", "password": password, "csrfmiddlewaretoken": csrf,
            })
            assert code == 302 and "sessionid" in cookies
            code, page, _ = request("GET", "/")
            assert code == 200
            assert ('href="/chat/connect/"' in page) == (mode != "https-disabled")
            print(mode, "cabinet-link", "absent" if mode == "https-disabled" else "present", flush=True)

            expectations = {"ru": "Подключение ChatGPT", "kk": "ChatGPT қосылымы"}
            for language, title in expectations.items():
                code, page, headers = request("GET", f"/chat/connect/?lang={language}")
                print(mode, "authenticated", language, code, flush=True)
                assert code == (404 if mode == "https-disabled" else 200)
                if code == 200:
                    assert f'<html lang="{language}">' in page and title in page and mcp_url in page
                    assert 'id="copy-mcp-address"' in page and "https://chatgpt.com/plugins" in page
                    assert "no-store" in headers["Cache-Control"]
                    if mode == "https-enabled":
                        assert "<dd>Sellrum</dd>" in page and "<dd>OAuth</dd>" in page
                        assert 'id="stage-store-scope"' not in page
                        guide = re.search(r'<ol id="sellrum-onboarding-steps">(.+?)</ol>', page, re.DOTALL)
                        assert guide, f"Missing Sellrum onboarding guide in {language}"
                        assert guide[1].count("<li>") == 4
                        expected = {
                            "ru": ("Добавить пользовательский MCP-сервер", "OAuth", "Выберите магазины", "новый обычный чат"),
                            "kk": ("Пайдаланушы MCP серверін қосу", "OAuth", "Дүкендерді таңдаңыз", "жаңа кәдімгі чат"),
                        }
                        steps = re.findall(r"<li>(.*?)</li>", guide[1], re.DOTALL)
                        assert all(
                            expected_text.casefold() in step.casefold()
                            for step, expected_text in zip(steps, expected[language], strict=True)
                        ), f"Unexpected Sellrum onboarding guide in {language}"
                        print(mode, "localized onboarding guide", language, flush=True)
                    else:
                        assert 'id="stage-store-scope"' in page and "MCP Hub Stage" in page
                        assert 'id="sellrum-onboarding-steps"' not in page
            if mode == "https-enabled":
                for path in ("/chat/connect/return/", "/internal/stage/access/"):
                    code, _, _ = request("GET", path)
                    print(mode, path, code, flush=True)
                    assert code == 404
                code, _, _ = request("POST", "/chat/connect/", {
                    "csrfmiddlewaretoken": cookies["csrftoken"], "action": "connect",
                })
                print(mode, "setup-only POST", code, flush=True)
                assert code == 405
        finally:
            server.shutdown()
            worker.join()


def main():
    parser = ArgumentParser()
    parser.add_argument("--mcp-url", required=True)
    parser.add_argument("--issuer", required=True)
    parser.add_argument("--serve", nargs=2, metavar=("MODE", "SCRATCH"))
    args = parser.parse_args()
    if args.serve:
        serve(*args.serve, args.mcp_url, args.issuer)
        return
    with tempfile.TemporaryDirectory(prefix="sellrum-link-http-") as folder:
        root = Path(folder)
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj",
                        "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1", "-out",
                        str(root / "certificate.pem"), "-keyout", str(root / "key.pem")],
                       check=True, capture_output=True)
        print("started_utc", datetime.now(timezone.utc).isoformat(timespec="seconds"), flush=True)
        for mode in ("loopback", "https-enabled", "https-disabled"):
            subprocess.run([sys.executable, "-B", __file__, "--mcp-url", args.mcp_url,
                            "--issuer", args.issuer, "--serve", mode, folder],
                           env={**os.environ, "PYTHONPATH": str(Path.cwd())}, check=True)


if __name__ == "__main__":
    main()
