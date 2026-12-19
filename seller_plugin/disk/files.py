"""File operations on the signed-in account. File names never become host paths."""
from dataclasses import dataclass
from tempfile import TemporaryFile
from unicodedata import category, normalize
from uuid import UUID
from zipfile import ZipFile, ZipInfo

from django.db import connection

from ..models import ScriptSchedule, WorkspaceFile
from . import blocks
from .ledger import DiskError, capacity, locked, quota, write_budget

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


def _keys(values):
    if not isinstance(values, list) or not values:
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

    def transfer_capacity(self):
        # Even with a lowered quota the client may retry a file already stored.
        largest = self.rows.order_by("-size").values_list("size", flat=True).first()
        return max(capacity(self.owner), largest or 0)

    def get(self, key, *, revision=None):
        item = self.rows.filter(pk=key).first()
        if item is None:
            raise DiskError("file_missing", 404)
        if revision is not None and (type(revision) is not int or item.revision != revision):
            raise DiskError("changed_file", 409)
        return item

    def listing(self, query, page):
        skip = (page - 1) * PAGE
        needle = normalize("NFC", query.strip()).casefold()
        rows = self.rows
        if not needle:
            batch = list(rows[skip:skip + PAGE + 1])
        else:
            keys = []
            for row in rows.iterator(chunk_size=PAGE):
                if needle not in row.name.casefold() and not blocks.contains(row, needle):
                    continue
                if skip:
                    skip -= 1
                else:
                    keys.append(row.pk)
                    if len(keys) > PAGE:
                        break
            batch = list(rows.filter(pk__in=keys))
        return batch[:PAGE], len(batch) > PAGE

    def _insert(self, name, data, remaining):
        name = filename(name)
        existing = self.rows.filter(name=name).first()
        stream = blocks.source(data)
        # Exact retries are free even if the administrator lowered the quota.
        size, digest, indexed = blocks.scan(stream, max(remaining, existing.size if existing else 0))
        if existing:
            if existing.digest != digest:
                raise DiskError("name_taken", 409)
            return existing, False
        row = WorkspaceFile.objects.create(
            owner_id=self.owner, name=name, size=size, digest=digest, text_indexed=indexed,
        )
        blocks.save(row, stream)
        return row, True

    def create(self, name, data):
        with write_budget(self.owner):
            return self._insert(name, data, quota(self.owner)["remaining_bytes"])

    def attach(self, documents):
        with write_budget(self.owner):
            result = []
            remaining = quota(self.owner)["remaining_bytes"]
            for name, data, mime in documents:
                row, fresh = self._insert(name, data, remaining)
                if fresh:
                    remaining -= row.size
                result.append(dict(file=describe(row), created=fresh, mime_type=mime))
            return result

    def change(self, key, revision, operation, value=None):
        if type(revision) is not int or revision < 1:
            raise DiskError("invalid_request")
        charged = operation == "update"
        with (write_budget if charged else locked)(self.owner):
            row = self.get(key, revision=revision)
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
                old = row.size, row.digest, row.text_indexed
                obsolete = row.previous_digest
                if operation == "restore":
                    if not obsolete:
                        raise DiskError("no_previous", 409)
                    row.size, row.digest, row.text_indexed = (
                        row.previous_size, row.previous_digest, row.previous_text_indexed)
                else:
                    stream = blocks.source(value)
                    available = quota(self.owner)["remaining_bytes"] + row.previous_size
                    proposed = blocks.scan(stream, max(available, row.size))
                    if proposed[1] == row.digest:
                        return row
                    if proposed[0] > available:
                        raise DiskError("quota_exceeded", 413)
                    row.size, row.digest, row.text_indexed = proposed
                    if row.digest != obsolete:
                        if obsolete:
                            row.workspaceblock_set.filter(digest=obsolete).delete()
                        blocks.save(row, stream)
                row.previous_size, row.previous_digest, row.previous_text_indexed = old
                fields = ["previous_text_indexed", "previous_digest", "previous_size",
                          "digest", "size", "text_indexed"]
            else:
                raise DiskError("invalid_request")
            row.revision += 1
            row.save(update_fields=[*fields, "revision", "updated_at"])
            return row

    def selection(self, values):
        ids = list(_keys(values))
        # Query batches follow the database driver's parameter budget.
        batch = max(1, (connection.features.max_query_params or (len(ids) + 1)) - 1)
        items = []
        for start in range(0, len(ids), batch):
            items.extend(self.rows.filter(pk__in=ids[start:start + batch]))
        if len(items) != len(ids):
            raise DiskError("file_missing", 404)
        return sorted(items, key=lambda row: (row.name, row.pk))

    def archive(self, items, *, payload_offsets=None):
        out = TemporaryFile()
        try:
            with ZipFile(out, mode="w", allowZip64=True) as archive:
                for ref in items:
                    row = self.get(ref.pk, revision=ref.revision)
                    # Keep the stored ZIP deterministic across HTTP and MCP reads.
                    info = ZipInfo(filename(row.name), date_time=(1980, 1, 1, 0, 0, 0))
                    with archive.open(info, "w", force_zip64=True) as entry:
                        if payload_offsets is not None:
                            payload_offsets.append(out.tell())
                        for part in blocks.parts(row):
                            entry.write(part)
            out.seek(0)
            return out
        except BaseException:
            out.close()
            raise
