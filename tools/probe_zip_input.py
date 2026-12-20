"""SR15-241. Use real ZIPs only. Run against an isolated copy with a private temporary DB."""
from base64 import b64decode
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import secrets
import sys
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def check_format(path):
    from seller_plugin import native_attachment as n

    data = path.read_bytes()
    mime = n._attachment_type(path.name, "application/zip")
    assert mime == "application/zip" and n.detect_type(path.name, BytesIO(data)) == mime
    assert all(n._compatible_mime(offered, mime) for offered in
               (mime, "application/x-zip-compressed", "application/octet-stream"))
    assert not n._compatible_mime("image/png", mime)
    with ZipFile(path) as src:
        first = next(item for item in src.infolist() if not item.is_dir() and item.file_size)
        payload = src.read(first)
    def repack(info):
        target = BytesIO()
        with ZipFile(target, "w") as archive:
            archive.writestr(info, payload, compress_type=ZIP_DEFLATED)
        return target.getvalue()
    link = ZipInfo(first.filename)
    link.external_attr = 0o120777 << 16
    packed = repack(first.filename)
    assert n.detect_type(path.name, BytesIO(packed)) == mime
    damaged = bytearray(packed)
    damaged[packed.rindex(b"PK\x01\x02") + 16] ^= 1  # central directory CRC
    for bad in (packed[:-10], damaged, payload, repack("../" + first.filename), repack(link)):
        assert not n._matches_format(BytesIO(bad), mime)
    print("241-B", path.name, len(data), sha256(data).hexdigest(), "deflate + five refusals")
    return data


def check_disk(path, data):
    from django.core.management import call_command
    from django.contrib.auth import get_user_model
    from seller_plugin.disk.files import Disk
    from seller_plugin.disk.ledger import DiskError, quota, set_quota
    from seller_plugin.disk.service import _apply
    from seller_plugin.models import CustomerAccount

    call_command("migrate", verbosity=0)
    def account():
        email = secrets.token_hex(8) + "@example.test"
        user = get_user_model().objects.create_user(email, password=None)
        CustomerAccount.objects.create(owner=user, email=email)
        return Disk(user.pk)
    disk, other = account(), account()
    def attach():
        return _apply(disk, None, "import_attachment", {},
                      [(path.name, BytesIO(data), "application/zip")])
    set_quota(disk.owner, len(data) - 1)
    try:
        attach()
    except DiskError as error:
        assert error.code == "quota_exceeded"
    else:
        raise AssertionError("excess accepted")
    assert not disk.rows.exists() and quota(disk.owner)["used_bytes"] == 0
    set_quota(disk.owner, len(data))
    result = attach()
    assert result["created"] and result["file"]["sha256"] == sha256(data).hexdigest()
    key = result["file"]["id"]
    request = dict(file_id=key, revision=1)
    assert quota(disk.owner)["remaining_bytes"] == 0
    downloaded = _apply(disk, None, "download", request, None)
    assert downloaded["mime_type"] == "application/zip" and b64decode(downloaded["data"]) == data
    try:
        _apply(other, None, "download", request, None)
    except DiskError as error:
        assert error.code == "file_missing"
    else:
        raise AssertionError("cross-account download")
    assert disk.change(key, 1, "delete") == key
    assert not disk.rows.exists() and quota(disk.owner)["used_bytes"] == 0
    print("241-C", key, "quota_exceeded, exact fit, byte equality, file_missing, empty")


def main():
    if not __debug__ or len(sys.argv) != 2 or "DJANGO_SETTINGS_MODULE" in os.environ:
        raise SystemExit("use a clean environment and one real ZIP path")
    path = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory() as isolated:
        os.environ.update(DJANGO_SETTINGS_MODULE="seller_plugin.settings",
                          PLUGIN_DJANGO_SECRET=secrets.token_urlsafe(48),
                          PLUGIN_DB_PATH=isolated + "/check.sqlite3",
                          PLUGIN_PUBLIC_ORIGIN="https://127.0.0.1",
                          PLUGIN_LOOPBACK_STAGE="0")
        import django
        django.setup()
        from django.conf import settings
        assert str(settings.DATABASES["default"]["NAME"]) == os.environ["PLUGIN_DB_PATH"]
        check_disk(path, check_format(path))


if __name__ == "__main__":
    main()
