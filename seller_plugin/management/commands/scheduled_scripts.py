import json
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError

from seller_plugin import scheduled_scripts, work_scripts, workspace


class Command(BaseCommand):
    help = "Enqueue, cancel, or process one approved calculation on saved workspace data."

    def add_arguments(self, parser):
        actions = parser.add_subparsers(dest="action", required=True)
        enqueue = actions.add_parser("enqueue")
        enqueue.add_argument("owner_id", type=int)
        enqueue.add_argument("script_id", type=UUID)
        enqueue.add_argument("version", type=int)
        enqueue.add_argument("input_file_id", type=UUID)
        enqueue.add_argument("input_revision", type=int)
        enqueue.add_argument("scheduled_at")
        enqueue.add_argument("latest_start")
        cancel = actions.add_parser("cancel")
        cancel.add_argument("owner_id", type=int)
        cancel.add_argument("run_id", type=UUID)
        actions.add_parser("work")

    def handle(self, *args, **options):
        action = options["action"]
        try:
            if action == "enqueue":
                run = scheduled_scripts.enqueue(
                    options["owner_id"], options["script_id"], options["version"], options["input_file_id"],
                    options["input_revision"], scheduled_scripts.parse_time(options["scheduled_at"]),
                    scheduled_scripts.parse_time(options["latest_start"]),
                )
            elif action == "cancel":
                scheduled_scripts.cancel(options["owner_id"], options["run_id"])
                self.stdout.write(json.dumps({"status": "cancelled", "id": str(options["run_id"])}))
                return
            else:
                run = scheduled_scripts.run_once()
        except (ValueError, work_scripts.ScriptProblem, workspace.WorkspaceProblem) as error:
            raise CommandError(getattr(error, "code", str(error))) from None
        if run is None:
            self.stdout.write(json.dumps({"status": "idle"}))
        else:
            self.stdout.write(json.dumps({
                "id": str(run.id),
                "status": run.status,
                "error": run.error_code,
                "result_file_id": str(run.result_file_id) if run.result_file_id else None,
            }))
