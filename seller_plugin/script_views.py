"""Cabinet and Stage views for saved calculation scripts."""

import json

from django.contrib.auth.decorators import login_required
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from . import permissions, work_scripts
from .accounts import language_for
from .models import ScriptVersion
from .sandbox import WORDS as SANDBOX_WORDS, authenticate_stage, read_calculation_fields


WORDS = {
    "ru": {
        "title": "Мои скрипты", "back": "Личный кабинет", "all_scripts": "Мои скрипты",
        "label": "Название", "open": "Открыть", "slot": "Слот", "create": "Создать скрипт",
        "draft": "Черновик", "active": "Активная версия", "backup": "Резервная версия",
        "last_run": "Последний запуск", "version": "Версия", "source": "Код Starlark",
        "data": "Данные JSON", "save": "Сохранить черновик", "preview": "Проверить черновик",
        "activate": "Активировать", "run": "Запустить активную версию", "restore": "Вернуть в черновик",
        "stop": "Остановить активную версию", "verified": "Черновик проверен",
        "no_active": "Активной версии пока нет.",
        "changed_version": "Версия изменилась. Обновите страницу и повторите действие.",
        "preview_required": "Проверьте черновик перед активацией.",
        "invalid_script": "Проверьте название, исходник и номер версии.",
        "occupied_slot": "Этот слот уже занят.",
        "quota_exceeded": "В хранилище недостаточно места.",
    },
    "kk": {
        "title": "Менің скрипттерім", "back": "Жеке кабинет", "all_scripts": "Менің скрипттерім",
        "label": "Атауы", "open": "Ашу", "slot": "Орын", "create": "Скрипт жасау",
        "draft": "Жоба", "active": "Белсенді нұсқа", "backup": "Резервтік нұсқа",
        "last_run": "Соңғы іске қосу", "version": "Нұсқа", "source": "Starlark коды",
        "data": "JSON деректері", "save": "Жобаны сақтау", "preview": "Жобаны тексеру",
        "activate": "Іске қосу", "run": "Белсенді нұсқаны орындау", "restore": "Жобаға қайтару",
        "stop": "Белсенді нұсқаны тоқтату", "verified": "Жоба тексерілді",
        "no_active": "Белсенді нұсқа әлі жоқ.",
        "changed_version": "Нұсқа өзгерді. Бетті жаңартып, қайта көріңіз.",
        "preview_required": "Іске қосардан бұрын жобаны тексеріңіз.",
        "invalid_script": "Атауды, кодты және нұсқа нөмірін тексеріңіз.",
        "occupied_slot": "Бұл орын бос емес.",
        "quota_exceeded": "Қоймада орын жеткіліксіз.",
    },
}


def _context(request, problem=None):
    lang = language_for(request)
    t = {**SANDBOX_WORDS[lang], **WORDS[lang]}
    return {"lang": lang, "title": t["title"], "t": t, "problem": t.get(problem)}


def _number(raw):
    if not raw or not raw.isascii() or not raw.isdecimal() or len(raw) > 10:
        raise work_scripts.ScriptProblem("invalid_script", 422)
    return int(raw)


def _input(raw):
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        raise work_scripts.ScriptProblem("bad_input", 422) from None
    if not isinstance(data, dict):
        raise work_scripts.ScriptProblem("bad_input", 422)
    return data


def _index(request, error=None):
    context = _context(request, error.code if error else None)
    scripts = {script.slot: script for script in work_scripts.list_scripts(request.user.pk)}
    context["slots"] = [(number, scripts.get(number)) for number in (1, 2)]
    return render(request, "seller_plugin/scripts.html", context, status=error.status if error else 200)


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def script_index(request):
    if request.method == "GET":
        return _index(request)
    try:
        script = work_scripts.create_script(request.user.pk, _number(request.POST.get("slot")), request.POST.get("label", ""))
    except work_scripts.ScriptProblem as error:
        return _index(request, error)
    return redirect("personal_script", script_id=script.pk)


def _detail(request, script_id, error=None):
    try:
        script = work_scripts.get_script(request.user.pk, script_id)
    except work_scripts.ScriptProblem as exc:
        raise Http404 from exc
    context = _context(request, error.code if error else None)
    context.update({version.state: version for version in script.versions.all()})
    draft = context.get(ScriptVersion.State.DRAFT)
    active = context.get(ScriptVersion.State.ACTIVE)
    context["draft_number"] = draft.number if draft else 0
    context["editor_source"] = draft.source if draft else active.source if active else ""
    context["script"] = script
    if draft and draft.checked_at:
        context["preview"] = json.dumps(draft.preview_result, ensure_ascii=False, indent=2)
    if script.last_run_at:
        context["last_run"] = json.dumps(script.last_run_result, ensure_ascii=False, indent=2)
    return render(request, "seller_plugin/personal_script.html", context, status=error.status if error else 200)


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def script_detail(request, script_id):
    if request.method == "GET":
        return _detail(request, script_id)
    try:
        _change(request, script_id)
    except work_scripts.ScriptProblem as error:
        if error.status == 404:
            raise Http404 from error
        return _detail(request, script_id, error)
    return redirect("personal_script", script_id=script_id)


def _change(request, script_id):
    owner_id = request.user.pk
    action = request.POST.get("action")
    number = _number(request.POST.get("version"))
    if action == "save":
        work_scripts.save_draft(owner_id, script_id, request.POST.get("source", ""), number)
    elif action == "preview":
        work_scripts.preview_draft(owner_id, script_id, number, _input(request.POST.get("data", "")))
    elif action == "activate":
        work_scripts.activate_draft(owner_id, script_id, number)
    elif action == "restore":
        work_scripts.restore_draft(owner_id, script_id, number, _number(request.POST.get("draft_version")))
    elif action == "stop":
        work_scripts.stop_script(owner_id, script_id, number)
    elif action == "run":
        work_scripts.run_active(owner_id, script_id, number, _input(request.POST.get("data", "")))
    else:
        raise work_scripts.ScriptProblem("invalid_script", 422)


@never_cache
@require_GET
def stage_scripts(request):
    try:
        owner_id = authenticate_stage(request)
    except permissions.AccessDenied as error:
        return JsonResponse({"error": error.code}, status=error.http_status)
    scripts = []
    for s in work_scripts.list_scripts(owner_id):
        versions = {version.state: version.number for version in s.version_rows}
        scripts.append({"id": str(s.id), "slot": s.slot, "label": s.label,
                        "active_version": versions.get(ScriptVersion.State.ACTIVE),
                        "draft_version": versions.get(ScriptVersion.State.DRAFT)})
    return JsonResponse({"scripts": scripts})


@csrf_exempt  # Only an authenticated local Stage gateway may run a saved version.
@never_cache
@require_POST
def stage_run_script(request, script_id):
    try:
        owner_id = authenticate_stage(request)
        values = read_calculation_fields(request, {"version", "data"})
        number = values["version"]
        if type(number) is not int or not 1 <= number <= 2147483647:
            raise work_scripts.ScriptProblem("invalid_script", 422)
        output = work_scripts.run_active(owner_id, script_id, number, values["data"])
    except permissions.AccessDenied as error:
        return JsonResponse({"error": error.code}, status=error.http_status)
    except work_scripts.ScriptProblem as error:
        return JsonResponse({"error": error.code}, status=error.status)
    return JsonResponse({"result": output, "version": number})
