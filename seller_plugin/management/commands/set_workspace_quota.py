from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from seller_plugin.workspace import set_quota, WorkspaceProblem


class Command(BaseCommand):
    help = "Set an account's workspace quota in bytes on the server."

    def add_arguments(self, parser):
        parser.add_argument("account_id", type=int)
        parser.add_argument("bytes", type=int)

    def handle(self, *args, **options):
        owner_id, amount = options["account_id"], options["bytes"]
        try:
            info = set_quota(owner_id, amount)
        except WorkspaceProblem:
            raise CommandError("Invalid byte limit") from None
        except get_user_model().DoesNotExist:
            raise CommandError("Account missing") from None
        self.stdout.write(f"limit={info['limit_bytes']} used={info['used_bytes']} remaining={info['remaining_bytes']}")
