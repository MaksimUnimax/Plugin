"""SR15-211. Keep the 206 MCP, 209 sign-up and the revision guard. No widget."""

import os
import shutil
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

import install_transfer as release

prior = release.base.parent / "kz-picker-9f214d8dbb"
target = prior.parent / "kz-chat-0341fd89c1"
override = release.override.with_name("99-chat.conf")
signup = release.override.with_name("97-public-signup.conf")
flag = Path("/etc/sellrum/public-signup.env")
check, run, digest = release.require, release.run, release.digest


def config_state():
    check(
        set(
            run("systemctl", "show", release.api, "-p", "ConsistsOf", "--value").split()
        )
        == {*release.companions, release.socket},
        "service dependencies",
    )
    check(
        digest(release.override)
        == "a7fadceb70108e770d3d1ced0bf276fe5108bb8549ea20c81a8786b675f07c10"
        and digest(signup)
        == "2ec7a89af7cbe6d583ba8b7ca7b2e1ccab06cea343ab2a3a0b9cd2177bba9496",
        "service config drift",
    )
    check(
        digest(override.with_name("98-picker.conf"))
        == "6d32777e4d698fe6aac6e53c5218dd046f98bfc73294d659aefa98e50f4470f9",
        "prior override drift",
    )
    return digest(release.config), digest(flag)


def database(idle=True):
    with closing(sqlite3.connect(release.db.as_uri() + "?mode=ro", uri=True)) as live:
        if idle:
            return release.idle(live)
        return live.execute(
            "SELECT app,name FROM django_migrations ORDER BY app,name"
        ).fetchall()


def stage():
    app = target / "app"
    shutil.copytree(
        release.base / "app",
        app,
        symlinks=True,
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    # The only non-widget change since 206 rejects stale revision downloads.
    view = Path("seller_plugin/workspace_views.py")
    shutil.copy2(prior / "app" / view, app / view)
    shutil.copy2(prior / "dependency.sha256", target / "dependency.sha256")
    for f in app.rglob("*.py"):
        compile(f.read_bytes(), str(f), "exec")


def chat_only():
    app = target / "app"
    for filename in ("transfer.html", "transfer.py"):
        check(not (app / "seller_plugin/disk" / filename).exists(), "unexpected widget")
    for name in (
        "seller_plugin/asgi.py",
        "seller_plugin/disk/service.py",
        "sellrum_core/server.py",
        "seller_plugin/workspace_views.py",
    ):
        run("runuser", "-u", "sellrum", "--", "test", "-r", str(app / name))
    check(not any((app / "seller_plugin/disk").glob("transfer*.pyc")), "stale bytecode")


def live_checks(destination=target, check_removal=True):
    release.health(False)
    release.services(destination)
    pid = run("systemctl", "show", release.api, "-p", "MainPID", "--value")
    check(
        b"PLUGIN_CUSTOMER_SIGNUP_ENABLED=1"
        in Path("/proc", pid, "environ").read_bytes().split(b"\0"),
        "registration",
    )
    if not check_removal:
        return
    origin = "https://" + release.domain
    tag = release.sha256((origin + "/mcp").encode()).hexdigest()[:32]
    headers = run(
        "curl",
        "-sS",
        "--max-time",
        "5",
        "--noproxy",
        "*",
        "--resolve",
        release.domain + ":443:127.0.0.1",
        "-X",
        "OPTIONS",
        "-D",
        "-",
        "-o",
        "/dev/null",
        "-H",
        "Origin: https://mcp-endpoint-" + tag + ".web-sandbox.oaiusercontent.com",
        "-H",
        "Access-Control-Request-Method: PUT",
        "-H",
        "Access-Control-Request-Headers: authorization,content-type",
        origin + "/workspace/",
    )
    status = int(headers.splitlines()[0].split()[1])
    check(
        status in (200, 301, 302, 303, 401, 403, 405)
        and "access-control-allow-origin:" not in headers.lower(),
        "old widget transport",
    )
    print("Old widget preflight removed, HTTPS", status, flush=True)


def switch(
    previous=prior,
    destination=target,
    drop_in=override,
    *,
    had_widget=True,
    state=config_state,
):
    release.health(had_widget)
    original = state()
    check(
        shutil.disk_usage(release.db.parent).free > release.db.stat().st_size * 3,
        "backup space",
    )
    before = release.snapshot()
    pending = destination / drop_in.name
    contents = f"[Service]\nWorkingDirectory={destination}/app\n"
    pending.write_text(contents)
    pending.chmod(0o644)
    restarting = False
    os.link(pending, drop_in)
    try:
        run("systemctl", "daemon-reload")
        check(state() == original, "service configuration")
        check(
            run("systemctl", "show", release.api, "-p", "WorkingDirectory", "--value")
            == str(destination / "app"),
            "service path",
        )
        check(database() == before, "new work")
        print("Idle, switching", time.time(), flush=True)
        restarting = True
        run("systemctl", "restart", release.api)
        live_checks(destination, check_removal=had_widget)
        check(original == state(), "proxy or signup change")
        check(database(idle=False) == before, "unexpected migration")
        run("sha256sum", "--quiet", "-c", "../site.sha256", cwd=destination / "app")
        print("Verified", time.time(), flush=True)
    except BaseException:
        check(
            drop_in.samefile(pending) and drop_in.read_text() == contents,
            "drop_in drift",
        )
        drop_in.unlink()
        run("systemctl", "daemon-reload")
        if restarting:
            run("systemctl", "restart", release.api)
        release.health(had_widget)
        release.services(previous)
        print("Returned to", previous.name, flush=True)
        raise


def main():
    os.umask(0o077)
    check(
        os.geteuid() == 0 and Path(__file__).resolve().parent == target,
        "release location",
    )
    check(sys.argv[1:] in (["--stage"], ["--apply"]), "expected --stage or --apply")
    release.backup = target / "rollback"
    check(
        not os.path.lexists(override) and not release.backup.exists(),
        "already switched",
    )
    config_state()
    release.services(prior)
    release.manifest(
        release.base, "4c583de06c8fe40406bbd2895f7e2ddd9bd3643e8ba9ece4d32191e8bc7ef0a8"
    )
    release.manifest(
        prior, "7333b01accd2c3619f92f92d94deac7a422c3d184b5534df07711faedfcc0853"
    )
    if sys.argv[1] == "--stage":
        stage()
    release.manifest(
        target, "0341fd89c15b55ab0e6d75bb668cd531af93945afa250f5a816b239b1519c3fa"
    )
    chat_only()
    database()
    print(
        "Preflight passed, schema 0023, no running ticks or active schedules",
        flush=True,
    )
    if sys.argv[1] == "--apply":
        switch()


if __name__ == "__main__":
    main()
