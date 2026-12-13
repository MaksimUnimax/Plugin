"""Durable runs of user code. The schedule selects a version, never grants rights."""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from hashlib import sha256
import json
import logging
from time import sleep

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from . import permissions, workspace, work_scripts as scripts
from .models import (
    StageIdentity,
    ScriptSchedule,
    ScriptTick,
    ScriptVersion,
    EventDelivery,
    EventSubscription,
    StoreKey,
    Provider,
    TelegramBinding,
)
from .sandbox import MAX_REQUEST_BYTES, run_calculation
from .market_limits import MAX_SCRIPT_PAGES, OZON_FBS_PAGE, WB_CAMPAIGN_PAGE

LOG = logging.getLogger(__name__)


class Invalid(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def check_link(owner, identity):
    from .direct_oauth import _active_grants

    link = StageIdentity.objects.filter(
        pk=identity,
        owner_id=owner,
        owner__is_active=True,
        issuer=settings.PUBLIC_ORIGIN,
        channel=StageIdentity.Channel.DIRECT,
    ).first()
    if not link or not _active_grants(owner).filter(token_family=link.subject).exists():
        raise Invalid("connection_revoked")
    if not link.workspace_enabled:
        raise Invalid("workspace_reconnect_required")
    return link


def require_version(script, number):
    version = script.versions.filter(
        number=number, state__in=[ScriptVersion.State.DRAFT, ScriptVersion.State.ACTIVE]
    ).first()
    if not version:
        raise Invalid("changed_version")
    return version


def cloud_status(owner, identity):
    check_link(owner, identity)
    subs = EventSubscription.objects.filter(
        identity_id=identity, identity__owner_id=owner
    )
    deliveries = EventDelivery.objects.filter(subscription__in=subs).order_by(
        "-tick__completed_at"
    )
    return {
        "event": "script.completed",
        "subscriptions": [
            {
                "script_id": sub.arguments.get("script_id"),
                "expires_at": sub.expires.isoformat(),
            }
            for sub in subs.filter(expires__gt=timezone.now())[:50]
        ],
        "deliveries": [
            {
                "event_id": row.tick_id.hex,
                "status": row.status,
                "attempts": row.attempts,
            }
            for row in deliveries[:20]
        ],
    }


def describe(job, history=False):
    # The final run can still deliver its result until explicitly stopped.
    active = job.enabled and job.remaining != 0
    result = dict(
        schedule_id=str(job.pk),
        script_id=str(job.script_id),
        version=job.version,
        revision=job.revision,
        interval_seconds=job.seconds,
        active=active,
        remaining=job.remaining,
        next_at=job.next_at.isoformat() if active else None,
        telegram=job.notify,
        attempts=job.attempts,
        max_pages=job.max_pages,
        previous_day_zone=job.previous_day_zone,
        archive_result=job.archive_result,
        file_id=str(job.file_id) if job.file_id else None,
        key_id=str(job.store_id) if job.store_id else None,
    )
    if history:
        result["inputs"] = job.inputs
        result["runs"] = receipts(job.scripttick_set)
    return result


def receipts(query):
    # Technical history belongs to the script. It conveys no credentials or resumption rights.
    return [
        dict(
            run_id=str(t.pk),
            revision=t.revision,
            version=t.version,
            status=t.status,
            planned_at=t.planned_at.isoformat(),
            started_at=t.started_at.isoformat(),
            completed_at=t.completed_at.isoformat() if t.completed_at else None,
            result_file_id=str(t.result_file_id) if t.result_file_id else None,
            result_file_sha256=t.result_file_sha256,
            delivery=t.delivery,
            sha256=t.result_hash,
        )
        for t in query.order_by("-started_at")[:20]
    ]


def scoped(owner, identity):
    return ScriptSchedule.objects.filter(identity_id=identity, script__owner_id=owner)


def lookup(owner, identity, pk):
    job = scoped(owner, identity).filter(pk=pk).first()
    if not job:
        raise Invalid("schedule_unavailable")
    return job


def key_for(owner, identity, key_id, revision=None):
    from .market_access import OZON_CAMPAIGNS, WB_CAMPAIGN_LIST, OZON_FBS

    provider = (
        StoreKey.objects.filter(pk=key_id, owner_id=owner)
        .values_list("provider", flat=True)
        .first()
    )
    operation = {
        Provider.WB: WB_CAMPAIGN_LIST,
        Provider.OZON_PERFORMANCE: OZON_CAMPAIGNS,
        Provider.OZON_SELLER: OZON_FBS,
    }.get(provider)
    if not operation:
        raise Invalid("key_not_found")
    return permissions.stage_read_key(
        owner, identity, key_id, operation, revision=revision
    )


def _window(data, at, zone):
    if not zone:
        return
    if "since" in data or "to" in data:
        raise Invalid("conflicting_dates")
    try:
        local = ZoneInfo(zone)
    except (ValueError, ZoneInfoNotFoundError):
        raise Invalid("invalid_timezone") from None
    end = datetime.combine(at.astimezone(local).date(), time.min, tzinfo=local)
    data["since"] = (end - timedelta(days=1)).isoformat()
    data["to"] = (end - timedelta(seconds=1)).isoformat()


def _market(job, owner, data, *, deadline):
    from .stage_market_reads import (
        read_ozon_performance_campaigns,
        read_wb_campaign_page,
        read_ozon_fbs_page,
        provider_read_error,
    )
    from .market_access import VerificationError
    from .ozon_seller import SellerAPIError

    scope = (owner, job.identity_id, job.store_id)
    fields = data.get("market_fields")
    if fields is not None and (
        not isinstance(fields, list)
        or not 1 <= len(fields) <= 50
        or not all(isinstance(v, str) for v in fields)
    ):
        raise Invalid("invalid_market_fields")
    cursor, seen_cursors, seen_rows, rows = "", set(), set(), []
    for _ in range(job.max_pages):
        seen_cursors.add(cursor)
        for attempt in range(5):
            if deadline and timezone.now() >= deadline:
                raise Invalid("stale")
            if job.pk and not job._state.adding:
                if not ScriptSchedule.objects.filter(
                    pk=job.pk,
                    revision=job.revision,
                    enabled=True,
                ).exists():
                    raise Invalid("stopped")
            check_link(owner, job.identity_id)
            key = key_for(*scope, revision=job.store_revision)
            if job.previous_day_zone and key.provider != Provider.OZON_SELLER:
                raise Invalid("date_filter_not_supported")
            try:
                if key.provider == Provider.OZON_PERFORMANCE:
                    page = read_ozon_performance_campaigns(*scope)
                elif key.provider == Provider.WB:
                    page = read_wb_campaign_page(
                        *scope, {"limit": WB_CAMPAIGN_PAGE, "cursor": cursor}
                    )
                else:
                    page = read_ozon_fbs_page(
                        *scope,
                        {
                            "limit": OZON_FBS_PAGE,
                            "cursor": cursor,
                            "since": data.get("since"),
                            "to": data.get("to"),
                        },
                    )
            except (VerificationError, SellerAPIError) as exc:
                reason, status = provider_read_error(exc)
                # Retry reads only. Never hold a transaction during the backoff.
                if (
                    status != 429
                    or attempt == 4
                    or (deadline and timezone.now() + timedelta(seconds=8) >= deadline)
                ):
                    raise Invalid(reason) from None
                LOG.info("marketplace read rate limited, retry=%s", attempt + 1)
                sleep(8)
                continue
            except (ValueError, OverflowError):
                raise Invalid("invalid_market_request") from None
            break
        collection, identifier = (
            ("postings", "posting_number")
            if key.provider == Provider.OZON_SELLER
            else ("campaigns", "id")
        )
        for row in page[collection]:
            if row[identifier] in seen_rows:
                raise Invalid("repeated_market_row")
            seen_rows.add(row[identifier])
            if fields and any(k not in row for k in fields):
                raise Invalid("missing_market_field")
            rows.append({k: row[k] for k in fields} if fields else row)
        cursor = page.get("next_cursor")
        if cursor and cursor in seen_cursors:
            raise Invalid("repeated_cursor")
        if len(json.dumps(rows, ensure_ascii=False).encode()) > MAX_REQUEST_BYTES:
            raise Invalid("too_large")
        if not cursor:
            break
    data["market"] = {collection: rows}
    if "next_cursor" in page:
        data["market"]["next_cursor"] = cursor
    data["complete"] = not bool(cursor)


def inputs_for(job, owner, *, one_off=False, deadline=None):
    data = dict(job.inputs)
    if not 1 <= job.max_pages <= MAX_SCRIPT_PAGES:
        raise Invalid("invalid_page_limit")
    if not job.store_id and (job.previous_day_zone or job.max_pages != 1):
        raise Invalid("key_required")
    if job.file_id:
        file = workspace.get_file(owner, job.file_id, content=True)
        if file.size > MAX_REQUEST_BYTES:
            raise Invalid("file_too_large")
        try:
            data["document"] = json.loads(bytes(file.content))
            json.dumps(data["document"], allow_nan=False)
        except (ValueError, RecursionError):
            raise Invalid("invalid_document") from None
        data["document_revision"] = file.revision
    if job.store_id:
        _window(data, job.next_at, job.previous_day_zone)
        _market(job, owner, data, deadline=deadline)
    if not one_off:
        data.update(
            sequence=job.attempts,
            previous=job.state,
            scheduled_at=job.next_at.isoformat(),
        )
    return data


def verify_sources(owner, job, data):
    check_link(owner, job.identity_id)
    if job.store_id:
        key_for(owner, job.identity_id, job.store_id, job.store_revision)
    if (
        job.file_id
        and workspace.get_file(owner, job.file_id).revision != data["document_revision"]
    ):
        raise Invalid("changed_file")


def _calculate(owner, code, data):
    problem, output, status = run_calculation(owner, code.source, data)
    if problem:
        raise scripts.ScriptProblem(problem, status)
    return output


def _commit_version(owner, job, code, output):
    script = scripts.get_script(owner, job.script_id, lock=True)
    actual = require_version(script, code.number)
    if code.pk != actual.pk or code.state != actual.state:
        raise Invalid("changed_version")
    if actual.state == ScriptVersion.State.DRAFT:
        scripts.record_preview(owner, script.pk, code.number, None, output)
        scripts.activate_draft(owner, script.pk, code.number)


def run_saved(
    owner,
    identity,
    script_id,
    version,
    data,
    file_id,
    key_id,
    max_pages,
    previous_day_zone,
):
    check_link(owner, identity)
    code = require_version(scripts.get_script(owner, script_id), version)
    job = ScriptSchedule(
        script_id=script_id,
        identity_id=identity,
        version=version,
        inputs=data,
        file_id=file_id,
        store_id=key_id,
        max_pages=max_pages,
        previous_day_zone=previous_day_zone,
        next_at=timezone.now(),
        store_revision=key_for(owner, identity, key_id).revision if key_id else None,
    )
    prepared = inputs_for(job, owner, one_off=True)
    output = _calculate(owner, code, prepared)
    with scripts._account_storage(owner):
        verify_sources(owner, job, prepared)
        _commit_version(owner, job, code, output)
        scripts.record_result(owner, script_id, version, output)
    return {"result": output}


def _prior(owner, identity, script_id, revision, notify, *, lock):
    check_link(owner, identity)
    script = scripts.get_script(owner, script_id, lock=lock)
    rows = ScriptSchedule.objects.filter(script=script)
    prior = (rows.select_for_update() if lock else rows).first()
    if prior and prior.identity_id != identity:
        try:
            check_link(owner, prior.identity_id)
        except Invalid as exc:
            if exc.code != "connection_revoked":
                raise Invalid("schedule_unavailable") from None
            if lock:
                prior.delete()
            prior = None
        else:
            raise Invalid("schedule_unavailable")
    if (prior.revision if prior else 0) != revision:
        raise Invalid("changed_schedule")
    if (
        notify
        and not TelegramBinding.objects.filter(
            owner_id=owner, destination__isnull=False
        ).exists()
    ):
        raise Invalid("telegram_not_linked")
    return script, prior


def schedule(
    owner,
    identity,
    script_id,
    version,
    seconds,
    inputs,
    start_at,
    revision,
    notify,
    file_id,
    key_id,
    max_runs=None,
    max_pages=1,
    previous_day_zone="",
    archive_result=False,
):
    if max_runs is not None and not 1 <= max_runs <= 1000000:
        raise Invalid("invalid_schedule")
    if (
        not 10 <= seconds <= 366 * 86400
        or len(json.dumps(inputs, allow_nan=False).encode()) > 65536
    ):
        raise Invalid("invalid_schedule")
    if start_at is not None and (
        timezone.is_naive(start_at) or start_at <= timezone.now()
    ):
        raise Invalid("future_time_with_zone_required")
    # Fetch and validate before acquiring SQLite's writer lock. Recheck every
    # mutable dependency inside the commit. A preview never consumes an attempt.
    args = (owner, identity, script_id, revision, notify)
    script, prior = _prior(*args, lock=False)
    code = require_version(script, version)
    job = ScriptSchedule(
        script=script,
        identity_id=identity,
        version=version,
        seconds=seconds,
        revision=revision + 1,
        inputs=inputs,
        notify=notify,
        file_id=file_id,
        store_id=key_id,
        remaining=max_runs,
        next_at=start_at or timezone.now() + timedelta(seconds=seconds),
        attempts=1,
        store_revision=key_for(owner, identity, key_id).revision if key_id else None,
        max_pages=max_pages,
        previous_day_zone=previous_day_zone,
        archive_result=archive_result,
    )
    data = inputs_for(job, owner, deadline=job.next_at)
    preview = _calculate(owner, code, data)
    job.attempts = 0
    with scripts._account_storage(owner):
        _, locked = _prior(*args, lock=True)
        if (prior and prior.pk) != (locked and locked.pk):
            raise Invalid("changed_schedule")
        verify_sources(owner, job, data)
        if job.next_at <= timezone.now():
            raise Invalid("schedule_start_elapsed")
        _commit_version(owner, job, code, preview)
        if locked:
            job.pk = locked.pk
        job.save(force_update=bool(locked), force_insert=not locked)
        return describe(job)


@transaction.atomic
def stop(owner, identity, schedule_id, revision):
    check_link(owner, identity)
    job = lookup(owner, identity, schedule_id)
    if job.revision != revision:
        raise Invalid("changed_schedule")
    job.enabled = False
    job.revision += 1
    job.save(update_fields=["enabled", "revision"])
    return describe(job)


@transaction.atomic
def claim():
    now = timezone.now()
    ScriptTick.objects.filter(
        status="running", started_at__lt=now - timedelta(minutes=3)
    ).update(status="interrupted", completed_at=now)
    job = (
        ScriptSchedule.objects.select_for_update()
        .filter(enabled=True, next_at__lte=now)
        .exclude(remaining=0)
        .exclude(scripttick__status="running")
        .order_by("next_at")
        .first()
    )
    if not job:
        return None
    planned = job.next_at
    # Advance before computing. A crash can miss a tick but cannot replay a side effect.
    steps = int((now - planned).total_seconds() // job.seconds)
    planned += timedelta(seconds=steps * job.seconds)
    job.next_at = planned + timedelta(seconds=job.seconds)
    if job.remaining is not None:
        job.remaining -= 1
    job.attempts += 1
    job.save(update_fields=["next_at", "remaining", "attempts"])
    return ScriptTick.objects.create(
        schedule=job,
        script_id=job.script_id,
        revision=job.revision,
        planned_at=planned,
        version=job.version,
    )


def current(tick):
    job = (
        ScriptSchedule.objects.select_related("script")
        .filter(
            pk=tick.schedule_id,
            script_id=tick.script_id,
            revision=tick.revision,
            enabled=True,
            version=tick.version,
        )
        .first()
    )
    if not job:
        raise Invalid("stopped")
    owner = job.script.owner_id
    check_link(owner, job.identity_id)
    if job.store_id:
        key_for(owner, job.identity_id, job.store_id, job.store_revision)
    code = scripts._require_version(
        job.script, ScriptVersion.State.ACTIVE, tick.version
    )
    return job, owner, code


def run_next():
    from .telegram import send

    tick = claim()
    if not tick:
        return False
    try:
        job, owner, code = current(tick)
        deadline = job.next_at
        job.next_at = tick.planned_at
        data = inputs_for(job, owner, deadline=deadline)
        output = _calculate(owner, code, data)
        with transaction.atomic():
            job, owner, code = current(tick)
            if not ScriptTick.objects.filter(pk=tick.pk, status="running").exists():
                raise Invalid("interrupted")
            if timezone.now() >= job.next_at:
                raise Invalid("stale")
            if (
                job.file_id
                and workspace.get_file(owner, job.file_id).revision
                != data["document_revision"]
            ):
                raise Invalid("changed_file")
            with scripts._account_storage(owner):
                job.script.last_run_version = tick.version
                job.script.last_run_result = output
                job.script.last_run_at = timezone.now()
                job.script.save(
                    update_fields=["last_run_version", "last_run_result", "last_run_at"]
                )
                job.state = output.get("next", job.state)
                job.save(update_fields=["state"])
                if job.archive_result:
                    record = {
                        "run_id": str(tick.pk),
                        "script_id": str(job.script_id),
                        "version": tick.version,
                        "planned_at": tick.planned_at.isoformat(),
                        "revision": job.revision,
                        "key_id": str(job.store_id) if job.store_id else None,
                        "file_id": str(job.file_id) if job.file_id else None,
                        "document_revision": data.get("document_revision")
                        if job.file_id
                        else None,
                        "complete": data.get("complete") if job.store_id else None,
                        "period": {k: data[k] for k in ("since", "to") if k in data}
                        if job.store_id
                        else None,
                        "key_revision": job.store_revision,
                        "result": output,
                    }
                    content = json.dumps(
                        record, ensure_ascii=False, allow_nan=False, sort_keys=True
                    ).encode()
                    saved, _ = workspace.create_file(
                        owner, f"run-{tick.pk}.json", content
                    )
                    tick.result_file_id, tick.result_file_sha256 = (
                        saved.pk,
                        saved.digest,
                    )
            tick.result_hash = sha256(
                json.dumps(output, sort_keys=True, allow_nan=False).encode()
            ).hexdigest()
            tick.status = "ok"
            tick.completed_at = timezone.now()
            tick.save()
            for sub in EventSubscription.objects.filter(
                identity_id=job.identity_id, expires__gt=timezone.now()
            ):
                if sub.arguments.get("script_id", str(job.script_id)) == str(
                    job.script_id
                ):
                    EventDelivery.objects.create(
                        subscription=sub, tick=tick, due_at=timezone.now()
                    )
        if (
            job.notify
            and isinstance(output.get("telegram"), str)
            and output["telegram"].strip()
        ):
            try:
                with transaction.atomic():
                    live_job, _, _ = current(tick)
                    if not live_job.notify:
                        raise Invalid("telegram_not_linked")
                    status = send(owner, job.identity_id, tick.pk, output["telegram"])[
                        "status"
                    ]
            except Exception:
                status = "delivery_unconfirmed"
            ScriptTick.objects.filter(pk=tick.pk).update(delivery=status)
    except Exception as error:
        code = getattr(error, "code", "calculation_failed")
        if not isinstance(code, str) or not code.replace("_", "").isalnum():
            code = "calculation_failed"
        ScriptTick.objects.filter(pk=tick.pk, status="running").update(
            status=code[:60], completed_at=timezone.now()
        )
        if code in {
            "connection_revoked",
            "workspace_reconnect_required",
            "changed_version",
            "changed_key",
            "key_not_found",
        }:
            ScriptSchedule.objects.filter(
                pk=tick.schedule_id, revision=tick.revision
            ).update(enabled=False)
    return True
