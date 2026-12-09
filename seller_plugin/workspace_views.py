"""Authenticated browser and Stage HTTP entry points for workspace files."""

import base64
from io import BytesIO
import json
import logging
from urllib.parse import urlencode
from uuid import UUID, uuid4

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import transaction
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from . import native_attachment, permissions, workspace as store
from .accounts import language_for
from .models import StageIdentity
from .sandbox import authenticate_stage, record_stage_success
from .workspace_contract import EXPORT_LINK_SECONDS, EXPORT_NAME, MAX_INLINE_DOWNLOAD_BYTES

LOG = logging.getLogger(__name__)
EXPORT_SALT = "plugin.workspace.export"

WORDS = {
    "ru": {
        "original_upload_hint": "Чтобы сохранить исходный JPEG, загрузите его здесь. Затем откройте карточку файла и скопируйте запрос для подключённого ChatGPT.",
        "chat_prompt": "Запрос для ChatGPT",
        "copy_chat_prompt": "Копировать запрос для ChatGPT",
        "chat_prompt_copied": "Запрос скопирован.",
        "copy_chat_prompt_hint": "Текст выделен. Скопируйте его вручную.",
        "chat_download_prompt": (
            "Скачай оригинал файла Sellrum через download_workspace_file "
            "с file_id={file_id} и copy=current. Ожидаю {size} байт и SHA-256 {digest}. "
            "Сверь байты перед использованием. Если файл недоступен или изменился, сообщи об этом."
        ),
        "chat_read_prompt": (
            "Прочитай файл Sellrum через read_workspace_file с file_id={file_id}. "
            "Текущий размер {size} байт, SHA-256 {digest}. Используй нужные диапазоны. "
            "Если текущий SHA-256 отличается, остановись и сообщи об изменении. "
            "Оригинал целиком доступен кнопкой «Скачать» в кабинете Sellrum."
        ),
        "title": "Мои файлы", "back": "Личный кабинет", "all": "Все файлы",
        "upload": "Загрузить файл", "choose": "Файл", "name": "Название",
        "quota": "Хранилище, байт", "of": "из", "available": "Свободно",
        "search": "Поиск по имени и тексту", "next": "Далее", "previous": "Назад",
        "empty": "Файлы не найдены.", "download": "Скачать", "backup": "Предыдущая копия",
        "export": "Скачать выбранные файлы в ZIP",
        "invalid_export_selection": "Выберите от 1 до 50 файлов для скачивания.",
        "export_too_large": "Общий размер выбранных файлов должен быть не больше 64 МиБ.",
        "export_unavailable": "Выгрузка недоступна. Выберите файлы заново.",
        "file_missing": "Один из выбранных файлов недоступен.",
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
        "original_upload_hint": "JPEG түпнұсқасын сақтау үшін оны осында жүктеңіз. Содан кейін файл карточкасын ашып, қосылған ChatGPT үшін сұрауды көшіріңіз.",
        "chat_prompt": "ChatGPT сұрауы",
        "copy_chat_prompt": "ChatGPT сұрауын көшіру",
        "chat_prompt_copied": "Сұрау көшірілді.",
        "copy_chat_prompt_hint": "Мәтін таңдалды. Оны қолмен көшіріңіз.",
        "chat_download_prompt": (
            "Sellrum файл түпнұсқасын download_workspace_file арқылы "
            "file_id={file_id} және copy=current параметрлерімен жүктеп ал. "
            "Күтілетін өлшемі {size} байт, SHA-256 {digest}. Қолданар алдында байттарын тексер. "
            "Файл қолжетімсіз немесе өзгерген болса, хабарла."
        ),
        "chat_read_prompt": (
            "Sellrum файлын read_workspace_file арқылы file_id={file_id} параметрімен оқы. "
            "Қазіргі өлшемі {size} байт, SHA-256 {digest}. Қажетті ауқымдарды пайдалан. "
            "Қазіргі SHA-256 сәйкес келмесе, тоқтап, файл өзгергенін хабарла. "
            "Түпнұсқаны толығымен Sellrum кабинетінде «Жүктеп алу» батырмасымен алуға болады."
        ),
        "title": "Менің файлдарым", "back": "Жеке кабинет", "all": "Барлық файлдар",
        "upload": "Файл жүктеу", "choose": "Файл", "name": "Атауы",
        "quota": "Қойма, байт", "of": "/", "available": "Бос орын",
        "search": "Атауы және мәтіні бойынша іздеу", "next": "Келесі", "previous": "Алдыңғы",
        "empty": "Файлдар табылмады.", "download": "Жүктеп алу", "backup": "Алдыңғы көшірме",
        "export": "Таңдалған файлдарды ZIP ретінде жүктеп алу",
        "invalid_export_selection": "Жүктеп алу үшін 1–50 файл таңдаңыз.",
        "export_too_large": "Таңдалған файлдардың жалпы көлемі 64 МиБ-тан аспауы керек.",
        "export_unavailable": "Жүктеп алу қолжетімсіз. Файлдарды қайта таңдаңыз.",
        "file_missing": "Таңдалған файлдардың бірі қолжетімсіз.",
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
    context = _context(request, error)
    prompt_key = "chat_download_prompt" if row.size <= MAX_INLINE_DOWNLOAD_BYTES else "chat_read_prompt"
    chat_prompt = context["t"][prompt_key].format(file_id=row.pk, size=row.size, digest=row.digest)
    return render(request, "seller_plugin/workspace_file.html",
                  {**context, "file": row, "confirmation": confirmation, "chat_prompt": chat_prompt},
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


def _export_link(owner, identity, selection):
    ticket = signing.dumps({
        "owner": owner,
        "identity": identity,
        "revisions": {str(row.pk): row.revision for row in selection},
    }, salt=EXPORT_SALT, compress=True)
    return settings.PUBLIC_ORIGIN + reverse("workspace_export") + "?" + urlencode({"ticket": ticket})


def _export_link_current(owner, identity):
    if not settings.STAGE_LINK_ENABLED or not StageIdentity.objects.filter(
        pk=identity, owner_id=owner, owner__is_active=True, owner__customer_account__isnull=False,
        issuer=settings.STAGE_OIDC_ISSUER,
    ).exists():
        raise store.WorkspaceProblem("export_unavailable", 404)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def export_files(request):
    owner = request.user.pk
    identity = None
    try:
        if request.method == "POST":
            files = store.export_selection(owner, request.POST.getlist("file_ids"))
        else:
            try:
                ticket = request.GET.get("ticket", "")
                if not ticket or len(ticket) > 8192:
                    raise signing.BadSignature
                claim = signing.loads(ticket, salt=EXPORT_SALT, max_age=EXPORT_LINK_SECONDS)
            except signing.BadSignature:
                raise store.WorkspaceProblem("export_unavailable", 404) from None
            if claim["owner"] != owner:
                raise store.WorkspaceProblem("export_unavailable", 404)
            identity = claim["identity"]
            _export_link_current(owner, identity)
            revisions = claim["revisions"]
            files = store.export_selection(owner, list(revisions))
            if any(row.revision != revisions[str(row.pk)] for row in files):
                raise store.WorkspaceProblem("changed_file", 409)
        archive = store.build_export(owner, files)
        if identity is not None:
            try:
                _export_link_current(owner, identity)
            except store.WorkspaceProblem:
                archive.close()
                raise
    except store.WorkspaceProblem as problem:
        return render(request, "seller_plugin/workspace_export_error.html",
                      _context(request, problem), status=problem.status)

    response = FileResponse(archive, as_attachment=True, filename=EXPORT_NAME, content_type="application/zip")
    response["X-Content-Type-Options"] = "nosniff"
    response["Referrer-Policy"] = "no-referrer"
    receipt = uuid4().hex
    response["X-Plugin-Export-ID"] = receipt
    LOG.info("workspace_export request_id=%s files=%d", receipt, len(files))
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


def _inline_download(owner, file_id, copy):
    if copy not in ("current", "previous"):
        raise _bad()
    previous = copy == "previous"
    version = store.get_file(owner, file_id)
    size = version.previous_size if previous else version.size
    digest = version.previous_digest if previous else version.digest
    if not digest:
        raise store.WorkspaceProblem("no_previous", 409)
    if size > MAX_INLINE_DOWNLOAD_BYTES:
        raise store.WorkspaceProblem("file_too_large", 413)
    row = store.get_file(owner, file_id, content=not previous, previous=previous)
    store._expected(row, version.revision)
    content = bytes(row.previous_content if previous else row.content)
    mime_type = "application/octet-stream"
    for candidate, (extensions, _) in native_attachment._ATTACHMENT_TYPES.items():
        if row.name.lower().endswith(extensions) and native_attachment._matches_format(content, candidate):
            mime_type = candidate
            break
    return {"id": str(row.pk), "name": row.name, "copy": copy, "revision": row.revision,
            "size": size, "sha256": digest, "mime_type": mime_type,
            "data": base64.b64encode(content).decode("ascii")}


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
    if action == "download":
        return _inline_download(owner, file_id, body.get("copy", "current"))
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
        if action == "export":
            files = store.export_selection(owner, body.get("file_ids"))
            return JsonResponse({
                "download_url": _export_link(owner, request._stage_identity_id, files),
                "filename": EXPORT_NAME, "mime_type": "application/zip",
                "expires_in_seconds": EXPORT_LINK_SECONDS,
                "files": [store.metadata(row) for row in files],
            })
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
