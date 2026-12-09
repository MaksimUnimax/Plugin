from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from seller_plugin.manager_recovery import RecoveryBusy, recover_pending_attempts


class Command(BaseCommand):
    help = "Close interrupted Sellrum manager attempts without retrying or releasing reservations."

    def handle(self, *args, **options):
        if not settings.MANAGER_DATA_ALLOWED:
            raise CommandError("Manager data access is disabled.")
        try:
            count = recover_pending_attempts()
        except RecoveryBusy as exc:
            raise CommandError("Manager attempts are still active. No rows were changed.") from exc
        self.stdout.write(f"Recovered interrupted manager attempts: {count}")
