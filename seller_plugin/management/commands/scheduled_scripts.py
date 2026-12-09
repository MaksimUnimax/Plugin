import json
import time
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections

from seller_plugin import ozon_schedule_source, permissions, scheduled_scripts, work_scripts, workspace


class Command(BaseCommand):
    help = "Enqueue, cancel, or process scheduled calculations."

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
        ozon = actions.add_parser("enqueue-ozon")
        ozon.add_argument("owner_id", type=int)
        ozon.add_argument("script_id", type=UUID)
        ozon.add_argument("version", type=int)
        ozon.add_argument("identity_id", type=int)
        ozon.add_argument("key_id", type=UUID)
        ozon.add_argument("day")
        ozon.add_argument("scheduled_at")
        ozon.add_argument("latest_start")
        cancel = actions.add_parser("cancel")
        cancel.add_argument("owner_id", type=int)
        cancel.add_argument("run_id", type=UUID)
        actions.add_parser("work")
        serve = actions.add_parser("serve")
        serve.add_argument("--poll-interval", type=int, default=2)

    def handle(self, *args, **options):
        action = options["action"]
        if action == "serve":
            self._serve(options["poll_interval"])
            return
        try:
            if action == "enqueue":
                run = scheduled_scripts.enqueue(
                    options["owner_id"], options["script_id"], options["version"], options["input_file_id"],
                    options["input_revision"], scheduled_scripts.parse_time(options["scheduled_at"]),
                    scheduled_scripts.parse_time(options["latest_start"]),
                )
            elif action == "enqueue-ozon":
                run = scheduled_scripts.enqueue_ozon(
                    options["owner_id"], options["script_id"], options["version"], options["identity_id"],
                    options["key_id"], ozon_schedule_source.parse_day(options["day"]),
                    scheduled_scripts.parse_time(options["scheduled_at"]),
                    scheduled_scripts.parse_time(options["latest_start"]),
                )
            elif action == "cancel":
                scheduled_scripts.cancel(options["owner_id"], options["run_id"])
                self.stdout.write(json.dumps({"status": "cancelled", "id": str(options["run_id"])}))
                return
            else:
                run = scheduled_scripts.run_once()
        except (ValueError, permissions.AccessDenied, work_scripts.ScriptProblem, workspace.WorkspaceProblem) as error:
            raise CommandError(getattr(error, "code", str(error))) from None
        self._write_run(run)

    def _serve(self, interval):
        if interval <= 0:
            raise CommandError("Poll interval must be positive.")
        self.stdout.write(json.dumps({"status": "ready"}))
        self.stdout.flush()
        while True:
            close_old_connections()
            if scheduled_scripts.has_ready_work():
                run = scheduled_scripts.run_once()
                if run is not None:
                    self._write_run(run)
                    self.stdout.flush()
            time.sleep(interval)

    def _write_run(self, run):
        if run is None:
            self.stdout.write(json.dumps({"status": "idle"}))
        else:
            self.stdout.write(json.dumps({
                "id": str(run.id),
                "status": run.status,
                "error": run.error_code,
                "result_file_id": str(run.result_file_id) if run.result_file_id else None,
            }))
