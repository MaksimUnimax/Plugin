"""Personal source and version transitions under the account lock."""
from django.db.models import Prefetch, F
from django.utils import timezone
from seller_plugin.models import PersonalScript, ScriptSchedule, ScriptVersion
from .context import Fault, uid
from .runtime import Invocation
from .storage import change

ScriptProblem = Fault


def list_scripts(owner):
    return list(PersonalScript.objects.filter(owner_id=owner).order_by("slot").prefetch_related(
        Prefetch("versions", to_attr="version_rows")))


def get_script(owner, script_id, *, lock=False):
    rows = PersonalScript.objects.filter(owner_id=owner, pk=uid(script_id))
    row = (rows.select_for_update() if lock else rows).first()
    if not row:
        raise Fault("script_missing", 404)
    return row


def create_script(owner, slot, label):
    with change(owner):
        if type(slot) is not int or slot not in (1, 2) or not 1 <= len(label.strip()) <= 80:
            raise Fault("invalid_script", 422)
        if PersonalScript.objects.filter(owner_id=owner, slot=slot).exists():
            raise Fault("slot_taken")
        return PersonalScript.objects.create(owner_id=owner, slot=slot, label=label.strip())


def delete_script(owner, script_id, expected_version, confirm_label):
    with change(owner):
        item = get_script(owner, script_id, lock=True)
        if item.version_counter != expected_version:
            raise Fault("changed_version")
        if confirm_label != item.label:
            raise Fault("label_mismatch", 422)
        item.delete()
    return {"deleted":str(script_id)}


def require(script, number, states=("draft", "active"), *, historical=False):
    row = script.versions.filter(number=number, state__in=states).first()
    if row is None:
        raise Fault("changed_version")
    if not historical and row.engine != 2:
        raise Fault("legacy_version")
    return row


def save_draft(owner, script_id, source, expected):
    if not source.strip() or len(source.encode())>16384:
        raise Fault("invalid_script", 422)
    with change(owner):
        item = get_script(owner, script_id, lock=True)
        draft = item.versions.filter(state="draft").first()
        if (draft.number if draft else 0) != expected:
            raise Fault("changed_version")
        if draft:
            draft.delete()
        item.version_counter += 1
        item.save(update_fields=["version_counter"])
        return item.versions.create(number=item.version_counter, state="draft", source=source, engine=2)


def restore_draft(owner, script_id, backup_number, expected_draft):
    with change(owner):
        item = get_script(owner, script_id, lock=True)
        backup = require(item, backup_number, ["backup"], historical=True)
        return save_draft(owner, script_id, backup.source, expected_draft)


def retire(script):
    ScriptSchedule.objects.filter(script=script, enabled=True).update(enabled=False, revision=F("revision")+1)
    if script.versions.filter(state="active").exists():
        script.versions.filter(state="backup").delete()
        script.versions.filter(state="active").update(state="backup")


def stop_script(owner, script_id, active_number):
    with change(owner):
        item = get_script(owner, script_id, lock=True)
        require(item, active_number, ["active"], historical=True)
        retire(item)


def activate_draft(owner, script_id, number):
    with change(owner):
        item = get_script(owner, script_id, lock=True)
        code = require(item, number, ["draft"])
        if not code.checked_at:
            raise Fault("preview_required")
        retire(item)
        code.state = "active"
        code.save(update_fields=["state"])
        return code


def check_output(code, output):
    actual = require(code.script, code.number, [code.state])
    if actual.pk != code.pk or actual.source != code.source:
        raise Fault("changed_version")
    if actual.state == "draft":
        actual.checked_at, actual.preview_result = timezone.now(), output
        actual.save(update_fields=["checked_at", "preview_result"])


def record(script, version, result):
    script.last_run_at = timezone.now()
    script.last_run_result = result
    script.last_run_version = version
    script.save(update_fields=["last_run_at", "last_run_result", "last_run_version"])


def execute(owner, script_id, version, data, *, ctx=None, preview=False, active=False):
    item = get_script(owner, script_id)
    states = ["draft"] if preview else ["active"] if active else ["active", "draft"]
    code = require(item, version, states)
    run = Invocation(owner, ctx, preview=preview, live=lambda: require(item, version, [code.state]))
    result = run.run(code.source, data)
    with change(owner):
        files = run.commit()
        check_output(code, result)
        if not preview:
            if code.state == "draft":
                activate_draft(owner, script_id, version)
            record(item, version, result)
    return dict(result=result, files=files, calls=run.calls)


def preview_draft(owner, script_id, number, data, *, ctx=None):
    return execute(owner, script_id, number, data, ctx=ctx, preview=True)["result"]


def run_active(owner, script_id, number, data, *, ctx=None):
    return execute(owner, script_id, number, data, ctx=ctx, active=True)["result"]
