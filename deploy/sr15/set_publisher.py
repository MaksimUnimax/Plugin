"""SR15-245. Add a public, non-secret publisher to the primary API on KZ 241."""
import fcntl
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

import install_zip_input as current

release, chat, check = current.release, current.chat, current.check
run = release.run
base = current.destination
override = current.override.with_name("99-zz-publisher.conf")
publisher = "Nikolai Saganenko"
entry = f'[Service]\nEnvironment="PLUGIN_PUBLIC_PUBLISHER={publisher}"\n'


def config():
    pid = int(run("systemctl", "show", release.api, "-p", "MainPID", "--value"))
    root = Path("/proc", str(pid))
    check(pid > 1 and (root/"cwd").resolve() == base/"app", "unexpected process")
    values = (root/"environ").read_bytes().split(b"\0")
    return dict(v.split(b"=", 1) for v in values if v.startswith(b"PLUGIN_"))


def settings_check(*, candidate=False):
    env = config()
    check(env[b"PLUGIN_DB_PATH"] == os.fsencode(release.db), "database changed")
    if candidate:
        check(not env.get(b"PLUGIN_PUBLIC_PUBLISHER"), "publisher already configured")
        env[b"PLUGIN_PUBLIC_PUBLISHER"] = publisher.encode()
    check(env.get(b"PLUGIN_PUBLIC_PUBLISHER") == publisher.encode(), "publisher mismatch")
    env[b"PLUGIN_DB_PATH"] = (release.db.as_uri() + "?mode=ro").encode()
    env[b"DJANGO_SETTINGS_MODULE"] = b"seller_plugin.settings"
    env[b"LC_ALL"] = b"C.UTF-8"
    # Use absolute paths. Do not copy process variables unrelated to the application.
    command = """
import django
django.setup()
from django.core.management import call_command
from django.db import connection
with connection.cursor() as c:
    c.execute('PRAGMA query_only=ON')
    c.execute('PRAGMA query_only')
    if c.fetchone() != (1,):
        raise SystemExit(2)
call_command('check_sellrum_release')
"""
    r = subprocess.run(["/opt/sellrum/venv/bin/python", "-B", "-c", command],
                       env=env, cwd=base/"app", capture_output=True, timeout=15)
    check(r.returncode == 0, "release configuration check")
    print("Release configuration passed", "candidate" if candidate else "active", flush=True)


def services_unchanged():
    return tuple(run("systemctl", "show", u, "-p", "WorkingDirectory", "-p", "ExecStart",
                     "-p", "EnvironmentFiles") for u in (release.api, *release.companions))


def main():
    os.umask(0o077)
    check(os.geteuid() == 0 and sys.argv[1:] in (["--check"], ["--apply"]), "expected root and mode")
    release.manifest(base, current.OUTPUT)
    release.services(base)
    check(not os.path.lexists(override), "publisher override exists")
    release.health(False)
    settings_check(candidate=True)
    state, units = current.state(), services_unchanged()
    if sys.argv[1:] == ["--check"]:
        return
    current.previous.quiet()
    check(shutil.disk_usage(release.db.parent).free > release.db.stat().st_size*3, "backup space")
    release.backup = base/"rollback-publisher"
    check(not os.path.lexists(release.backup), "backup exists")
    before = release.snapshot()
    check(not os.path.lexists(override), "unexpected override")
    (release.backup/"publisher-before.txt").write_text(f"{override} absent\n")
    with tempfile.NamedTemporaryFile(mode="w", dir=override.parent, prefix=".publisher-") as staged:
        staged.write(entry)
        staged.flush()
        os.fchmod(staged.fileno(), 0o644)
        os.fsync(staged.fileno())
        restarting = False
        os.link(staged.name, override)
        try:
            run("systemctl", "daemon-reload")
            check(current.state() == state and services_unchanged() == units, "service configuration changed")
            check(chat.database() == before, "database migration")
            current.previous.quiet()
            check(override.samefile(staged.name) and override.read_text() == entry, "publisher config changed")
            restarting = True
            print("Switch", time.time(), flush=True)
            run("systemctl", "restart", release.api)
            chat.live_checks(base, check_removal=False)
            check(chat.database(idle=False) == before and current.state() == state, "config or schema changed")
            settings_check()
            body = run("curl", "--max-time", "5", "--noproxy", "*", "--resolve", "sellrum.kz:443:127.0.0.1",
                       "-fsS", "https://sellrum.kz/privacy/")
            check("© " + publisher in body, "public footer")
            print("Verified", time.time(), flush=True)
        except BaseException:
            check(override.samefile(staged.name) and override.read_text() == entry, "rollback conflict")
            override.unlink()
            run("systemctl", "daemon-reload")
            if restarting:
                run("systemctl", "restart", release.api)
            chat.live_checks(base, check_removal=False)
            check(not config().get(b"PLUGIN_PUBLIC_PUBLISHER"), "rollback check")
            print("Publisher change rolled back", flush=True)
            raise


if __name__ == "__main__":
    with (base/"site.sha256").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        main()
