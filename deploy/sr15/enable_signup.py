"""SR15-209. Enable self sign-up only on the primary API; never submit a form."""

import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import install_transfer as release

folder = release.target
config = Path("/etc/sellrum/public-signup.env")
drop = release.override.with_name("97-public-signup.conf")
setting = "PLUGIN_CUSTOMER_SIGNUP_ENABLED=1\n"
snippet = f"[Service]\nEnvironmentFile={config}\n"
check = release.require
run = release.run


def service_flag(service):
    pid = run("systemctl", "show", service, "-p", "MainPID", "--value")
    return setting.strip().encode() in Path("/proc", pid, "environ").read_bytes().split(
        b"\0"
    )


def current():
    with closing(sqlite3.connect(release.db.as_uri() + "?mode=ro", uri=True)) as live:
        return release.idle(live)


def public_forms():
    for lang in ("ru", "kk"):
        for path in ("register", "login"):
            page = run(
                "curl",
                "--max-time",
                "5",
                "--noproxy",
                "*",
                "--resolve",
                "sellrum.kz:443:127.0.0.1",
                "-fsS",
                f"https://sellrum.kz/{path}/?lang={lang}",
            )
            if path == "register":
                check(
                    all(
                        s in page
                        for s in (
                            'name="email"',
                            'name="csrfmiddlewaretoken"',
                            'method="post"',
                        )
                    ),
                    "registration form",
                )
            else:
                check(f"/register/?lang={lang}" in page, "registration link")
            print("GET", path, lang, "OK", flush=True)


def main():
    os.umask(0o077)
    check(
        Path(__file__).resolve().parent == folder and os.geteuid() == 0,
        "release folder",
    )
    check(
        not os.path.lexists(config) and not os.path.lexists(drop),
        "prior registration file",
    )
    release.services(folder)
    check(not service_flag(release.api), "already enabled")
    check(
        set(
            run("systemctl", "show", release.api, "-p", "ConsistsOf", "--value").split()
        )
        == {*release.companions, release.socket},
        "service dependencies",
    )
    other_flags = [service_flag(unit) for unit in release.companions]
    release.manifest(
        folder, "5314177819328d6abcdbabbbf62b27699214c54b41530f2a6b9ebba1d0893fb2"
    )
    current()
    release.backup = folder / "rollback-signup"
    before = release.snapshot()
    previous = release.digest(release.config)
    env, marker = release.backup / "signup.env", release.backup / "signup.conf"
    env.write_text(setting)
    marker.write_text(snippet)
    marker.chmod(0o644)
    switched = False
    os.link(env, config)
    try:
        os.link(marker, drop)
        run("systemctl", "daemon-reload")
        check(before == current(), "schema or jobs changed")
        print("Switch", time.time(), flush=True)
        switched = True
        run("systemctl", "restart", release.api)
        release.health(True)
        release.services(folder)
        check(service_flag(release.api), "signup not enabled")
        check(
            other_flags == [service_flag(unit) for unit in release.companions],
            "unexpected flag change",
        )
        check(previous == release.digest(release.config), "Nginx drift")
        check(before == current(), "database migration drift")
        public_forms()
        print("Signup verified", time.time(), flush=True)
    except BaseException:
        for path, ref in ((drop, marker), (config, env)):
            if os.path.lexists(path):
                check(path.samefile(ref), "unrelated config")
                path.unlink()
        run("systemctl", "daemon-reload")
        if switched:
            run("systemctl", "restart", release.api)
        release.health(True)
        release.services(folder)
        check(not service_flag(release.api), "rollback")
        print("Signup reverted", flush=True)
        raise


if __name__ == "__main__":
    main()
