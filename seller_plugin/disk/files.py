"""File operations on the signed-in account. File names never become host paths."""
from dataclasses import dataclass
from hashlib import sha256
from tempfile import TemporaryFile
from unicodedata import category, normalize
from uuid import UUID
from zipfile import ZipFile

from django.db.models import BinaryField, Case, F, When

from ..models import ScriptSchedule, WorkspaceFile
from ..workspace_contract import MAX_EXPORT_BYTES, MAX_EXPORT_FILES
from .ledger import DiskError, locked, write_budget

MAX_FILE_BYTES = 8 << 20
PAGE = 50


def filename(raw):
    value = normalize("NFC", raw).strip()
    if not value or len(value) > 255 or value in {".", ".."}:
        raise DiskError("bad_name")
    if any(c in '<>:"/\\|?*' or category(c)[0] == "C" for c in value):
        raise DiskError("bad_name")
    return value


def describe(row):
    return dict(id=str(row.pk), name=row.name, revision=row.revision,
                sha256=row.digest, size=row.size, updated_at=row.updated_at.isoformat(),
                previous_size=row.previous_size, has_previous=bool(row.previous_digest))


def _text(data):
    if b"\0" in data:
        return None
    try:
        return data.decode()
    except UnicodeDecodeError:
        return None


def _assign(row, data):
    if len(data) > MAX_FILE_BYTES:
        raise DiskError("file_too_large", 413)
    row.content = data
    row.size = len(data)
    row.digest = sha256(data).hexdigest()
    row.text_indexed = _text(data) is not None


def _keys(values):
    if not isinstance(values, list) or not 1 <= len(values) <= MAX_EXPORT_FILES:
        raise DiskError("invalid_export_selection")
    try:
        parsed = {UUID(value) for value in values if isinstance(value, str) and len(value) == 36}
    except ValueError:
        raise DiskError("invalid_export_selection") from None
    if len(values) != len(parsed):
        raise DiskError("invalid_export_selection")
    return parsed


@dataclass(frozen=True)
class Disk:
    owner: int

    @property
    def rows(self):
        return WorkspaceFile.objects.filter(owner_id=self.owner).order_by("name", "pk")

    def get(self, key, *, revision=None, current=False, previous=False):
        query = self.rows
        if not current:
            query = query.defer("content")
        if not previous:
            query = query.defer("previous_content")
        item = query.filter(pk=key).first()
        if item is None:
            raise DiskError("file_missing", 404)
        if revision is not None and (type(revision) is not int or item.revision != revision):
            raise DiskError("changed_file", 409)
        return item

    def listing(self, query, page):
        skip = (page - 1) * PAGE
        needle = normalize("NFC", query.strip()).casefold()
        rows = self.rows.defer("previous_content", "content")
        if not needle:
            batch = list(rows[skip:skip + PAGE + 1])
        else:
            # Stream searchable bytes without keeping blobs or issuing one query per match.
            searchable = Case(When(text_indexed=True, then=F("content")), output_field=BinaryField())
            stream = self.rows.values_list("pk", "name", searchable).iterator(chunk_size=1)
            keys = []
            for key, name, data in stream:
                if needle not in name.casefold():
                    if not data or needle not in normalize("NFC", _text(bytes(data)) or "").casefold():
                        continue
                if skip:
                    skip -= 1
                else:
                    keys.append(key)
                    if len(keys) > PAGE:
                        break
            batch = list(rows.filter(pk__in=keys))
        return batch[:PAGE], len(batch) > PAGE

    def _insert(self, name, data):
        proposed = WorkspaceFile(owner_id=self.owner, name=filename(name))
        _assign(proposed, data)
        existing = self.rows.filter(name=proposed.name).defer("previous_content", "content").first()
        if not existing:
            proposed.save(force_insert=True)
            return proposed, True
        if existing.digest != proposed.digest:
            raise DiskError("name_taken", 409)
        return existing, False

    def create(self, name, data):
        with write_budget(self.owner):
            return self._insert(name, data)

    def attach(self, documents):
        with write_budget(self.owner):
            result = []
            for name, data, mime in documents:
                row, fresh = self._insert(name, data)
                result.append(dict(file=describe(row), created=fresh, mime_type=mime))
            return result

    def change(self, key, revision, operation, value=None):
        if type(revision) is not int or revision < 1:
            raise DiskError("invalid_request")
        charged = operation == "update"
        with (write_budget if charged else locked)(self.owner):
            row = self.get(key, revision=revision, current=operation in ("update", "restore"),
                           previous=operation == "restore")
            if operation == "delete":
                # In schema 0012 a cascade would delete history outside the requested file.
                if ScriptSchedule.objects.filter(file_id=row.pk).exists():
                    raise DiskError("file_in_use", 409)
                # Both revisions belong to this single owner-scoped record.
                deleted = str(row.pk)
                row.delete()
                return deleted
            if operation == "rename":
                name = filename(value)
                if name == row.name:
                    return row
                if self.rows.filter(name=name).exists():
                    raise DiskError("name_taken", 409)
                row.name = name
                fields = ["name"]
            elif operation in ("update", "restore"):
                if operation == "restore":
                    if row.previous_content is None:
                        raise DiskError("no_previous", 409)
                    value = bytes(row.previous_content)
                elif value == row.content:
                    return row
                row.previous_content, row.previous_size, row.previous_digest = row.content, row.size, row.digest
                _assign(row, value)
                fields = ["previous_content", "previous_digest", "previous_size",
                          "content", "digest", "size", "text_indexed"]
            else:
                raise DiskError("invalid_request")
            row.revision += 1
            row.save(update_fields=[*fields, "revision", "updated_at"])
            return row

    def selection(self, values):
        ids = _keys(values)
        items = list(self.rows.filter(pk__in=ids).defer("content", "previous_content"))
        if len(items) != len(ids):
            raise DiskError("file_missing", 404)
        if sum(item.size for item in items) > MAX_EXPORT_BYTES:
            raise DiskError("export_too_large", 413)
        return items

    def archive(self, items):
        out = TemporaryFile()
        try:
            with ZipFile(out, mode="w") as archive:
                for ref in items:
                    row = self.get(ref.pk, revision=ref.revision, current=True)
                    archive.writestr(filename(row.name), bytes(row.content))
            out.seek(0)
            return out
        except BaseException:
            out.close()
            raise
