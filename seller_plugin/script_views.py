"""Cabinet and Stage views for saved calculation scripts."""

import json

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from . import permissions, schedule_views, scheduled_scripts, work_scripts, workspace
from .accounts import language_for
from .models import ScriptVersion
from .sandbox import WORDS as SANDBOX_WORDS, authenticate_stage, read_calculation_fields, record_stage_success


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
        "schedule_title": "Расписание",
        "schedule_file": "Входной файл",
        "schedule_ozon": "Начисления Ozon",
        "schedule_ozon_store": "Магазин Ozon Seller",
        "schedule_ozon_day": "Дата начислений",
        "schedule_ozon_submit": "Запланировать расчёт по Ozon",
        "schedule_ozon_daily_title": "Ежедневный отчёт Ozon за вчера",
        "schedule_ozon_daily_submit": "Создать ежедневное расписание",
        "schedule_ozon_daily_stop": "Остановить расписание",
        "schedule_ozon_daily_stopped": "Расписание остановлено",
        "schedule_ozon_daily_skipped": "Пропущено окон",
        "schedule_from": "Начало запуска (UTC+5)",
        "schedule_until": "Крайний срок начала (UTC+5)",
        "schedule_enqueue": "Запланировать",
        "schedule_cancel": "Отменить задание",
        "schedule_download": "Скачать результат",
        "schedule_empty": "Запланированных запусков пока нет.",
        "schedule_file_hint": "Выберите файл или введите UUID:версия.",
        "schedule_pending": "Ожидает запуска",
        "schedule_running": "Выполняется",
        "schedule_succeeded": "Завершено",
        "schedule_failed": "Ошибка",
        "schedule_cancelled": "Отменено",
        "invalid_schedule": "Проверьте версию и входной файл.",
        "invalid_source_date": "Укажите дату начислений.",
        "key_not_found": "Подключение магазина недоступно.",
        "unverified_read": "Для магазина недоступно чтение начислений.",
        "stage_link_required": "Подключите ChatGPT и выберите магазин Ozon Seller.",
        "invalid_run_window": "Укажите будущее время запуска и более поздний крайний срок начала.",
        "schedule_not_pending": "Задание уже обработано. Обновите страницу.",
        "schedule_conflict": "На это время уже поставлено задание с другими параметрами.",
        "changed_file": "Версия входного файла изменилась.",
        "file_missing": "Входной файл недоступен.",
        "account_unavailable": "Учётная запись недоступна.",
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
        "schedule_title": "Кесте",
        "schedule_file": "Кіріс файлы",
        "schedule_ozon": "Ozon есептеулері",
        "schedule_ozon_store": "Ozon Seller дүкені",
        "schedule_ozon_day": "Есептеу күні",
        "schedule_ozon_submit": "Ozon есебін жоспарлау",
        "schedule_ozon_daily_title": "Кешегі күнге арналған күнделікті Ozon есебі",
        "schedule_ozon_daily_submit": "Күнделікті кесте жасау",
        "schedule_ozon_daily_stop": "Кестені тоқтату",
        "schedule_ozon_daily_stopped": "Кесте тоқтатылды",
        "schedule_ozon_daily_skipped": "Өткізіп алған уақыт аралықтары",
        "schedule_from": "Басталу уақыты (UTC+5)",
        "schedule_until": "Бастаудың соңғы уақыты (UTC+5)",
        "schedule_enqueue": "Жоспарлау",
        "schedule_cancel": "Тапсырмадан бас тарту",
        "schedule_download": "Нәтижені жүктеп алу",
        "schedule_empty": "Жоспарланған іске қосулар әлі жоқ.",
        "schedule_file_hint": "Файлды таңдаңыз немесе UUID:нұсқа мәнін енгізіңіз.",
        "schedule_pending": "Күтілуде",
        "schedule_running": "Орындалуда",
        "schedule_succeeded": "Аяқталды",
        "schedule_failed": "Қате",
        "schedule_cancelled": "Бас тартылды",
        "invalid_schedule": "Нұсқа мен кіріс файлын тексеріңіз.",
        "invalid_source_date": "Есептеу күнін көрсетіңіз.",
        "key_not_found": "Дүкен байланысы қолжетімсіз.",
        "unverified_read": "Бұл дүкеннің есептеулерін оқу қолжетімсіз.",
        "stage_link_required": "ChatGPT-ті қосып, Ozon Seller дүкенін таңдаңыз.",
        "invalid_run_window": "Болашақ басталу уақытын және одан кейінгі соңғы мерзімді көрсетіңіз.",
        "schedule_not_pending": "Тапсырма өңделген. Бетті жаңартыңыз.",
        "schedule_conflict": "Бұл уақытқа басқа параметрлері бар тапсырма қойылған.",
        "changed_file": "Кіріс файлының нұсқасы өзгерді.",
        "file_missing": "Кіріс файлы қолжетімсіз.",
        "account_unavailable": "Тіркелгі қолжетімсіз.",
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
    runs = scheduled_scripts.list_runs(request.user.pk, script.id)
    context["scheduled_runs"] = [(run, context["t"]["schedule_" + run.status]) for run in runs]
    context["daily_ozon_schedules"] = scheduled_scripts.list_daily_ozon(request.user.pk, script.id)
    if active:
        context["schedule_files"] = workspace.list_files(request.user.pk, ".json", 1)[0]
        context["schedule_ozon_stores"] = schedule_views.cabinet_ozon_stores(request.user.pk)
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
    except permissions.AccessDenied as error:
        return _detail(request, script_id, work_scripts.ScriptProblem(error.code, error.http_status))
    except (work_scripts.ScriptProblem, workspace.WorkspaceProblem) as error:
        if error.status == 404 and error.code in {"script_missing", "schedule_missing"}:
            raise Http404 from error
        return _detail(request, script_id, error)
    return redirect("personal_script", script_id=script_id)


def _change(request, script_id):
    owner_id = request.user.pk
    action = request.POST.get("action")
    if action in {"schedule", "schedule_ozon", "cancel_scheduled", "schedule_daily_ozon", "stop_daily_ozon"}:
        schedule_views.cabinet_change(request, script_id, action)
        return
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


def _stage_number(value, minimum=1):
    if type(value) is not int or not minimum <= value <= 2147483647:
        raise work_scripts.ScriptProblem("invalid_script", 422)
    return value


def _summary(script, versions):
    def number(state):
        version = versions.get(state)
        return version.number if version else None

    return {"id": str(script.pk), "slot": script.slot, "label": script.label,
            "active_version": number(ScriptVersion.State.ACTIVE),
            "draft_version": number(ScriptVersion.State.DRAFT)}


@csrf_exempt  # The loopback Stage gateway is authenticated with a service credential.
@never_cache
@require_http_methods(["GET", "POST"])
@record_stage_success
def stage_scripts(request):
    try:
        owner_id = authenticate_stage(request)
        if request.method == "POST":
            values = read_calculation_fields(request, {"slot", "label"})
            label = values["label"]
            if not isinstance(label, str):
                raise work_scripts.ScriptProblem("invalid_script", 422)
            try:
                label.encode("utf-8")
            except UnicodeEncodeError:
                raise work_scripts.ScriptProblem("invalid_script", 422) from None
            script = work_scripts.create_script(owner_id, _stage_number(values["slot"]), label)
            return JsonResponse(_summary(script, {}), status=201)
    except permissions.AccessDenied as error:
        return JsonResponse({"error": error.code}, status=error.http_status)
    except work_scripts.ScriptProblem as error:
        return JsonResponse({"error": error.code}, status=error.status)
    return JsonResponse({"scripts": [
        _summary(script, {row.state: row for row in script.version_rows})
        for script in work_scripts.list_scripts(owner_id)
    ]})


@never_cache
@require_GET
@record_stage_success
def stage_script_detail(request, script_id):
    try:
        owner_id = authenticate_stage(request)
        with transaction.atomic():
            script = work_scripts.get_script(owner_id, script_id)
            versions = {row.state: row for row in script.versions.all()}
    except permissions.AccessDenied as error:
        return JsonResponse({"error": error.code}, status=error.http_status)
    except work_scripts.ScriptProblem as error:
        return JsonResponse({"error": error.code}, status=error.status)
    return JsonResponse({
        **_summary(script, versions),
        "versions": {state: {"number": row.number, "source": row.source, "checked": row.checked_at is not None}
                     for state, row in versions.items()},
        "last_run_version": script.last_run_version,
        "last_run_at": script.last_run_at,
        "last_run_result": script.last_run_result,
    })


@csrf_exempt  # The loopback Stage gateway is authenticated with a service credential.
@never_cache
@require_POST
@record_stage_success
def stage_draft(request, script_id, action):
    try:
        owner_id = authenticate_stage(request)
        if action == "save":
            values = read_calculation_fields(request, {"source", "expected_draft"})
            source = values["source"]
            if not isinstance(source, str):
                raise work_scripts.ScriptProblem("invalid_script", 422)
            draft = work_scripts.save_draft(owner_id, script_id, source,
                                            _stage_number(values["expected_draft"], minimum=0))
            return JsonResponse({"version": draft.number})
        if action == "preview":
            values = read_calculation_fields(request, {"version", "data"})
            number = _stage_number(values["version"])
            result = work_scripts.preview_draft(owner_id, script_id, number, values["data"])
            return JsonResponse({"version": number, "result": result})
        values = read_calculation_fields(request, {"backup_version", "expected_draft"})
        draft = work_scripts.restore_draft(owner_id, script_id, _stage_number(values["backup_version"]),
                                           _stage_number(values["expected_draft"], minimum=0))
        return JsonResponse({"version": draft.number})
    except permissions.AccessDenied as error:
        return JsonResponse({"error": error.code}, status=error.http_status)
    except work_scripts.ScriptProblem as error:
        return JsonResponse({"error": error.code}, status=error.status)


@csrf_exempt  # Only an authenticated local Stage gateway may run a saved version.
@never_cache
@require_POST
@record_stage_success
def stage_run_script(request, script_id):
    try:
        owner_id = authenticate_stage(request)
        values = read_calculation_fields(request, {"version", "data"})
        number = _stage_number(values["version"])
        output = work_scripts.run_active(owner_id, script_id, number, values["data"])
    except permissions.AccessDenied as error:
        return JsonResponse({"error": error.code}, status=error.http_status)
    except work_scripts.ScriptProblem as error:
        return JsonResponse({"error": error.code}, status=error.status)
    return JsonResponse({"result": output, "version": number})
