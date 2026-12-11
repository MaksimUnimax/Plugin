"""Durable runs of user code. The schedule selects a version, never grants rights."""

from datetime import timedelta
from hashlib import sha256
import json
import logging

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
from .sandbox import run_calculation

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


def select(owner, script_id, version, data):
    script = scripts.get_script(owner, script_id)
    code = require_version(script, version)
    if code.state == ScriptVersion.State.DRAFT:
        scripts.preview_draft(owner, script_id, version, data)
        scripts.activate_draft(owner, script_id, version)
    return script


def cloud_status(owner, identity):
    check_link(owner, identity)
    subs = EventSubscription.objects.filter(identity_id=identity, identity__owner_id=owner)
    deliveries = EventDelivery.objects.filter(subscription__in=subs).order_by("-tick__completed_at")
    return {
        "event": "script.completed",
        "subscriptions": [
            {"script_id": sub.arguments.get("script_id"), "expires_at": sub.expires.isoformat()}
            for sub in subs.filter(expires__gt=timezone.now())[:50]
        ],
        "deliveries": [
            {"event_id": row.tick_id.hex, "status": row.status, "attempts": row.attempts}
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

    provider = StoreKey.objects.filter(pk=key_id, owner_id=owner).values_list("provider", flat=True).first()
    operation = {
        Provider.WB: WB_CAMPAIGN_LIST,
        Provider.OZON_PERFORMANCE: OZON_CAMPAIGNS,
        Provider.OZON_SELLER: OZON_FBS,
    }.get(provider)
    if not operation:
        raise Invalid("key_not_found")
    return permissions.stage_read_key(owner, identity, key_id, operation, revision=revision)


def inputs_for(job, owner):
    from .stage_market_reads import read_ozon_performance_campaigns, read_wb_campaign_page, read_ozon_fbs_page

    data = dict(job.inputs)
    if job.file_id:
        file = workspace.get_file(owner, job.file_id, content=True)
        if file.size > 128 * 1024:
            raise Invalid("file_too_large")
        data["document"] = json.loads(bytes(file.content))
        data["document_revision"] = file.revision
    if job.store_id:
        key = key_for(owner, job.identity_id, job.store_id, job.store_revision)
        scope = (owner, job.identity_id, job.store_id)
        if key.provider == Provider.OZON_PERFORMANCE:
            records = read_ozon_performance_campaigns(*scope)
        elif key.provider == Provider.WB:
            records = read_wb_campaign_page(*scope, {"limit": 100, "cursor": ""})
        else:
            records = read_ozon_fbs_page(
                *scope, {"limit": 100, "cursor": "", "since": data.get("since"), "to": data.get("to")}
            )
        fields = data.get("market_fields")
        if fields is not None:
            if (
                not isinstance(fields, list)
                or not 1 <= len(fields) <= 50
                or not all(isinstance(v, str) for v in fields)
            ):
                raise Invalid("invalid_market_fields")
            collection = "campaigns" if "campaigns" in records else "postings"
            rows = records[collection]
            if any(k not in row for row in rows for k in fields):
                raise Invalid("missing_market_field")
            records[collection] = [{k: row[k] for k in fields} for row in rows]
        data["market"] = records
        data["complete"] = not bool(records.get("next_cursor"))
    data.update(sequence=job.attempts + 1, previous=job.state, scheduled_at=job.next_at.isoformat())
    return data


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
):
    if max_runs is not None and not 1 <= max_runs <= 1000000:
        raise Invalid("invalid_schedule")
    if not 10 <= seconds <= 366 * 86400 or len(json.dumps(inputs, allow_nan=False).encode()) > 65536:
        raise Invalid("invalid_schedule")
    if start_at is not None and (timezone.is_naive(start_at) or start_at <= timezone.now()):
        raise Invalid("future_time_with_zone_required")
    with transaction.atomic():
        check_link(owner, identity)
        workspace.lock_owner(owner)
        before = workspace.used_by(owner)
        script = scripts.get_script(owner, script_id, lock=True)
        job = ScriptSchedule.objects.select_for_update().filter(script=script).first()
        if job and job.identity_id != identity:
            # An explicit new schedule may replace a revoked binding, never a live one.
            try:
                check_link(owner, job.identity_id)
            except Invalid as exc:
                if exc.code != "connection_revoked":
                    raise Invalid("schedule_unavailable") from None
                job.delete()
                job = None
            else:
                raise Invalid("schedule_unavailable")
        if (job.revision if job else 0) != revision:
            raise Invalid("changed_schedule")
        if notify and not TelegramBinding.objects.filter(owner_id=owner, destination__isnull=False).exists():
            raise Invalid("telegram_not_linked")
        if not job:
            job = ScriptSchedule(script=script, identity_id=identity)
        job.revision, job.enabled, job.version, job.seconds = revision + 1, True, version, seconds
        job.inputs, job.notify, job.state, job.attempts = inputs, notify, None, 0
        job.remaining = max_runs
        job.file_id, job.store_id = file_id, key_id
        job.store_revision = key_for(owner, identity, key_id).revision if key_id else None
        job.next_at = start_at or timezone.now() + timedelta(seconds=seconds)
        # Preview only. Never deliver a draft result or accept a client-supplied permission.
        select(owner, script_id, version, inputs_for(job, owner))
        job.save()
        workspace.check_growth(owner, before, workspace.used_by(owner))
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
    ScriptTick.objects.filter(status="running", started_at__lt=now - timedelta(minutes=3)).update(
        status="interrupted", completed_at=now
    )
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
    job.save(update_fields=["next_at", "remaining"])
    return ScriptTick.objects.create(
        schedule=job, script_id=job.script_id, revision=job.revision, planned_at=planned, version=job.version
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
    code = scripts._require_version(job.script, ScriptVersion.State.ACTIVE, tick.version)
    return job, owner, code


def run_next():
    from .telegram import send

    tick = claim()
    if not tick:
        return False
    try:
        job, owner, code = current(tick)
        job.next_at = tick.planned_at
        data = inputs_for(job, owner)
        problem, output, _ = run_calculation(owner, code.source, data)
        if problem:
            raise Invalid(problem)
        with transaction.atomic():
            job, owner, code = current(tick)
            if not ScriptTick.objects.filter(pk=tick.pk, status="running").exists():
                raise Invalid("interrupted")
            if timezone.now() >= job.next_at:
                raise Invalid("stale")
            if job.file_id and workspace.get_file(owner, job.file_id).revision != data["document_revision"]:
                raise Invalid("changed_file")
            with scripts._account_storage(owner):
                job.script.last_run_version = tick.version
                job.script.last_run_result = output
                job.script.last_run_at = timezone.now()
                job.script.save(update_fields=["last_run_version", "last_run_result", "last_run_at"])
                job.attempts += 1
                job.state = output.get("next", job.state)
                job.save(update_fields=["attempts", "state"])
            tick.result_hash = sha256(
                json.dumps(output, sort_keys=True, allow_nan=False).encode()
            ).hexdigest()
            tick.status = "ok"
            tick.completed_at = timezone.now()
            tick.save()
            for sub in EventSubscription.objects.filter(
                identity_id=job.identity_id, expires__gt=timezone.now()
            ):
                if sub.arguments.get("script_id", str(job.script_id)) == str(job.script_id):
                    EventDelivery.objects.create(subscription=sub, tick=tick, due_at=timezone.now())
        if job.notify and isinstance(output.get("telegram"), str) and output["telegram"].strip():
            try:
                with transaction.atomic():
                    live_job, _, _ = current(tick)
                    if not live_job.notify:
                        raise Invalid("telegram_not_linked")
                    status = send(owner, job.identity_id, tick.pk, output["telegram"])["status"]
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
            ScriptSchedule.objects.filter(pk=tick.schedule_id, revision=tick.revision).update(enabled=False)
    return True
