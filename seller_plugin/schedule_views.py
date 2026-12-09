"""Owner-scoped cabinet and Stage entry points for one-time calculations."""

import os
from uuid import UUID

from django.conf import settings
from django.db import transaction
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from . import ozon_schedule_source, permissions, scheduled_scripts, work_scripts, workspace
from .market_access import OZON_FINANCE_ACCRUALS
from .models import ScriptVersion, StageIdentity
from .sandbox import authenticate_stage, read_calculation_fields, record_stage_success

FIELDS = {"version", "input_file_id", "input_revision", "scheduled_at", "latest_start"}
OZON_FIELDS = {"version", "key_id", "day", "scheduled_at", "latest_start"}
DAILY_OZON_FIELDS = OZON_FIELDS - {"day"}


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


def _enqueue_ozon(owner_id, script_id, identity_id, values):
    return scheduled_scripts.enqueue_ozon(
        owner_id, script_id, _number(values["version"]), identity_id, _uuid(values["key_id"]),
        ozon_schedule_source.parse_day(values["day"]), scheduled_scripts.parse_time(values["scheduled_at"]),
        scheduled_scripts.parse_time(values["latest_start"]),
    )


def _enqueue_daily_ozon(owner_id, script_id, identity_id, values):
    return scheduled_scripts.enqueue_daily_ozon(
        owner_id, script_id, _number(values["version"]), identity_id, _uuid(values["key_id"]),
        scheduled_scripts.parse_time(values["scheduled_at"]), scheduled_scripts.parse_time(values["latest_start"]),
    )


def _cabinet_identity(owner_id):
    if not settings.STAGE_LINK_ENABLED:
        return None
    return StageIdentity.objects.filter(owner_id=owner_id, issuer=settings.STAGE_OIDC_ISSUER).values_list(
        "pk", flat=True,
    ).first()


def cabinet_ozon_stores(owner_id):
    identity_id = _cabinet_identity(owner_id)
    if identity_id is None:
        return []
    return [
        connection for connection in permissions.list_stage_permissions(owner_id, identity_id)
        if OZON_FINANCE_ACCRUALS in connection["read"]
    ]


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
    if action == "stop_daily_ozon":
        return scheduled_scripts.stop_daily_ozon(owner_id, script_id, _uuid(values.get("daily_schedule_id")))

    try:
        payload = {
            "version": int(values.get("version", "")),
            "scheduled_at": values.get("scheduled_at", "") + "+05:00",
            "latest_start": values.get("latest_start", "") + "+05:00",
        }
        if action == "schedule":
            file_id, revision = values.get("input_file", "").split(":", 1)
            payload.update(input_file_id=file_id, input_revision=int(revision))
    except ValueError:
        raise work_scripts.ScriptProblem("invalid_schedule", 422) from None
    if action in {"schedule_ozon", "schedule_daily_ozon"}:
        identity_id = _cabinet_identity(owner_id)
        if identity_id is None:
            raise permissions.AccessDenied("stage_link_required")
        payload["key_id"] = values.get("key_id")
        if action == "schedule_daily_ozon":
            return _enqueue_daily_ozon(owner_id, script_id, identity_id, payload)
        payload["day"] = values.get("day")
        return _enqueue_ozon(owner_id, script_id, identity_id, payload)
    return _enqueue(owner_id, script_id, payload)


def _json(run):
    values = {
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
    if run.daily_schedule_id is not None:
        values["daily_schedule_id"] = run.daily_schedule_id
    if run.ozon_source is not None:
        values["source"] = {
            "provider": "ozon_seller", "key_id": run.ozon_source["key_id"], "day": run.ozon_source["date"],
        }
    return values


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


@csrf_exempt  # Authenticated loopback Stage gateway.
@never_cache
@require_POST
@record_stage_success
def stage_ozon_schedule(request, script_id):
    try:
        owner_id = authenticate_stage(request)
        values = read_calculation_fields(request, OZON_FIELDS)
        return JsonResponse(_json(_enqueue_ozon(owner_id, script_id, request._stage_identity_id, values)))
    except permissions.AccessDenied as error:
        return JsonResponse({"error": error.code}, status=error.http_status)
    except work_scripts.ScriptProblem as error:
        return JsonResponse({"error": error.code}, status=error.status)


def _daily_json(plan):
    return {
        "id": plan.id,
        "script_id": plan.script_id,
        "version": plan.version,
        "key_id": plan.ozon_source["key_id"],
        "first_at": plan.first_at,
        "next_at": plan.next_at,
        "next_deadline": plan.next_at + plan.window,
        "skipped": plan.skipped,
        "stopped_at": plan.stopped_at,
        "error_code": plan.error_code,
    }


@csrf_exempt  # Authenticated loopback Stage gateway.
@never_cache
@require_http_methods(["GET", "POST"])
@record_stage_success
def stage_daily_ozon(request, script_id):
    try:
        owner_id = authenticate_stage(request)
        if request.method == "GET":
            return JsonResponse({"schedules": [_daily_json(plan) for plan in scheduled_scripts.list_daily_ozon(owner_id, script_id)]})
        values = read_calculation_fields(request, DAILY_OZON_FIELDS)
        return JsonResponse(_daily_json(_enqueue_daily_ozon(owner_id, script_id, request._stage_identity_id, values)))
    except permissions.AccessDenied as error:
        return JsonResponse({"error": error.code}, status=error.http_status)
    except work_scripts.ScriptProblem as error:
        return JsonResponse({"error": error.code}, status=error.status)


@csrf_exempt  # Authenticated loopback Stage gateway.
@never_cache
@require_POST
@record_stage_success
def stage_stop_daily_ozon(request, script_id, schedule_id):
    try:
        owner_id = authenticate_stage(request)
        read_calculation_fields(request, set())
        return JsonResponse(_daily_json(scheduled_scripts.stop_daily_ozon(owner_id, script_id, schedule_id)))
    except permissions.AccessDenied as error:
        return JsonResponse({"error": error.code}, status=error.http_status)
    except work_scripts.ScriptProblem as error:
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
