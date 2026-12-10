"""Read the common store scope form used by both MCP authorization flows."""

from uuid import UUID

from .permissions import AccessDenied


def number_from_form(form, field, minimum):
    value = form.get(field, "")
    if not value.isascii() or not value.isdecimal() or len(value) > 10:
        raise AccessDenied("invalid_stage_scope", 422)
    number = int(value)
    if not minimum <= number <= 2147483647:
        raise AccessDenied("invalid_stage_scope", 422)
    return number


def store_scope_choices(form):
    selected, editing = form.getlist("store"), form.getlist("edit_store")
    if len(selected) > 50 or len(editing) > 50:
        raise AccessDenied("invalid_stage_scope", 422)
    if len(set(selected)) != len(selected) or not set(editing).issubset(selected):
        raise AccessDenied("invalid_stage_scope", 422)
    for key_id in selected:
        try:
            if str(UUID(key_id)) != key_id:
                raise ValueError
        except ValueError:
            raise AccessDenied("invalid_stage_scope", 422) from None
    return {
        key_id: {"revision": number_from_form(form, "key_revision_" + key_id, 1), "write": key_id in editing}
        for key_id in selected
    }
