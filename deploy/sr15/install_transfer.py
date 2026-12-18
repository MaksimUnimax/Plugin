"""SR15 checks shared by the signup and chat-only releases.

The 208 deployment entry point is retired. health(True) checks only the
previous release during preflight or rollback. health(False) checks OAuth.
"""

import json
import sqlite3
import subprocess
import time
from contextlib import closing
from hashlib import sha256
from pathlib import Path

base = Path("/opt/sellrum/versions/kz-disk-6e0bf24ea8")
target = base.parent / "kz-transfer-378a43bf94"
api = "sellrum.service"
companions = ["sellrum-compat.service", "sellrum-jobs.service"]
socket = "sellrum-sandbox.socket"
db = Path("/var/lib/sellrum/cabinet.sqlite3")
backup = target / "rollback"
override = Path("/etc/systemd/system/sellrum.service.d/96-transfer.conf")
config = Path("/etc/nginx/conf.d/sellrum-domain.conf")
domain = "sellrum.kz"


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def run(*cmd, cwd=None):
    return subprocess.run(
        cmd, check=True, timeout=60, capture_output=True, text=True, cwd=cwd
    ).stdout.strip()


def digest(path):
    with path.open("rb") as f:
        h = sha256()
        for block in iter(lambda: f.read(1048576), b""):
            h.update(block)
    return h.hexdigest()


def manifest(root, expected):
    require(digest(root / "site.sha256") == expected, "source manifest")
    require(
        digest(root / "dependency.sha256")
        == "da37ec223cdcd7ec0fbda3c52a387b85257decf794c0c8d298f6fe5a4bcc2c11",
        "dependency manifest",
    )
    for item in ("site", "dependency"):
        run("sha256sum", "--quiet", "-c", "../" + item + ".sha256", cwd=root / "app")


def services(expected):
    run("systemctl", "is-active", socket)
    for service in [api, *companions]:
        run("systemctl", "is-active", service)
        pid = int(run("systemctl", "show", service, "-p", "MainPID", "--value"))
        path = (expected if service == api else base) / "app"
        require(
            pid > 1 and Path("/proc", str(pid), "cwd").resolve() == path,
            "process directory",
        )
        print(service, pid, path.parent.name, flush=True)


def idle(c):
    require(
        not c.execute(
            "SELECT 1 FROM seller_plugin_scripttick WHERE status='running' LIMIT 1"
        ).fetchone(),
        "running tick",
    )
    require(
        not c.execute(
            "SELECT 1 FROM seller_plugin_scriptschedule WHERE enabled=1 AND "
            "(remaining IS NULL OR remaining>0) LIMIT 1"
        ).fetchone(),
        "active schedule",
    )
    rows = c.execute(
        "SELECT app,name FROM django_migrations ORDER BY app,name"
    ).fetchall()
    require(
        max(n for a, n in rows if a == "seller_plugin") == "0023_workspace_blocks",
        "schema drift",
    )
    return rows


def snapshot():
    backup.mkdir(mode=0o700)
    saved = backup / "cabinet.sqlite3"
    with (
        closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as live,
        closing(sqlite3.connect(saved)) as out,
    ):
        before = idle(live)
        live.backup(out)
        require(idle(out) == before, "backup schema")
        require(
            out.execute("pragma integrity_check").fetchall() == [("ok",)],
            "backup integrity",
        )
        require(
            not out.execute("pragma foreign_key_check").fetchone(),
            "backup foreign keys",
        )
    require(saved.stat().st_mode & 0o077 == 0, "private backup")
    h = digest(saved)
    (backup / "backup.sha256").write_text(h + "  cabinet.sqlite3\n")
    run("sha256sum", "-c", "--quiet", "backup.sha256", cwd=backup)
    print("Backup verified", saved.stat().st_size, h, flush=True)
    return before


def health(new):
    origin = "https://" + domain
    tag = sha256((origin + "/mcp").encode()).hexdigest()[:32]
    widget = "https://mcp-endpoint-" + tag + ".web-sandbox.oaiusercontent.com"

    def curl(host, *args):
        return run(
            "curl",
            "-fsS",
            "--noproxy",
            "*",
            "--max-time",
            "3",
            "--resolve",
            host + ":443:127.0.0.1",
            *args,
        )

    for _ in range(40):
        try:
            for host in (domain, "sellerrum.kz"):
                body = curl(
                    host,
                    "https://" + host + "/.well-known/oauth-protected-resource/mcp",
                )
                require(
                    json.loads(body)["resource"] == "https://" + host + "/mcp",
                    "resource URL",
                )
            if new:
                got = curl(
                    domain,
                    "-i",
                    "-X",
                    "OPTIONS",
                    "-H",
                    "Origin: " + widget,
                    "-H",
                    "Access-Control-Request-Method: PUT",
                    "-H",
                    "Access-Control-Request-Headers: authorization,content-type",
                    origin + "/workspace/",
                )
                require(
                    " 204" in got.splitlines()[0]
                    and "access-control-allow-origin: " + widget
                    in got.lower().splitlines(),
                    "CORS",
                )
                print("New binary ingress verified, HTTPS 204", flush=True)
            return
        except (ValueError, KeyError, subprocess.SubprocessError):
            time.sleep(0.25)
    raise RuntimeError("HTTPS readiness")
