"""One owner lock and one byte ledger for all persisted customer material."""
from contextlib import contextmanager
from hashlib import sha256
import json
import re
from tempfile import TemporaryFile
import unicodedata
from zipfile import ZipFile

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import signing
from django.db import transaction
from django.db.models import Sum
from seller_plugin.models import PersonalScript, ScriptSchedule, ScriptVersion, WorkspaceFile, WorkspaceQuota
from seller_plugin.workspace_contract import MAX_EXPORT_BYTES, MAX_EXPORT_FILES
from .context import Fault as WorkspaceProblem, uid

MAX_FILE_BYTES = 8 * 1024**2
MCP_READ_BYTES = 16384
MCP_WRITE_BYTES = 131072


def encode(obj):
    return json.dumps(obj, allow_nan=False, ensure_ascii=False, separators=(",", ":")).encode()


def lock_owner(owner):
    return get_user_model().objects.select_for_update().only("id").get(pk=owner, is_active=True)


def quota(owner):
    override = WorkspaceQuota.objects.filter(owner_id=owner).first()
    cap = override.limit_bytes if override else settings.WORKSPACE_DEFAULT_BYTES
    stats = WorkspaceFile.objects.filter(owner_id=owner).aggregate(a=Sum("size"), b=Sum("previous_size"))
    used = sum(n or 0 for n in stats.values())
    versions = ScriptVersion.objects.filter(script__owner_id=owner)
    used += sum(len(s.encode()) for s in versions.values_list("source", flat=True))
    for rows in (versions.values_list("preview_result"),
                 ScriptSchedule.objects.filter(script__owner_id=owner).values_list("inputs", "state"),
                 PersonalScript.objects.filter(owner_id=owner).values_list("last_run_result")):
        used += sum(len(encode(value)) for row in rows for value in row if value is not None)
    return dict(limit_bytes=cap, used_bytes=used, remaining_bytes=max(0, cap-used))


@contextmanager
def change(owner):
    with transaction.atomic():
        lock_owner(owner)
        before = quota(owner)
        yield
        after = quota(owner)
        if after["used_bytes"] > max(before["used_bytes"], after["limit_bytes"]):
            raise WorkspaceProblem("quota_exceeded", 413)


def _name(raw):
    name = unicodedata.normalize("NFC", raw.strip())
    if (name in {"", ".", ".."} or len(name.encode()) > 255 or
            re.search(r'[\\/<>:"|?*]', name) or any(unicodedata.category(c)[0] == "C" for c in name)):
        raise WorkspaceProblem("bad_name", 422)
    return name


def _expected(row, revision):
    if row.revision != revision:
        raise WorkspaceProblem("changed_file")
    return row


def get_file(owner, file_id, *, content=False, previous=False):
    deferred = [field for field, needed in (("content", content), ("previous_content", previous)) if not needed]
    row = WorkspaceFile.objects.filter(owner_id=owner, pk=uid(file_id)).defer(*deferred).first()
    if row is None:
        raise WorkspaceProblem("file_missing", 404)
    return row


def metadata(row):
    return dict(id=str(row.pk), name=row.name, size=row.size, sha256=row.digest, revision=row.revision,
                has_previous=bool(row.previous_digest), previous_size=row.previous_size,
                updated_at=row.updated_at.isoformat())


def list_files(owner, query, page):
    if page < 1:
        raise WorkspaceProblem("invalid_page", 422)
    rows = WorkspaceFile.objects.filter(owner_id=owner).defer("previous_content").order_by("name", "pk")
    if query:
        from django.db.models import Case, When, Value, TextField, Q
        from django.db.models.functions import Cast
        needle = re.escape(query)
        rows = rows.alias(body=Case(When(text_indexed=True, then=Cast("content", TextField())),
                                    default=Value(""), output_field=TextField())).filter(
            Q(name__iregex=needle) | Q(body__iregex=needle))
    start = (page-1)*50
    result = list(rows.defer("content")[start:start+51])
    return result[:50], len(result) > 50


def fill(row, data):
    if len(data) > MAX_FILE_BYTES:
        raise WorkspaceProblem("file_too_large", 413)
    row.content, row.size, row.digest = data, len(data), sha256(data).hexdigest()
    try:
        row.text_indexed = chr(0) not in data.decode()
    except UnicodeError:
        row.text_indexed = False


def create_file(owner, name, data):
    with change(owner):
        row = WorkspaceFile(owner_id=owner, name=_name(name))
        fill(row, data)
        existing = WorkspaceFile.objects.filter(owner_id=owner, name=row.name).defer("content","previous_content").first()
        if existing:
            if row.digest != existing.digest:
                raise WorkspaceProblem("name_taken")
            return existing, False
        row.save(force_insert=True)
        return row, True


def create_attachments(owner, attachments):
    with change(owner):
        items = []
        for name, data, mime in attachments:
            row, created = create_file(owner, name, data)
            items.append(dict(file=metadata(row), created=created, mime_type=mime))
        return items, quota(owner)


def modify(owner, file_id, revision, *, name=None, data=None):
    with change(owner):
        row = _expected(get_file(owner, file_id, content=True, previous=True), revision)
        if name is not None:
            row.name = _name(name)
            if WorkspaceFile.objects.filter(owner_id=owner, name=row.name).exclude(pk=row.pk).exists():
                raise WorkspaceProblem("name_taken")
        else:
            if data is None:
                if not row.previous_digest:
                    raise WorkspaceProblem("no_previous")
                data = bytes(row.previous_content)
            row.previous_content, row.previous_digest, row.previous_size = row.content, row.digest, row.size
            fill(row, data)
        row.revision += 1
        row.save()
        return row


def rename_file(owner, file_id, revision, name):
    return modify(owner, file_id, revision, name=name)


def update_file(owner, file_id, revision, data):
    return modify(owner, file_id, revision, data=data)


def restore_file(owner, file_id, revision):
    return modify(owner, file_id, revision)


def delete_confirmation(owner, file_id, revision):
    row = _expected(get_file(owner, file_id), revision)
    return signing.dumps([owner, str(row.pk), revision], salt="sellrum.file.remove")


def delete_file(owner, file_id, revision, confirmation):
    with change(owner):
        row = _expected(get_file(owner, file_id), revision)
        try:
            claim = signing.loads(confirmation, salt="sellrum.file.remove", max_age=300)
        except signing.BadSignature:
            claim = None
        if claim != [owner, str(row.pk), revision]:
            raise WorkspaceProblem("confirmation_required", 403)
        if ScriptSchedule.objects.filter(file=row, enabled=True).exclude(remaining=0).exists():
            raise WorkspaceProblem("file_in_use")
        row.delete()
        return {"deleted": str(file_id)}


def export_selection(owner, values):
    if not isinstance(values, list) or not 1 <= len(values) <= MAX_EXPORT_FILES:
        raise WorkspaceProblem("invalid_export_selection", 422)
    rows = [get_file(owner, value) for value in values]
    if len(set(r.pk for r in rows)) != len(rows):
        raise WorkspaceProblem("invalid_export_selection", 422)
    if sum(r.size for r in rows) > MAX_EXPORT_BYTES:
        raise WorkspaceProblem("export_too_large", 413)
    return rows


def build_export(owner, selection):
    output = TemporaryFile()
    try:
        with ZipFile(output, "w") as archive:
            for item in selection:
                row = _expected(get_file(owner, item.pk, content=True), item.revision)
                archive.writestr(_name(row.name), bytes(row.content))
        output.seek(0)
        return output
    except BaseException:
        output.close()
        raise
