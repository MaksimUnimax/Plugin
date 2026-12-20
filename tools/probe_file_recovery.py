"""SR15-246. Exercise replacement and backup of two real versions in an offline KZ copy."""
from base64 import b64decode
from contextlib import closing
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import tempfile
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# The original archives supplied to the two users of the 232-D concurrency check.
SOURCE = (
    ("UEsDBBQAAAAAAAAAk127Li05HAAAABwAAAAJAAAAc2l6ZXMuY3N2U1IxNS0yMjAtSnVwaXRlci56aXAsMzMwNzg1NlBLAQIUAxQAAAAAAAAAk127Li05HAAAABwAAAAJAAAAAAAAAAAAAACkgQAAAABzaXplcy5jc3ZQSwUGAAAAAAEAAQA3AAAAQwAAAAAA",
     "7a8e30feeccbbba48daa525f258fff66d68d9cd1d4deae65202f98f136796083"),
    ("UEsDBBQAAAAAAAAAk12LybZwQQAAAEEAAAAJAAAAc2l6ZXMuY3N2U1IxNS0yMjAtSnVwaXRlci56aXAsMzMwNzg1NgpTUjE1LTIyMC1KdXBpdGVyLWN1cnJlbnQucG5nLDEyNTQ1MDhQSwECFAMUAAAAAAAAAJNdi8m2cEEAAABBAAAACQAAAAAAAAAAAAAApIEAAAAAc2l6ZXMuY3N2UEsFBgAAAAABAAEANwAAAGgAAAAAAA==",
     "314e69b957fad38c4640d76116c6e0c02108e09788ccccde25dbba86dd4471e0"),
    ("UEsDBBQAAAAAAAAAk12vBtsmQgAAAEIAAAAJAAAAc2l6ZXMuY3N2U1IxNS0yMjAtSnVwaXRlci56aXAsMzMwNzg1NgpTUjE1LTIyMC1KdXBpdGVyLXByZXZpb3VzLnBuZywyMDg4NjEwUEsBAhQDFAAAAAAAAACTXa8G2yZCAAAAQgAAAAkAAAAAAAAAAAAAAKSBAAAAAHNpemVzLmNzdlBLBQYAAAAAAQABADcAAABpAAAAAAA=",
     "c6bec3d7b9c3a1495ac2c98e2d560e5d2b0e43dfdc68eb87dcfdba40b3b12852"),
)
S, A, B = (b64decode(text, validate=True) for text, _ in SOURCE)


def copy_database(source, dest):
    assert not dest.exists()
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src, \
            closing(sqlite3.connect(dest)) as out:
        src.backup(out)
        assert out.execute("pragma integrity_check").fetchall() == [("ok",)]
        assert not out.execute("pragma foreign_key_check").fetchone()
    print("verified", dest.name, dest.stat().st_size, sha256(dest.read_bytes()).hexdigest())


def check_versions(disk, key, revision, current, previous, capacity):
    from seller_plugin.disk.ledger import quota
    from seller_plugin.disk.service import _apply
    row, = disk.rows.all()
    assert str(row.pk) == key and row.revision == revision and row.name == "SR15-232.zip"
    used = len(current) + len(previous)
    assert quota(disk.owner) == dict(limit_bytes=capacity, used_bytes=used, remaining_bytes=capacity-used)
    for copy, expected in (("current", current), ("previous", previous)):
        args = dict(file_id=key, revision=revision, copy=copy)
        returned = _apply(disk, None, "download", args, None)
        data = b64decode(returned["data"], validate=True)
        assert data == expected and returned["sha256"] == sha256(data).hexdigest()
        assert returned["mime_type"] == "application/zip" and returned["size"] == len(data)
        with ZipFile(BytesIO(data)) as archive:
            assert archive.namelist() == ["sizes.csv"] and archive.testzip() is None
            assert archive.read("sizes.csv").startswith(b"SR15-220-Jupiter.zip,3307856")
    print("verified", key, revision, len(current), len(previous), used, capacity-used)


def stage(folder, phase):
    source, backup, restored = (folder/v for v in ("data.sqlite3", "backup.sqlite3", "restored.sqlite3"))
    db = restored if phase == "restored" else source
    if phase == "initial":
        assert not source.exists()
    if phase == "restored":
        copy_database(backup, restored)
    assert phase == "initial" or db.is_file()
    os.environ.update(DJANGO_SETTINGS_MODULE="seller_plugin.settings",
                      PLUGIN_DJANGO_SECRET=secrets.token_urlsafe(48), PLUGIN_DB_PATH=str(db),
                      PLUGIN_ALLOWED_HOSTS="localhost", PLUGIN_PUBLIC_ORIGIN="https://localhost")
    import django
    django.setup()
    from django.core.management import call_command
    from django.conf import settings
    from django.contrib.auth import get_user_model
    from django.db import connections
    from seller_plugin.models import CustomerAccount
    from seller_plugin.disk.files import Disk
    from seller_plugin.disk.ledger import set_quota, DiskError
    assert Path(settings.DATABASES["default"]["NAME"]) == db
    if phase == "initial":
        call_command("migrate", verbosity=0)
        email = secrets.token_hex(8) + "@example.test"
        user = get_user_model().objects.create_user(email, email=email, password=None)
        CustomerAccount.objects.create(owner=user, email=email)
        disk = Disk(user.pk)
        set_quota(user.pk, 362)
        row, created = disk.create("SR15-232.zip", S)
        assert created
        key = str(row.pk)
        (folder/"key").write_text(key)
        disk.change(key, 1, "update", B)
        check_versions(disk, key, 2, B, S, 362)
        copy_database(source, backup)
        try:
            disk.change(key, 2, "update", A)
        except DiskError as e:
            assert e.code == "quota_exceeded"
        else:
            raise AssertionError("excess replacement accepted")
        check_versions(disk, key, 2, B, S, 362)
        print("246-A PASS quota_exceeded")
        set_quota(user.pk, 363, expected=362)
        assert disk.change(key, 2, "update", A).revision == 3
    else:
        key = (folder/"key").read_text()
        disk = Disk(CustomerAccount.objects.get().owner_id)
        if phase == "reopen":
            check_versions(disk, key, 3, A, B, 363)
            print("246-B PASS")
        else:
            check_versions(disk, key, 2, B, S, 362)
            print("246-C PASS")
    connections.close_all()


if __name__ == "__main__":
    if not __debug__ or os.getuid() == 0 or not str(ROOT).startswith("/tmp/") or any(
            key.startswith(("DJANGO_", "PLUGIN_", "SELLRUM_")) for key in os.environ):
        raise SystemExit("use a non-root private scratch copy and clean environment")
    assert sha256((ROOT.parent/"site.sha256").read_bytes()).hexdigest() == (
        "45fef19639d02ee0ac35f4d0ee8fc20d77ea534683a1d1060f3aa48fb99d3633")
    for blob, (_, digest) in zip((S, A, B), SOURCE, strict=True):
        assert sha256(blob).hexdigest() == digest
    if len(sys.argv) == 1:
        with tempfile.TemporaryDirectory(prefix="sr15-recovery-") as root:
            for step in ("initial", "reopen", "restored"):
                subprocess.run([sys.executable, "-Bu", __file__, root, step], check=True)
    else:
        location = Path(sys.argv[1]).resolve()
        assert location.parent == Path("/tmp") and location.name.startswith("sr15-recovery-")
        assert location.stat().st_uid == os.getuid() and location.stat().st_mode & 0o077 == 0
        assert sys.argv[2] in ("initial", "reopen", "restored")
        stage(location, sys.argv[2])
