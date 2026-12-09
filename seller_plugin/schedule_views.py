"""Owner-scoped cabinet and Stage entry points for one-time calculations."""

import os
from uuid import UUID

from django.db import transaction
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from . import permissions, scheduled_scripts, work_scripts, workspace
from .models import ScriptVersion
from .sandbox import authenticate_stage, read_calculation_fields, record_stage_success

FIELDS = {"version", "input_file_id", "input_revision", "scheduled_at", "latest_start"}


def _number(value):
    if type(value) is not int or not 1 <= value <= 2147483647:
        raise work_scripts.ScriptProblem("invalid_schedule", 422)
    return value


def _uuid(value):
    try:
        return UUID(value)
    except (ValueError, AttributeError, TypeError):
        raise work_scripts.ScriptProblem("invalid_schedule", 422) from None


def _enqueue(owner_id, script_id, values):
    return scheduled_scripts.enqueue(
        owner_id, script_id, _number(values["version"]), _uuid(values["input_file_id"]),
        _number(values["input_revision"]), scheduled_scripts.parse_time(values["scheduled_at"]),
        scheduled_scripts.parse_time(values["latest_start"]),
    )


def _cancel(owner_id, script_id, run_id):
    run = scheduled_scripts.get_run(owner_id, script_id, run_id)
    scheduled_scripts.cancel(owner_id, run.id)
    run.refresh_from_db()
    return run


def cabinet_change(request, script_id, action):
    owner_id = request.user.pk
    values = request.POST
    if action == "cancel_scheduled":
        return _cancel(owner_id, script_id, _uuid(values.get("run_id")))

    try:
        file_id, revision = values.get("input_file", "").split(":", 1)
        payload = {
            "version": int(values.get("version", "")),
            "input_file_id": file_id,
            "input_revision": int(revision),
            "scheduled_at": values.get("scheduled_at", "") + "+05:00",
            "latest_start": values.get("latest_start", "") + "+05:00",
        }
    except ValueError:
        raise work_scripts.ScriptProblem("invalid_schedule", 422) from None
    return _enqueue(owner_id, script_id, payload)


def _json(run):
    return {
        "id": run.id,
        "script_id": run.script_id,
        "version": run.version,
        "input_file_id": run.input_file_id,
        "input_revision": run.input_revision,
        "scheduled_at": run.scheduled_at,
        "latest_start": run.latest_start,
        "status": run.status,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "result_file_id": run.result_file_id,
        "error_code": run.error_code,
    }


@csrf_exempt  # Authenticated loopback Stage gateway.
@never_cache
@require_http_methods(["GET", "POST"])
@record_stage_success
def stage_runs(request, script_id):
    try:
        owner_id = authenticate_stage(request)
        if request.method == "GET":
            return JsonResponse({"runs": [_json(run) for run in scheduled_scripts.list_runs(owner_id, script_id)]})
        return JsonResponse(_json(_enqueue(owner_id, script_id, read_calculation_fields(request, FIELDS))))
    except permissions.AccessDenied as error:
        return JsonResponse({"error": error.code}, status=error.http_status)
    except (work_scripts.ScriptProblem, workspace.WorkspaceProblem) as error:
        return JsonResponse({"error": error.code}, status=error.status)


@never_cache
@require_GET
@record_stage_success
def stage_run(request, script_id, run_id):
    try:
        owner_id = authenticate_stage(request)
        return JsonResponse(_json(scheduled_scripts.get_run(owner_id, script_id, run_id)))
    except permissions.AccessDenied as error:
        return JsonResponse({"error": error.code}, status=error.http_status)
    except work_scripts.ScriptProblem as error:
        return JsonResponse({"error": error.code}, status=error.status)


@csrf_exempt  # Authenticated loopback Stage gateway.
@never_cache
@require_POST
@record_stage_success
def stage_cancel(request, script_id, run_id):
    try:
        owner_id = authenticate_stage(request)
        read_calculation_fields(request, set())
        return JsonResponse(_json(_cancel(owner_id, script_id, run_id)))
    except permissions.AccessDenied as error:
        return JsonResponse({"error": error.code}, status=error.http_status)
    except work_scripts.ScriptProblem as error:
        return JsonResponse({"error": error.code}, status=error.status)

@csrf_exempt  # Authenticated loopback Stage gateway.
@never_cache
@require_POST
@record_stage_success
def stage_activate(request, script_id):
    try:
        owner_id = authenticate_stage(request)
        data = read_calculation_fields(request, {"version", "confirmed"})
        version = _number(data["version"])
        approval = os.environ.get("PLUGIN_STAGE_SCHEDULE_ACTIVATION_SCOPE")
        subject = request.headers.get("X-Plugin-Stage-Subject")
        if not approval or approval != f"{subject}:{script_id}:{version}" or data["confirmed"] is not True:
            raise permissions.AccessDenied("activation_not_approved", 403)
        with transaction.atomic():
            script = work_scripts.get_script(owner_id, script_id, lock=True)
            if not script.versions.filter(state=ScriptVersion.State.ACTIVE, number=version).exists():
                work_scripts.activate_draft(owner_id, script_id, version)
        return JsonResponse({"version": version})
    except permissions.AccessDenied as error:
        return JsonResponse({"error": error.code}, status=error.http_status)
    except work_scripts.ScriptProblem as error:
        return JsonResponse({"error": error.code}, status=error.status)
