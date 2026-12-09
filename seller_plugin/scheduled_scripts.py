"""Queue for approved sandbox calculations."""

from collections import Counter
import json
from datetime import timedelta, timezone as datetime_timezone

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from . import ozon_schedule_source, permissions, work_scripts, workspace
from .models import DailyOzonSchedule, ScheduledScriptRun, ScriptVersion
from .sandbox import MAX_REQUEST_BYTES

Status = ScheduledScriptRun.Status
RUN_TIMEOUT = timedelta(minutes=2)
DAY = timedelta(days=1)
KAZAKHSTAN_TIME = datetime_timezone(timedelta(hours=5))


def parse_time(value):
    try:
        parsed = parse_datetime(value) if isinstance(value, str) and len(value) <= 40 else None
    except ValueError:
        parsed = None
    if parsed is None or timezone.is_naive(parsed):
        raise work_scripts.ScriptProblem("invalid_run_window", 422)
    return parsed


def list_runs(owner_id, script_id):
    script = work_scripts.get_script(owner_id, script_id)
    return list(script.scheduled_runs.order_by("-scheduled_at", "id")[:50])


def get_run(owner_id, script_id, run_id):
    try:
        return ScheduledScriptRun.objects.get(script__owner_id=owner_id, script_id=script_id, pk=run_id)
    except ScheduledScriptRun.DoesNotExist:
        raise work_scripts.ScriptProblem("schedule_missing", 404) from None


def _require_owner(owner_id):
    if not get_user_model().objects.filter(pk=owner_id, is_active=True).exists():
        raise work_scripts.ScriptProblem("account_unavailable", 403)


def _require_active_version(script, version):
    if not script.versions.filter(
        number=version, state=ScriptVersion.State.ACTIVE, checked_at__isnull=False,
    ).exists():
        raise work_scripts.ScriptProblem("changed_version", 409)


def _require_input(file, revision):
    if file.revision != revision:
        raise workspace.WorkspaceProblem("changed_file", 409)
    if file.size > MAX_REQUEST_BYTES:
        raise workspace.WorkspaceProblem("too_large", 422)


def enqueue(owner_id, script_id, version, file_id, revision, scheduled_at, latest_start):
    return _enqueue(
        owner_id, script_id, version, scheduled_at, latest_start,
        file_id=file_id, revision=revision,
    )


def enqueue_ozon(owner_id, script_id, version, identity_id, key_id, day, scheduled_at, latest_start):
    source = ozon_schedule_source.describe(owner_id, identity_id, key_id, day)
    return _enqueue(owner_id, script_id, version, scheduled_at, latest_start, ozon_source=source)


@transaction.atomic
def _enqueue(owner_id, script_id, version, scheduled_at, latest_start, *, file_id=None, revision=None, ozon_source=None):
    _require_owner(owner_id)
    script = work_scripts.get_script(owner_id, script_id, lock=True)
    existing = script.scheduled_runs.filter(scheduled_at=scheduled_at).first()
    if existing is not None:
        if (existing.version, existing.input_file_id, existing.input_revision, existing.latest_start,
                existing.ozon_source) != (version, file_id, revision, latest_start, ozon_source):
            raise work_scripts.ScriptProblem("schedule_conflict", 409)
        return existing

    if not timezone.now() < scheduled_at < latest_start:
        raise work_scripts.ScriptProblem("invalid_run_window", 422)
    _require_active_version(script, version)
    if ozon_source is None:
        _require_input(workspace.get_file(owner_id, file_id), revision)
    return script.scheduled_runs.create(
        version=version, input_file_id=file_id, input_revision=revision,
        scheduled_at=scheduled_at, latest_start=latest_start, ozon_source=ozon_source,
    )


def _report_day(start_at):
    return start_at.astimezone(KAZAKHSTAN_TIME).date() - DAY


@transaction.atomic
def enqueue_daily_ozon(owner_id, script_id, version, identity_id, key_id, first_at, latest_start):
    _require_owner(owner_id)
    script = work_scripts.get_script(owner_id, script_id, lock=True)
    first_at = first_at.astimezone(datetime_timezone.utc)
    source = ozon_schedule_source.describe(owner_id, identity_id, key_id, _report_day(first_at))
    window = latest_start - first_at
    existing = script.daily_ozon_schedules.filter(first_at=first_at).first()
    if existing is not None:
        if (existing.version, existing.ozon_source, existing.window) != (version, source, window):
            raise work_scripts.ScriptProblem("schedule_conflict", 409)
        return existing

    if not timezone.now() < first_at < latest_start or window > DAY:
        raise work_scripts.ScriptProblem("invalid_run_window", 422)
    _require_active_version(script, version)
    return script.daily_ozon_schedules.create(
        version=version, ozon_source=source, first_at=first_at, next_at=first_at, window=window,
    )


def list_daily_ozon(owner_id, script_id):
    script = work_scripts.get_script(owner_id, script_id)
    return list(script.daily_ozon_schedules.order_by("-first_at", "id")[:50])


@transaction.atomic
def stop_daily_ozon(owner_id, script_id, schedule_id):
    schedule = DailyOzonSchedule.objects.select_for_update().filter(
        script__owner_id=owner_id, script_id=script_id, pk=schedule_id,
    ).first()
    if schedule is None:
        raise work_scripts.ScriptProblem("schedule_missing", 404)
    if schedule.stopped_at is None:
        schedule.stopped_at = timezone.now()
        schedule.save(update_fields=["stopped_at"])
    return schedule


def _materialize_daily_ozon(now, script_id, version):
    daily = DailyOzonSchedule.objects.select_for_update().filter(stopped_at__isnull=True, next_at__lte=now)
    if script_id is not None:
        daily = daily.filter(script_id=script_id, version=version)
    plan = daily.order_by("next_at", "id").first()
    if plan is None:
        return

    passed = (now - plan.next_at) // DAY
    slot = plan.next_at + passed * DAY
    deadline = slot + plan.window
    try:
        owner_id = plan.script.owner_id
        _require_owner(owner_id)
        script = work_scripts.get_script(owner_id, plan.script_id, lock=True)
        _require_active_version(script, plan.version)
        ozon_schedule_source.check_access(owner_id, plan.ozon_source)
        if now < deadline:
            if script.scheduled_runs.filter(scheduled_at=slot).exists():
                raise work_scripts.ScriptProblem("schedule_conflict", 409)
            script.scheduled_runs.create(
                daily_schedule=plan, version=plan.version, scheduled_at=slot, latest_start=deadline,
                ozon_source={**plan.ozon_source, "date": _report_day(slot).isoformat()},
            )
        else:
            passed += 1
    except (permissions.AccessDenied, work_scripts.ScriptProblem) as error:
        plan.stopped_at = now
        plan.error_code = error.code
        plan.save(update_fields=["stopped_at", "error_code"])
        return

    plan.skipped += passed
    plan.next_at = slot + DAY
    plan.save(update_fields=["skipped", "next_at"])


@transaction.atomic
def cancel(owner_id, run_id):
    updated = ScheduledScriptRun.objects.filter(
        script__owner_id=owner_id, pk=run_id, status=Status.PENDING,
    ).update(status=Status.CANCELLED, finished_at=timezone.now())
    if not updated:
        raise work_scripts.ScriptProblem("schedule_not_pending", 409)


@transaction.atomic
def _claim(script_id, version):
    now = timezone.now()
    all_runs = ScheduledScriptRun.objects
    runs = all_runs.filter(script_id=script_id, version=version) if script_id is not None else all_runs
    running = runs.filter(status=Status.RUNNING)
    running.filter(started_at__lte=now - RUN_TIMEOUT).update(
        status=Status.FAILED, error_code="interrupted", finished_at=now,
    )
    pending = runs.filter(status=Status.PENDING)
    pending.filter(daily_schedule__stopped_at__isnull=False).update(
        status=Status.CANCELLED, error_code="daily_schedule_stopped", finished_at=now,
    )
    expired = pending.filter(latest_start__lte=now)
    missed_by_schedule = Counter(
        expired.filter(daily_schedule__isnull=False).values_list("daily_schedule_id", flat=True)
    )
    expired.update(status=Status.FAILED, error_code="missed_window", finished_at=now)
    for schedule_id, missed in missed_by_schedule.items():
        DailyOzonSchedule.objects.filter(pk=schedule_id).update(skipped=F("skipped") + missed)
    if all_runs.filter(status=Status.RUNNING).exists():
        return None
    _materialize_daily_ozon(now, script_id, version)
    run = pending.select_related("script").filter(scheduled_at__lte=now).order_by("scheduled_at", "id").first()
    if run is not None:
        run.status = Status.RUNNING
        run.started_at = now
        run.save(update_fields=["status", "started_at"])
    return run


def _load_input(run, owner_id):
    file = workspace.get_file(owner_id, run.input_file_id, content=True)
    _require_input(file, run.input_revision)
    try:
        data = json.loads(file.content)
    except (ValueError, RecursionError):
        raise workspace.WorkspaceProblem("bad_input", 422) from None
    if not isinstance(data, dict):
        raise workspace.WorkspaceProblem("bad_input", 422)
    return data


@transaction.atomic
def _publish(run, owner_id, result, source_meta):
    current = ScheduledScriptRun.objects.select_for_update().get(pk=run.pk)
    if current.status != Status.RUNNING:
        return
    if current.daily_schedule_id is not None:
        plan = DailyOzonSchedule.objects.select_for_update().get(pk=current.daily_schedule_id)
        if plan.stopped_at is not None:
            current.status = Status.CANCELLED
            current.error_code = "daily_schedule_stopped"
            current.finished_at = timezone.now()
            current.save(update_fields=["status", "error_code", "finished_at"])
            return
    _require_owner(owner_id)
    script = work_scripts.get_script(owner_id, run.script_id, lock=True)
    _require_active_version(script, run.version)
    if run.ozon_source is not None:
        ozon_schedule_source.check_access(owner_id, run.ozon_source)
        ozon_schedule_source.ensure_fresh(run.started_at + RUN_TIMEOUT)
    work_scripts.save_active_result(owner_id, run.script_id, run.version, result)
    name = f"scheduled-report-{run.id}.json"
    document = {
        "run_id": str(run.id),
        "script_id": str(run.script_id),
        "version": run.version,
    }
    if run.daily_schedule_id is not None:
        document["daily_schedule_id"] = str(run.daily_schedule_id)
    if source_meta is None:
        document["source_file_id"] = str(run.input_file_id)
        document["source_file_revision"] = run.input_revision
    else:
        document["source"] = source_meta
    document.update(
        scheduled_at=run.scheduled_at.isoformat(),
        started_at=run.started_at.isoformat(),
        result=result,
    )
    file, _ = workspace.create_file(owner_id, name, json.dumps(document, ensure_ascii=False).encode("utf-8"))
    current.result_file_id = file.id
    current.status = Status.SUCCEEDED
    current.finished_at = timezone.now()
    current.save(update_fields=["result_file_id", "status", "finished_at"])


def has_ready_work():
    now = timezone.now()
    return ScheduledScriptRun.objects.filter(
        Q(status=Status.PENDING, scheduled_at__lte=now)
        | Q(status=Status.RUNNING, started_at__lte=now - RUN_TIMEOUT),
    ).exists() or DailyOzonSchedule.objects.filter(stopped_at__isnull=True, next_at__lte=now).exists()


def run_once(*, script_id=None, version=None):
    run = _claim(script_id, version)
    if run is None:
        return None
    owner_id = run.script.owner_id
    if run.daily_schedule_id is not None and DailyOzonSchedule.objects.filter(
        pk=run.daily_schedule_id, stopped_at__isnull=False,
    ).exists():
        ScheduledScriptRun.objects.filter(pk=run.pk, status=Status.RUNNING).update(
            status=Status.CANCELLED, error_code="daily_schedule_stopped", finished_at=timezone.now(),
        )
        run.refresh_from_db()
        return run
    try:
        _require_owner(owner_id)
        source_meta = None
        if run.ozon_source is None:
            data = _load_input(run, owner_id)
        else:
            _require_active_version(run.script, run.version)
            data, source_meta = ozon_schedule_source.read(owner_id, run.ozon_source, run.started_at + RUN_TIMEOUT)
        output = work_scripts.calculate_active(owner_id, run.script_id, run.version, data)
        _publish(run, owner_id, output, source_meta)
    except (permissions.AccessDenied, work_scripts.ScriptProblem, workspace.WorkspaceProblem) as error:
        ScheduledScriptRun.objects.filter(pk=run.pk, status=Status.RUNNING).update(
            status=Status.FAILED, error_code=error.code, finished_at=timezone.now(),
        )
    run.refresh_from_db()
    return run
