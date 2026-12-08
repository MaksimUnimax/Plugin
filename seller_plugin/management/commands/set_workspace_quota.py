from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from seller_plugin.models import WorkspaceQuota
from seller_plugin.workspace import lock_owner, quota


class Command(BaseCommand):
    help = "Set an account's workspace quota in bytes on the server."

    def add_arguments(self, parser):
        parser.add_argument("account_id", type=int)
        parser.add_argument("bytes", type=int)

    @transaction.atomic
    def handle(self, *args, **options):
        owner_id, amount = options["account_id"], options["bytes"]
        if not 0 <= amount <= 2**63 - 1:
            raise CommandError("Invalid byte limit")
        try:
            lock_owner(owner_id)
        except get_user_model().DoesNotExist:
            raise CommandError("Account missing") from None
        WorkspaceQuota.objects.update_or_create(owner_id=owner_id, defaults={"limit_bytes": amount})
        info = quota(owner_id)
        self.stdout.write(f"limit={info['limit_bytes']} used={info['used_bytes']} remaining={info['remaining_bytes']}")
