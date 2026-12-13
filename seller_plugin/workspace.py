"""Owner-scoped files and byte accounting shared by the cabinet and MCP."""

from hashlib import sha256
import json
import re
from tempfile import TemporaryFile
import unicodedata
from uuid import UUID
from zipfile import ZipFile, ZipInfo

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import signing
from django.db import models, transaction
from django.db.models import Q, Sum
from django.db.models.functions import Cast

from .models import PersonalScript, ScriptVersion, WorkspaceFile, WorkspaceQuota
from .workspace_contract import MAX_EXPORT_BYTES, MAX_EXPORT_FILES

MAX_FILE_BYTES = 8 * 1024 * 1024
MCP_WRITE_BYTES = 128 * 1024
MCP_READ_BYTES = 16 * 1024
PAGE_SIZE = 50
DELETE_SALT = "plugin.workspace.delete"


class WorkspaceProblem(Exception):
    def __init__(self, code, status):
        self.code = code
        self.status = status


def lock_owner(owner_id):
    # SQLite uses BEGIN IMMEDIATE for the enclosing transaction.
    get_user_model().objects.select_for_update().only("pk").get(pk=owner_id)


def limit_for(owner_id):
    override = WorkspaceQuota.objects.filter(owner_id=owner_id).values_list("limit_bytes", flat=True).first()
    return settings.WORKSPACE_DEFAULT_BYTES if override is None else override


def can_manage_quota(user):
    return user.is_staff and user.has_perm("seller_plugin.change_workspacequota")


@transaction.atomic
def set_quota(owner_id, amount, *, expected=None):
    """Set an account override, or remove it to follow the site default."""
    if amount is not None and (type(amount) is not int or not 0 <= amount <= 2**63 - 1):
        raise WorkspaceProblem("invalid_limit", 422)
    lock_owner(owner_id)
    if expected is not None and limit_for(owner_id) != expected:
        raise WorkspaceProblem("changed_limit", 409)
    if amount is None:
        WorkspaceQuota.objects.filter(owner_id=owner_id).delete()
    else:
        WorkspaceQuota.objects.update_or_create(owner_id=owner_id, defaults={"limit_bytes": amount})
    return quota(owner_id)


def _json_size(value):
    if value is None:
        return 0
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def used_by(owner_id):
    sizes = WorkspaceFile.objects.filter(owner_id=owner_id).aggregate(
        current=Sum("size", default=0), previous=Sum("previous_size", default=0),
    )
    scripts = ScriptVersion.objects.filter(script__owner_id=owner_id).values_list("source", "preview_result")
    results = PersonalScript.objects.filter(owner_id=owner_id).values_list("last_run_result", flat=True)
    return (sizes["current"] + sizes["previous"]
            + sum(len(source.encode("utf-8")) + _json_size(preview) for source, preview in scripts)
            + sum(_json_size(result) for result in results))


def quota(owner_id):
    used = used_by(owner_id)
    limit = limit_for(owner_id)
    return {"used_bytes": used, "limit_bytes": limit, "remaining_bytes": max(0, limit - used)}


def check_growth(owner_id, before, after):
    if after > before and after > limit_for(owner_id):
        raise WorkspaceProblem("quota_exceeded", 413)


def _files(owner_id):
    return WorkspaceFile.objects.filter(owner_id=owner_id).defer("content", "previous_content")


def get_file(owner_id, file_id, *, content=False, previous=False):
    rows = WorkspaceFile.objects.filter(owner_id=owner_id)
    if not content:
        rows = rows.defer("content")
    if not previous:
        rows = rows.defer("previous_content")
    try:
        return rows.get(pk=file_id)
    except WorkspaceFile.DoesNotExist:
        raise WorkspaceProblem("file_missing", 404) from None


def list_files(owner_id, query, page):
    rows = _files(owner_id)
    if query:
        # SQLite LIKE ignores case only for ASCII. Match a literal Unicode
        # substring, without casting arbitrary binary attachments to text.
        needle = re.escape(unicodedata.normalize("NFC", query))
        text = models.Case(
            models.When(text_indexed=True, then=Cast("content", models.TextField())),
            default=models.Value(""), output_field=models.TextField(),
        )
        rows = rows.alias(search_text=text).filter(Q(name__iregex=needle) | Q(search_text__iregex=needle))
    start = (page - 1) * PAGE_SIZE
    page_rows = list(rows.order_by("name", "id")[start:start + PAGE_SIZE + 1])
    return page_rows[:PAGE_SIZE], len(page_rows) > PAGE_SIZE


def metadata(file):
    return {"id": str(file.pk), "name": file.name, "size": file.size, "sha256": file.digest,
            "revision": file.revision, "previous_size": file.previous_size,
            "has_previous": bool(file.previous_digest), "updated_at": file.updated_at.isoformat()}


def export_selection(owner_id, values):
    if (not isinstance(values, list) or not 1 <= len(values) <= MAX_EXPORT_FILES
            or any(not isinstance(value, str) or len(value) != 36 for value in values)):
        raise WorkspaceProblem("invalid_export_selection", 422)
    try:
        file_ids = {UUID(value) for value in values}
    except ValueError:
        raise WorkspaceProblem("invalid_export_selection", 422) from None
    if len(file_ids) != len(values):
        raise WorkspaceProblem("invalid_export_selection", 422)
    files = list(_files(owner_id).filter(pk__in=file_ids).order_by("name", "id"))
    if len(files) != len(file_ids):
        raise WorkspaceProblem("file_missing", 404)
    if sum(row.size for row in files) > MAX_EXPORT_BYTES:
        raise WorkspaceProblem("export_too_large", 413)
    return files


def build_export(owner_id, selection):
    """Create a ZIP of the selected revisions, one blob at a time."""
    archive = TemporaryFile()
    try:
        with ZipFile(archive, "w") as bundle:
            for listed in selection:
                current = get_file(owner_id, listed.pk, content=True)
                _expected(current, listed.revision)
                bundle.writestr(ZipInfo(_name(current.name)), current.content)
        archive.seek(0)
    except BaseException:
        archive.close()
        raise
    return archive


def _name(value):
    name = unicodedata.normalize("NFC", value).strip()
    if (not 1 <= len(name) <= 255 or name in {".", ".."} or
            any(c in '/\\:<>"|?*' or unicodedata.category(c).startswith("C") for c in name)):
        raise WorkspaceProblem("bad_name", 422)
    return name


def _updated_content(data):
    if len(data) > MAX_FILE_BYTES:
        raise WorkspaceProblem("file_too_large", 413)
    try:
        text_indexed = "\x00" not in data.decode("utf-8")
    except UnicodeDecodeError:
        text_indexed = False
    return {"content": data, "size": len(data), "digest": sha256(data).hexdigest(),
            "text_indexed": text_indexed}


def _expected(file, revision):
    if file.revision != revision:
        raise WorkspaceProblem("changed_file", 409)


@transaction.atomic
def create_file(owner_id, name, data):
    name = _name(name)
    attributes = _updated_content(data)
    lock_owner(owner_id)
    existing = _files(owner_id).filter(name=name).first()
    if existing:
        if existing.digest == attributes["digest"]:
            return existing, False
        raise WorkspaceProblem("name_taken", 409)
    used = used_by(owner_id)
    check_growth(owner_id, used, used + len(data))
    return WorkspaceFile.objects.create(owner_id=owner_id, name=name, **attributes), True


@transaction.atomic
def create_attachments(owner_id, attachments):
    """Persist the validated originals together, including their quota charges."""
    saved = []
    for name, content, mime_type in attachments:
        row, created = create_file(owner_id, name, content)
        saved.append({"file": metadata(row), "mime_type": mime_type, "created": created})
    return saved, quota(owner_id)


@transaction.atomic
def update_file(owner_id, file_id, revision, data):
    attributes = _updated_content(data)
    lock_owner(owner_id)
    file = get_file(owner_id, file_id, content=True)
    _expected(file, revision)
    if file.digest == attributes["digest"]:
        return file
    used = used_by(owner_id)
    check_growth(owner_id, used, used + len(data) - file.previous_size)
    file.previous_content = file.content
    file.previous_size = file.size
    file.previous_digest = file.digest
    for name, value in attributes.items():
        setattr(file, name, value)
    file.revision += 1
    file.save(update_fields=[*attributes, "previous_content", "previous_size", "previous_digest",
                             "revision", "updated_at"])
    return file


@transaction.atomic
def rename_file(owner_id, file_id, revision, name):
    name = _name(name)
    lock_owner(owner_id)
    file = get_file(owner_id, file_id)
    _expected(file, revision)
    if file.name == name:
        return file
    if _files(owner_id).filter(name=name).exists():
        raise WorkspaceProblem("name_taken", 409)
    file.name = name
    file.revision += 1
    file.save(update_fields=["name", "revision", "updated_at"])
    return file


@transaction.atomic
def restore_file(owner_id, file_id, revision):
    lock_owner(owner_id)
    file = get_file(owner_id, file_id, content=True, previous=True)
    _expected(file, revision)
    if not file.previous_digest:
        raise WorkspaceProblem("no_previous", 409)
    previous = file.previous_content
    file.previous_content = file.content
    file.previous_digest = file.digest
    file.previous_size = file.size
    attributes = _updated_content(previous)
    for name, value in attributes.items():
        setattr(file, name, value)
    file.revision += 1
    file.save(update_fields=[*attributes, "previous_content", "previous_digest", "previous_size",
                             "revision", "updated_at"])
    return file


def _delete_claim(owner_id, file_id, revision):
    return [str(owner_id), str(file_id), revision]


def delete_confirmation(owner_id, file_id, revision):
    file = get_file(owner_id, file_id)
    _expected(file, revision)
    return signing.dumps(_delete_claim(owner_id, file.pk, revision), salt=DELETE_SALT)


@transaction.atomic
def delete_file(owner_id, file_id, revision, confirmation):
    lock_owner(owner_id)
    file = get_file(owner_id, file_id)
    _expected(file, revision)
    try:
        claim = signing.loads(confirmation, salt=DELETE_SALT, max_age=300)
    except signing.BadSignature:
        claim = None
    if claim != _delete_claim(owner_id, file.pk, revision):
        raise WorkspaceProblem("confirmation_required", 403)
    file.delete()
    return {"deleted": str(file_id)}
