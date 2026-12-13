"""Generic durable queue. No source-specific prefetch or per-seller handlers."""
from datetime import timedelta
from hashlib import sha256
import logging

from django.db import transaction
from django.utils import timezone
from seller_plugin.models import (EventDelivery, EventSubscription, ScriptSchedule, ScriptTick,
                                  TelegramBinding)
from . import storage, versions
from .context import Context, Fault, uid
from .runtime import Invocation

LOG = logging.getLogger("seller_plugin.direct_mcp")


def cloud_status(ctx):
    subscriptions = EventSubscription.objects.filter(identity_id=ctx.identity, expires__gt=timezone.now())
    deliveries = EventDelivery.objects.filter(subscription__identity_id=ctx.identity).order_by("-pk")[:20]
    return {"event":"script.completed",
            "subscriptions":[{"id":s.pk, "expires":s.expires.isoformat()} for s in subscriptions],
            "deliveries":[{"run_id":str(d.tick_id), "attempts":d.attempts, "status":d.status} for d in deliveries]}


def receipts(rows):
    out = []
    for row in rows.order_by("-started_at")[:20]:
        out.append(dict(run_id=str(row.pk), revision=row.revision, version=row.version,
                        planned_at=row.planned_at.isoformat(), started_at=row.started_at.isoformat(),
                        completed_at=row.completed_at.isoformat() if row.completed_at else None,
                        status=row.status, sha256=row.result_hash, delivery=row.delivery,
                        result_file_id=str(row.result_file_id) if row.result_file_id else None,
                        result_file_sha256=row.result_file_sha256, calls=row.operations))
    return out


def describe(job, history=False):
    active = job.engine == 2 and job.enabled and job.remaining != 0
    reply = dict(schedule_id=str(job.pk), script_id=str(job.script_id), version=job.version,
                 engine=job.engine, migration_required=job.engine != 2,
                 revision=job.revision, active=active, interval_seconds=job.seconds, attempts=job.attempts,
                 next_at=job.next_at.isoformat() if active else None, remaining=job.remaining,
                 archive_result=job.archive_result, telegram=job.notify)
    if history:
        reply.update(inputs=job.inputs, runs=receipts(job.scripttick_set))
    return reply


def scoped(ctx):
    ctx.check()
    return ScriptSchedule.objects.filter(script__owner_id=ctx.owner, identity_id=ctx.identity)


def find(ctx, pk):
    job = scoped(ctx).filter(pk=uid(pk)).first()
    if not job:
        raise Fault("schedule_unavailable", 404)
    return job


def inputs(job, when, seq):
    return dict(job.inputs, sequence=seq, scheduled_at=when.isoformat(), previous=job.state)


def schedule(ctx, script_id, version, seconds, params, start_at, revision, count, archive, notify):
    if not 10<=seconds<=31622400 or (count is not None and not 1<=count<=1000000):
        raise Fault("invalid_schedule", 422)
    if len(storage.encode(params)) > 65536:
        raise Fault("invalid_schedule", 422)
    now = timezone.now()
    first = start_at or now+timedelta(seconds=seconds)
    if timezone.is_naive(first) or first<=now:
        raise Fault("future_time_with_zone_required", 422)
    ctx.check()
    task = versions.get_script(ctx.owner, script_id)
    code = versions.require(task, version)

    def verify():
        versions.require(task, version, [code.state])
        prior = ScriptSchedule.objects.filter(script=task).first()
        if prior and prior.identity_id != ctx.identity:
            raise Fault("schedule_unavailable")
        if (prior.revision if prior else 0) != revision:
            raise Fault("changed_schedule")
        if notify and not TelegramBinding.objects.filter(owner_id=ctx.owner, destination__isnull=False).exists():
            raise Fault("telegram_not_linked")
        return prior

    job = ScriptSchedule(script=task, identity_id=ctx.identity, version=version, seconds=seconds,
                         inputs=params, next_at=first, remaining=count, notify=notify, engine=2,
                         revision=revision+1, archive_result=archive)
    test = Invocation(ctx.owner, ctx, first, verify, preview=True)
    result = test.run(code.source, inputs(job, first, 1))
    with storage.change(ctx.owner):
        test.verify()
        prior = verify()
        versions.check_output(code, result)
        if code.state=="draft":
            versions.activate_draft(ctx.owner, task.pk, version)
        if prior:
            job.pk = prior.pk
        job.save(force_update=bool(prior), force_insert=prior is None)
    return dict(**describe(job), preview_calls=test.calls)


@transaction.atomic
def stop(ctx, pk, revision):
    job = find(ctx, pk)
    if not scoped(ctx).filter(pk=job.pk, revision=revision, enabled=True).update(enabled=False, revision=revision+1):
        raise Fault("changed_schedule")
    return describe(find(ctx, pk))


@transaction.atomic
def claim():
    now = timezone.now()
    ScriptTick.objects.filter(status="running", schedule__engine=2,
                              started_at__lt=now-timedelta(minutes=3)).update(status="interrupted",completed_at=now)
    job = (ScriptSchedule.objects.select_for_update().filter(engine=2, enabled=True, next_at__lte=now)
           .exclude(remaining=0).exclude(scripttick__status="running").order_by("next_at", "pk").first())
    if not job:
        return None
    periods = (now-job.next_at)//timedelta(seconds=job.seconds)
    planned = job.next_at+timedelta(seconds=job.seconds*periods)
    job.next_at = planned+timedelta(seconds=job.seconds)
    job.attempts += 1
    if job.remaining is not None:
        job.remaining -= 1
    job.save(update_fields=["attempts","remaining","next_at"])
    return ScriptTick.objects.create(schedule=job, script=job.script, version=job.version,
                                    revision=job.revision, planned_at=planned)


def live(tick, *, completed=False):
    job = ScriptSchedule.objects.select_related("script").filter(
        pk=tick.schedule_id, engine=2, enabled=True, script_id=tick.script_id,
        version=tick.version, revision=tick.revision).first()
    if not job:
        raise Fault("stopped")
    if not completed and not ScriptTick.objects.filter(pk=tick.pk, status="running").exists():
        raise Fault("interrupted")
    ctx = Context(job.script.owner_id, job.identity_id)
    ctx.check()
    code = versions.require(job.script, job.version, ["active"])
    return job, ctx, code


def run_next():
    tick = claim()
    if tick is None:
        return False
    run = None
    try:
        job, ctx, code = live(tick)
        run = Invocation(ctx.owner, ctx, job.next_at, lambda: live(tick))
        result = run.run(code.source, inputs(job, tick.planned_at, job.attempts))
        with storage.change(ctx.owner):
            if not ScriptTick.objects.select_for_update().filter(pk=tick.pk, status="running").exists():
                raise Fault("interrupted")
            job, _, _ = live(tick)
            files = run.commit()
            versions.record(job.script, job.version, result)
            job.state = result.get("next", job.state)
            job.save(update_fields=["state"])
            tick.result_hash = sha256(storage.encode(result)).hexdigest()
            tick.operations = run.calls
            if job.archive_result:
                doc = dict(run_id=str(tick.pk), script_id=str(job.script_id), planned_at=tick.planned_at.isoformat(),
                           version=job.version, revision=job.revision, calls=run.calls, result=result, files=files)
                row, _ = storage.create_file(ctx.owner, f"run-{tick.pk}.json", storage.encode(doc))
                tick.result_file_id, tick.result_file_sha256 = row.pk, row.digest
            tick.status, tick.completed_at = "ok", timezone.now()
            tick.save()
            for sub in EventSubscription.objects.filter(identity_id=ctx.identity, expires__gt=timezone.now()):
                if sub.arguments.get("script_id", str(job.script_id)) == str(job.script_id):
                    EventDelivery.objects.create(subscription=sub, tick=tick, due_at=timezone.now())
    except Exception as exc:
        status = exc.code if isinstance(exc, Fault) else "calculation_failed"
        LOG.warning("run=%s status=%s error=%s", tick.pk, status, type(exc).__name__)
        ScriptTick.objects.filter(pk=tick.pk,status="running").update(
            status=status, completed_at=timezone.now(), operations=run.calls if run else [])
        if status in {"connection_revoked","key_not_found","changed_version","changed_key"}:
            ScriptSchedule.objects.filter(pk=tick.schedule_id,revision=tick.revision).update(enabled=False)
        return True
    if job.notify and isinstance(result.get("telegram"), str) and result["telegram"].strip():
        from seller_plugin.telegram import send
        try:
            with transaction.atomic():
                run.live = lambda: live(tick, completed=True)
                run.verify()
                state = send(ctx.owner, ctx.identity, tick.pk, result["telegram"])["status"]
        except Exception:
            state = "delivery_unconfirmed"
        ScriptTick.objects.filter(pk=tick.pk).update(delivery=state)
    return True
