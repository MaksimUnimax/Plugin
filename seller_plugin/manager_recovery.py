"""Coordinate provider calls and recovery for a shared SQLite database."""

from contextlib import contextmanager
import fcntl
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import ManagerAttempt, ManagerTurn


class RecoveryBusy(Exception):
    """At least one process is still using the attempt ledger."""


@contextmanager
def attempt_guard(*, recovery=False):
    database = Path(settings.DATABASES["default"]["NAME"]).resolve()
    path = database.with_name(database.name + ".manager-attempts.lock")
    with path.open("ab") as lock:
        flags = fcntl.LOCK_EX | fcntl.LOCK_NB if recovery else fcntl.LOCK_SH
        try:
            fcntl.flock(lock, flags)
        except BlockingIOError as exc:
            raise RecoveryBusy from exc
        yield


def recover_pending_attempts():
    with attempt_guard(recovery=True), transaction.atomic():
        attempts = ManagerAttempt.objects.filter(status="pending", turn_id__isnull=False)
        turn_ids = list(attempts.values_list("turn_id", flat=True))
        recovered = {
            "status": "unconfirmed",
            "error": "provider_unconfirmed",
            "finished_at": timezone.now(),
        }
        ManagerTurn.objects.filter(pk__in=turn_ids, status="pending").update(**recovered)
        # Keep reservations and any recorded provider metadata for reconciliation.
        return attempts.update(**recovered)
