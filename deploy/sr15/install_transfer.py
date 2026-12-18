"""SR15-208 additive API release. Run --stage and --apply separately as root."""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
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


def stage():
    require(not (target / "app").exists(), "stage exists")
    shutil.copytree(
        base / "app",
        target / "app",
        symlinks=True,
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    shutil.copy2(base / "dependency.sha256", target / "dependency.sha256")
    run(
        "patch",
        "--batch",
        "--fuzz=0",
        "-p1",
        "-i",
        str(target / "transfer.patch"),
        cwd=target / "app",
    )
    for f in ("seller_plugin/disk/transfer.py", "seller_plugin/disk/transfer.html"):
        (target / "app" / f).chmod(0o644)
    for f in (
        "seller_plugin/asgi.py",
        "seller_plugin/disk/service.py",
        "seller_plugin/workspace_views.py",
        "sellrum_core/server.py",
    ):
        (target / "app" / f).chmod((base / "app" / f).stat().st_mode & 0o777)
    for path in (target / "app").rglob("*.py"):
        compile(path.read_bytes(), str(path), "exec")


def switch():
    health(False)
    original = digest(config)
    require(shutil.disk_usage(db.parent).free > db.stat().st_size * 3, "backup space")
    before = snapshot()
    require(
        set(run("systemctl", "show", api, "-p", "ConsistsOf", "--value").split())
        == {*companions, socket},
        "different dependency set",
    )
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as live:
        require(idle(live) == before, "schema changed")
    new_config = "[Service]\nWorkingDirectory=" + str(target / "app") + "\n"
    pending = target / "96-transfer.conf"
    pending.write_text(new_config)
    pending.chmod(0o644)
    os.link(pending, override)
    try:
        run("systemctl", "daemon-reload")
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as live:
            require(idle(live) == before, "new work")
        print("Switch", time.time(), flush=True)
        run("systemctl", "restart", api)
        health(True)
        services(target)
        require(digest(config) == original, "proxy configuration drift")
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as live:
            require(
                before
                == live.execute(
                    "SELECT app,name FROM django_migrations ORDER BY app,name"
                ).fetchall(),
                "unexpected migration",
            )
        print("Verified", time.time(), flush=True)
    except BaseException:
        require(
            override.samefile(pending) and override.read_text() == new_config,
            "override drift",
        )
        override.unlink()
        run("systemctl", "daemon-reload")
        if (
            Path(
                "/proc",
                run("systemctl", "show", api, "-p", "MainPID", "--value"),
                "cwd",
            ).resolve()
            != base / "app"
        ):
            run("systemctl", "restart", api)
        health(False)
        services(base)
        print("Returned to previous version", flush=True)
        raise


def main():
    require(
        os.geteuid() == 0 and Path(__file__).resolve().parent == target,
        "release location",
    )
    os.umask(0o077)
    require(sys.argv[1:] in (["--stage"], ["--apply"]), "expected --stage or --apply")
    require(not os.path.lexists(override) and not backup.exists(), "already switched")
    require(
        digest(override.with_name("95-workspace-release.conf"))
        == "7355161f8d59fe0f9b3038cc0dacfd48066d6652745c63ebc7a81b8240f9ff60",
        "service config drift",
    )
    services(base)
    manifest(base, "4c583de06c8fe40406bbd2895f7e2ddd9bd3643e8ba9ece4d32191e8bc7ef0a8")
    require(
        digest(target / "transfer.patch")
        == "378a43bf946fc5ffa97dd31c32b47b636bfc8069a141d9e33ed938bff8ab7940",
        "release patch",
    )
    if sys.argv[1] == "--stage":
        stage()
    manifest(target, "5314177819328d6abcdbabbbf62b27699214c54b41530f2a6b9ebba1d0893fb2")
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as live:
        idle(live)
    print("Preflight passed", flush=True)
    if sys.argv[1] == "--apply":
        switch()


if __name__ == "__main__":
    main()
