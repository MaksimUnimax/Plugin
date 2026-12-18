"""SR15-210. Side-by-side UI update over 208. Reuse 208 health and backup checks."""

import os
import shutil
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

import install_transfer as release

prior = release.target
target = prior.parent / "kz-picker-9f214d8dbb"
override = release.override.with_name("98-picker.conf")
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
        prior / "app", app, symlinks=True, ignore=shutil.ignore_patterns("__pycache__")
    )
    shutil.copy2(prior / "dependency.sha256", target / "dependency.sha256")
    run(
        "patch",
        "--batch",
        "--fuzz=0",
        "-p1",
        "-i",
        str(target / "picker.patch"),
        cwd=app,
    )
    for name in ("transfer.html", "transfer.py"):
        f = app / "seller_plugin/disk" / name
        f.chmod(0o644)
        run("runuser", "-u", "sellrum", "--", "test", "-r", str(f))
    for f in app.rglob("*.py"):
        compile(f.read_bytes(), str(f), "exec")


def switch():
    release.health(True)
    original = config_state()
    check(
        shutil.disk_usage(release.db.parent).free > release.db.stat().st_size * 3,
        "backup space",
    )
    before = release.snapshot()
    pending = target / override.name
    contents = f"[Service]\nWorkingDirectory={target}/app\n"
    pending.write_text(contents)
    pending.chmod(0o644)
    restarting = False
    os.link(pending, override)
    try:
        run("systemctl", "daemon-reload")
        check(config_state() == original, "service configuration")
        check(
            run("systemctl", "show", release.api, "-p", "WorkingDirectory", "--value")
            == str(target / "app"),
            "service path",
        )
        check(database() == before, "new work")
        print("Idle, switching", time.time(), flush=True)
        restarting = True
        run("systemctl", "restart", release.api)
        release.health(True)
        release.services(target)
        check(original == config_state(), "proxy or signup change")
        check(database(idle=False) == before, "unexpected migration")
        run("sha256sum", "--quiet", "-c", "../site.sha256", cwd=target / "app")
        print("Verified", time.time(), flush=True)
    except BaseException:
        check(
            override.samefile(pending) and override.read_text() == contents,
            "override drift",
        )
        override.unlink()
        run("systemctl", "daemon-reload")
        if restarting:
            run("systemctl", "restart", release.api)
        release.health(True)
        release.services(prior)
        print("Returned to 208", flush=True)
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
    check(
        digest(target / "picker.patch")
        == "9f214d8dbb02f068f78e4153516dd99f5e977f7f2095c3c3c522be781c0089c7",
        "picker patch",
    )
    config_state()
    release.services(prior)
    release.manifest(
        prior, "5314177819328d6abcdbabbbf62b27699214c54b41530f2a6b9ebba1d0893fb2"
    )
    if sys.argv[1] == "--stage":
        stage()
    release.manifest(
        target, "7333b01accd2c3619f92f92d94deac7a422c3d184b5534df07711faedfcc0853"
    )
    database()
    print(
        "Preflight passed, schema 0023, no running ticks or active schedules",
        flush=True,
    )
    if sys.argv[1] == "--apply":
        switch()


if __name__ == "__main__":
    main()
