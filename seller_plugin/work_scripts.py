"""Owner-scoped version transitions for calculation scripts."""

from contextlib import contextmanager

from django.db import IntegrityError, transaction
from django.db.models import F, Prefetch
from django.utils import timezone

from .models import PersonalScript, ScriptSchedule, ScriptVersion
from .workspace import WorkspaceProblem, check_growth, lock_owner, used_by
from .sandbox import MAX_SOURCE_BYTES, run_calculation


class ScriptProblem(Exception):
    def __init__(self, code, status):
        self.code = code
        self.status = status


@contextmanager
def _account_storage(owner_id):
    try:
        with transaction.atomic():
            lock_owner(owner_id)
            before = used_by(owner_id)
            yield
            check_growth(owner_id, before, used_by(owner_id))
    except WorkspaceProblem as error:
        raise ScriptProblem(error.code, error.status) from None


def list_scripts(owner_id):
    return list(PersonalScript.objects.filter(owner_id=owner_id).order_by("slot").prefetch_related(
        Prefetch("versions", to_attr="version_rows"),
    ))


def create_script(owner_id, slot, label):
    label = label.strip()
    if slot not in {1, 2} or not label or len(label) > 80:
        raise ScriptProblem("invalid_script", 422)
    try:
        with transaction.atomic():
            return PersonalScript.objects.create(owner_id=owner_id, slot=slot, label=label)
    except IntegrityError:
        if not PersonalScript.objects.filter(owner_id=owner_id, slot=slot).exists():
            raise
        raise ScriptProblem("occupied_slot", 409) from None


def get_script(owner_id, script_id, *, lock=False):
    scripts = PersonalScript.objects
    if lock:
        scripts = scripts.select_for_update()
    try:
        return scripts.get(owner_id=owner_id, pk=script_id)
    except PersonalScript.DoesNotExist:
        raise ScriptProblem("script_missing", 404) from None


def delete_script(owner_id, script_id, expected_version, confirm_label):
    with _account_storage(owner_id):
        script = get_script(owner_id, script_id, lock=True)
        if script.version_counter != expected_version:
            raise ScriptProblem("changed_version", 409)
        if not confirm_label or script.label != confirm_label:
            raise ScriptProblem("label_mismatch", 422)
        key = str(script.pk)
        script.delete()
    return {"deleted": key}


def _version(script, state):
    return script.versions.filter(state=state).first()


def _require_version(script, state, number):
    version = _version(script, state)
    if version is None or version.number != number:
        raise ScriptProblem("changed_version", 409)
    return version


def _new_draft(script, source, expected):
    draft = _version(script, ScriptVersion.State.DRAFT)
    if (draft.number if draft else 0) != expected:
        raise ScriptProblem("changed_version", 409)
    if draft and draft.source == source:
        return draft
    if draft:
        draft.delete()
    script.version_counter += 1
    script.save(update_fields=["version_counter"])
    return script.versions.create(number=script.version_counter, state=ScriptVersion.State.DRAFT, source=source)


def save_draft(owner_id, script_id, source, expected):
    try:
        size = len(source.encode("utf-8"))
    except UnicodeEncodeError:
        raise ScriptProblem("invalid_script", 422) from None
    if not source.strip() or size > MAX_SOURCE_BYTES:
        raise ScriptProblem("invalid_script", 422)
    with _account_storage(owner_id):
        return _new_draft(get_script(owner_id, script_id, lock=True), source, expected)


def preview_draft(owner_id, script_id, number, data):
    script = get_script(owner_id, script_id)
    draft = _require_version(script, ScriptVersion.State.DRAFT, number)
    problem, output, status = run_calculation(owner_id, draft.source, data)
    if problem and status != 422:
        raise ScriptProblem(problem, status)
    record_preview(owner_id, script_id, number, problem, output)
    if problem:
        raise ScriptProblem(problem, status)
    return output


def record_preview(owner_id, script_id, number, problem, output):
    with _account_storage(owner_id):
        script = get_script(owner_id, script_id, lock=True)
        draft = _require_version(script, ScriptVersion.State.DRAFT, number)
        draft.checked_at = None if problem else timezone.now()
        draft.preview_result = output
        draft.save(update_fields=["checked_at", "preview_result"])


def _backup_active(script):
    active = _version(script, ScriptVersion.State.ACTIVE)
    if active:
        script.versions.filter(state=ScriptVersion.State.BACKUP).delete()
        # Stop the displaced version immediately, including when activation
        # originated in the cabinet. A draft by itself never touches a schedule.
        ScriptSchedule.objects.filter(script=script, enabled=True, version=active.number).update(
            enabled=False, revision=F("revision") + 1
        )
        active.state = ScriptVersion.State.BACKUP
        active.save(update_fields=["state"])


@transaction.atomic
def activate_draft(owner_id, script_id, number):
    script = get_script(owner_id, script_id, lock=True)
    draft = _require_version(script, ScriptVersion.State.DRAFT, number)
    if draft.checked_at is None:
        raise ScriptProblem("preview_required", 409)
    _backup_active(script)
    draft.state = ScriptVersion.State.ACTIVE
    draft.save(update_fields=["state"])


def restore_draft(owner_id, script_id, backup_number, expected_draft):
    with _account_storage(owner_id):
        script = get_script(owner_id, script_id, lock=True)
        backup = _require_version(script, ScriptVersion.State.BACKUP, backup_number)
        return _new_draft(script, backup.source, expected_draft)


@transaction.atomic
def stop_script(owner_id, script_id, active_number):
    script = get_script(owner_id, script_id, lock=True)
    _require_version(script, ScriptVersion.State.ACTIVE, active_number)
    _backup_active(script)


def run_active(owner_id, script_id, number, data):
    script = get_script(owner_id, script_id)
    active = _require_version(script, ScriptVersion.State.ACTIVE, number)
    problem, output, status = run_calculation(owner_id, active.source, data)
    if problem:
        raise ScriptProblem(problem, status)
    return record_result(owner_id, script_id, number, output)


def record_result(owner_id, script_id, number, output):
    with _account_storage(owner_id):
        script = get_script(owner_id, script_id, lock=True)
        _require_version(script, ScriptVersion.State.ACTIVE, number)
        script.last_run_version = number
        script.last_run_result = output
        script.last_run_at = timezone.now()
        script.save(update_fields=["last_run_version", "last_run_result", "last_run_at"])
    return output
