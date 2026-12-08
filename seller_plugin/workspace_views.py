"""Authenticated browser and Stage HTTP entry points for workspace files."""

import base64
from io import BytesIO
import json
from uuid import UUID

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from . import native_attachment, permissions, workspace as store
from .accounts import language_for
from .sandbox import authenticate_stage, record_stage_success

WORDS = {
    "ru": {
        "title": "Мои файлы", "back": "Личный кабинет", "all": "Все файлы",
        "upload": "Загрузить файл", "choose": "Файл", "name": "Название",
        "quota": "Хранилище, байт", "of": "из", "available": "Свободно",
        "search": "Поиск по имени и тексту", "next": "Далее", "previous": "Назад",
        "empty": "Файлы не найдены.", "download": "Скачать", "backup": "Предыдущая копия",
        "replace": "Заменить содержимое", "rename": "Переименовать", "restore": "Восстановить",
        "delete": "Удалить", "approve": "Подтверждаю удаление файла и предыдущей копии",
        "make_code": "Выдать код удаления для ChatGPT", "code": "Код действует 5 минут",
        "revision": "Версия", "size": "Размер, байт", "max_size": "До 8 МиБ на файл",
        "bad_name": "Проверьте название файла.", "name_taken": "Файл с таким названием уже есть.",
        "changed_file": "Версия изменилась. Проверьте файл и повторите действие.",
        "file_too_large": "Файл больше 8 МиБ.", "quota_exceeded": "В хранилище недостаточно места.",
        "confirmation_required": "Подтвердите удаление.", "no_previous": "Предыдущей копии нет.",
        "invalid_request": "Проверьте данные формы.",
    },
    "kk": {
        "title": "Менің файлдарым", "back": "Жеке кабинет", "all": "Барлық файлдар",
        "upload": "Файл жүктеу", "choose": "Файл", "name": "Атауы",
        "quota": "Қойма, байт", "of": "/", "available": "Бос орын",
        "search": "Атауы және мәтіні бойынша іздеу", "next": "Келесі", "previous": "Алдыңғы",
        "empty": "Файлдар табылмады.", "download": "Жүктеп алу", "backup": "Алдыңғы көшірме",
        "replace": "Мазмұнын ауыстыру", "rename": "Атауын өзгерту", "restore": "Қалпына келтіру",
        "delete": "Жою", "approve": "Файлды және алдыңғы көшірмені жоюды растаймын",
        "make_code": "ChatGPT үшін жою кодын алу", "code": "Код 5 минут жарамды",
        "revision": "Нұсқа", "size": "Өлшемі, байт", "max_size": "Бір файлға 8 МиБ дейін",
        "bad_name": "Файл атауын тексеріңіз.", "name_taken": "Бұл атаумен файл бар.",
        "changed_file": "Нұсқа өзгерді. Файлды тексеріп, әрекетті қайталаңыз.",
        "file_too_large": "Файл 8 МиБ-тан үлкен.", "quota_exceeded": "Қоймада орын жеткіліксіз.",
        "confirmation_required": "Жоюды растаңыз.", "no_previous": "Алдыңғы көшірме жоқ.",
        "invalid_request": "Пішін деректерін тексеріңіз.",
    },
}


def limit_multipart(get_response):
    def respond(request):
        if request.content_type == "multipart/form-data":
            length = _integer(request.META.get("CONTENT_LENGTH"))
            if length is None or length > store.MAX_FILE_BYTES + 256 * 1024:
                return HttpResponse(WORDS[language_for(request)]["file_too_large"], status=413)
        return get_response(request)
    return respond


def _integer(value, *, default=None):
    if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 12:
        return int(value)
    return default


def _bad():
    return store.WorkspaceProblem("invalid_request", 422)


def _upload(request, field):
    upload = request.FILES.get(field)
    if upload is None:
        raise _bad()
    if upload.size > store.MAX_FILE_BYTES:
        raise store.WorkspaceProblem("file_too_large", 413)
    return upload.name, upload.read()


def _context(request, error=None):
    lang = language_for(request)
    labels = WORDS[lang]
    return {"lang": lang, "t": labels, "title": labels["title"],
            "problem": labels.get(error.code) if error else None,
            "quota": store.quota(request.user.pk)}


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def files_index(request):
    owner = request.user.pk
    error = None
    searching = request.method == "POST" and request.POST.get("action") == "search"
    if request.method == "POST" and not searching:
        try:
            upload_name, data = _upload(request, "file")
            row, _ = store.create_file(owner, request.POST.get("name") or upload_name, data)
            return redirect("workspace_detail", file_id=row.pk)
        except store.WorkspaceProblem as problem:
            error = problem
    query = request.POST.get("q", "")[:120].strip() if searching else ""
    params = request.POST if searching else request.GET
    page = max(1, min(1000000, _integer(params.get("page"), default=1)))
    files, more = store.list_files(owner, query, page)
    context = {**_context(request, error), "files": files, "query": query,
               "next_page": page + 1 if more else None, "previous_page": page - 1 if page > 1 else None}
    return render(request, "seller_plugin/workspace.html", context, status=error.status if error else 200)


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def file_detail(request, file_id):
    owner = request.user.pk
    error = None
    confirmation = None
    if request.method == "POST":
        try:
            revision = _integer(request.POST.get("revision"))
            action = request.POST.get("action")
            if action == "replace":
                _, data = _upload(request, "file")
                store.update_file(owner, file_id, revision, data)
            elif action == "rename":
                store.rename_file(owner, file_id, revision, request.POST.get("name", ""))
            elif action == "restore":
                store.restore_file(owner, file_id, revision)
            elif action in {"delete", "delete_code"}:
                if request.POST.get("approve") != "yes":
                    raise store.WorkspaceProblem("confirmation_required", 403)
                confirmation = store.delete_confirmation(owner, file_id, revision)
                if action == "delete":
                    store.delete_file(owner, file_id, revision, confirmation)
                    return redirect("workspace")
            else:
                raise _bad()
            if confirmation is None:
                return redirect("workspace_detail", file_id=file_id)
        except store.WorkspaceProblem as problem:
            error = problem
    try:
        row = store.get_file(owner, file_id)
    except store.WorkspaceProblem as problem:
        raise Http404 from problem
    return render(request, "seller_plugin/workspace_file.html",
                  {**_context(request, error), "file": row, "confirmation": confirmation},
                  status=error.status if error else 200)


@login_required
@never_cache
@require_GET
def file_download(request, file_id):
    previous = request.GET.get("copy") == "previous"
    try:
        row = store.get_file(request.user.pk, file_id, content=not previous, previous=previous)
    except store.WorkspaceProblem as error:
        raise Http404 from error
    data = row.previous_content if previous else row.content
    if data is None:
        raise Http404
    name = f"previous-{row.name}" if previous else row.name
    response = FileResponse(BytesIO(data), as_attachment=True, filename=name,
                            content_type="application/octet-stream")
    response["X-Content-Type-Options"] = "nosniff"
    return response


def _parse_field(body, key, kind, minimum=0, maximum=1_000_000):
    value = body.get(key)
    if type(value) is not kind:
        raise _bad()
    size = value if kind is int else len(value)
    if not minimum <= size <= maximum:
        raise _bad()
    return value


def _file_id(body):
    try:
        return UUID(_parse_field(body, "file_id", str, 36, 36))
    except ValueError:
        raise _bad() from None


def _payload(body):
    content = _parse_field(body, "content", str, maximum=(store.MCP_WRITE_BYTES + 2) // 3 * 4)
    encoding = body.get("encoding", "utf8")
    try:
        if encoding == "utf8":
            data = content.encode("utf-8")
        elif encoding == "base64":
            data = base64.b64decode(content, validate=True)
        else:
            raise _bad()
    except ValueError:
        raise _bad() from None
    if len(data) > store.MCP_WRITE_BYTES:
        raise store.WorkspaceProblem("file_too_large", 413)
    return data


def _read_chunk(row, body):
    offset = _parse_field(body, "offset", int, maximum=store.MAX_FILE_BYTES)
    size = _parse_field(body, "size", int, 1, store.MCP_READ_BYTES)
    chunk = row.content[offset:offset + size]
    end = offset + len(chunk)
    try:
        content, encoding = chunk.decode("utf-8"), "utf8"
    except UnicodeDecodeError:
        content, encoding = base64.b64encode(chunk).decode("ascii"), "base64"
    return {"file": store.metadata(row), "content": content, "encoding": encoding,
            "offset": offset, "next_offset": end if end < row.size else None}


def _dispatch(owner, action, body):
    if action == "list":
        query = _parse_field(body, "query", str, maximum=120)
        page = _parse_field(body, "page", int, 1)
        files, more = store.list_files(owner, query.strip(), page)
        return {"files": [store.metadata(row) for row in files], "quota": store.quota(owner),
                "next_page": page + 1 if more else None}
    if action == "create":
        row, created = store.create_file(owner, _parse_field(body, "name", str, 1, 255), _payload(body))
        return {"file": store.metadata(row), "created": created, "quota": store.quota(owner)}
    file_id = _file_id(body)
    if action == "read":
        return _read_chunk(store.get_file(owner, file_id, content=True), body)
    revision = _parse_field(body, "revision", int, 1, 2147483647)
    if action == "update":
        row = store.update_file(owner, file_id, revision, _payload(body))
    elif action == "rename":
        row = store.rename_file(owner, file_id, revision, _parse_field(body, "name", str, 1, 255))
    elif action == "restore":
        row = store.restore_file(owner, file_id, revision)
    elif action == "delete":
        result = store.delete_file(owner, file_id, revision, _parse_field(body, "confirmation", str, 1, 512))
        return {**result, "quota": store.quota(owner)}
    else:
        raise _bad()
    return {"file": store.metadata(row), "quota": store.quota(owner)}


@csrf_exempt  # Accept only the dedicated credential from the authenticated local Stage gateway.
@never_cache
@require_POST
@record_stage_success
def stage_files(request):
    try:
        owner = authenticate_stage(request)
        if request.content_type != "application/json":
            raise _bad()
        payload = request.read(256 * 1024 + 1)
        if len(payload) > 256 * 1024:
            raise store.WorkspaceProblem("file_too_large", 413)
        try:
            body = json.loads(payload)
        except (ValueError, RecursionError):
            raise _bad() from None
        if not isinstance(body, dict):
            raise _bad()
        action = body.get("action")
        attachment_actions = {
            "import_png": "image/png", "import_pdf": "application/pdf",
            "import_attachment": None, "import_attachment_batch": None,
        }
        if not isinstance(action, str) or action not in attachment_actions:
            return JsonResponse(_dispatch(owner, action, body))
        identity_id = request._stage_identity_id
        receipt = request.headers.get("X-Plugin-Request-ID", "")
        batch = action == "import_attachment_batch"
        if batch:
            attachments = native_attachment.read_attachment_batch(body.get("files"), receipt)
        else:
            attachments = [native_attachment.read_attachment(body.get("file"), attachment_actions[action], receipt)]
        with transaction.atomic():
            if authenticate_stage(request) != owner or request._stage_identity_id != identity_id:
                raise permissions.AccessDenied("stage_link_required", 403)
            saved, quota = store.create_attachments(owner, attachments)
        if batch:
            return JsonResponse({"files": saved, "quota": quota})
        return JsonResponse({**saved[0], "quota": quota})
    except permissions.AccessDenied as error:
        return JsonResponse({"error": error.code}, status=error.http_status)
    except store.WorkspaceProblem as error:
        return JsonResponse({"error": error.code}, status=error.status)
