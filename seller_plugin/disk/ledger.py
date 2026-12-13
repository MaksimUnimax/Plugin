"""One byte budget per account, shared by every writer."""
from contextlib import contextmanager
import json

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import F, Sum

from ..models import PersonalScript, ScriptSchedule, ScriptVersion, WorkspaceFile, WorkspaceQuota


class Fault(Exception):
    def __init__(self, code, status=409):
        self.code, self.status = code, status
        super().__init__(code)


class DiskError(Fault):
    def __init__(self, code, status=422):
        super().__init__(code, status)


def can_manage_quota(user):
    return bool(user.is_active and user.is_staff and user.has_perm("seller_plugin.change_workspacequota"))


def _result_bytes(value):
    if value is None:
        return 0
    serialized = json.dumps(value, separators=(",", ":"), ensure_ascii=False)
    return len(serialized.encode())


def _other_bytes(account):
    # Existing customer data remains chargeable even on a files-only connection.
    versions = ScriptVersion.objects.filter(script__owner_id=account).values_list("source", "preview_result")
    saved = PersonalScript.objects.filter(owner_id=account).values_list("last_run_result", flat=True)
    total = sum(_result_bytes(item) for item in saved.iterator())
    for source, preview in versions.iterator():
        total += len(source.encode()) + _result_bytes(preview)
    stored = ScriptSchedule.objects.filter(script__owner_id=account).values_list("inputs", "state")
    for inputs, state in stored.iterator():
        total += _result_bytes(inputs) + _result_bytes(state)
    return total


def usage(account):
    sizes = WorkspaceFile.objects.filter(owner_id=account).aggregate(
        total=Sum(F("size") + F("previous_size"), default=0))
    return sizes["total"] + _other_bytes(account)


def capacity(account):
    limits = WorkspaceQuota.objects.filter(owner_id=account).values_list("limit_bytes", flat=True)
    return next(iter(limits), settings.WORKSPACE_DEFAULT_BYTES)


def quota(account):
    maximum, occupied = capacity(account), usage(account)
    return dict(limit_bytes=maximum, used_bytes=occupied, remaining_bytes=max(maximum - occupied, 0))


@contextmanager
def locked(account):
    # SQLite uses BEGIN IMMEDIATE. Other supported backends lock the owner row.
    with transaction.atomic():
        get_user_model().objects.select_for_update().values_list("pk", flat=True).get(pk=account)
        yield


@contextmanager
def write_budget(account):
    """Charge the actual net change. The transaction also rolls back earlier batch items."""
    with locked(account):
        before = usage(account)
        yield
        after = usage(account)
        if after > before and after > capacity(account):
            raise DiskError("quota_exceeded", 413)


def set_quota(owner_id, amount, *, expected=None):
    if amount is not None and (type(amount) is not int or amount not in range(1 << 63)):
        raise DiskError("invalid_limit")
    with locked(owner_id):
        if expected is not None and expected != capacity(owner_id):
            raise DiskError("changed_limit", 409)
        if amount is not None:
            WorkspaceQuota.objects.update_or_create(owner_id=owner_id, defaults=dict(limit_bytes=amount))
        else:
            WorkspaceQuota.objects.filter(owner_id=owner_id).delete()
        return quota(owner_id)
