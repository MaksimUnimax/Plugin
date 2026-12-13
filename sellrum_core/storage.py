"""Script adapters for the same disk and byte budget used by MCP and the cabinet."""
import json

from seller_plugin.disk.files import Disk, describe as metadata, filename as _name
from seller_plugin.disk.ledger import DiskError as WorkspaceProblem, quota, write_budget as change
from .context import uid


def encode(obj):
    return json.dumps(obj, allow_nan=False, ensure_ascii=False, separators=(",", ":")).encode()


def _expected(row, revision):
    if row.revision != revision:
        raise WorkspaceProblem("changed_file", 409)
    return row


def get_file(owner, file_id, *, content=False, previous=False):
    return Disk(owner).get(uid(file_id), current=content, previous=previous)


def list_files(owner, query, page):
    return Disk(owner).listing(query, page)


def create_file(owner, name, data):
    return Disk(owner).create(name, data)


def update_file(owner, file_id, revision, data):
    return Disk(owner).change(uid(file_id), revision, "update", data)
