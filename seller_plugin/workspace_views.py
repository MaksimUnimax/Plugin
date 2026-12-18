"""Authenticated browser and Stage HTTP entry points for workspace files."""

from asyncio import to_thread
import json
import logging
from uuid import uuid4

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.utils import timezone
from django.core.files.uploadhandler import StopUpload, TemporaryFileUploadHandler
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from . import permissions
from .disk.files import Disk
from .disk import blocks
from .disk.ledger import DiskError, quota
from .disk.service import execute
from .accounts import language_for
from .models import StageIdentity, WorkspaceExport
from .sandbox import authenticate_stage, record_stage_success
from .workspace_contract import EXPORT_NAME

LOG = logging.getLogger(__name__)

WORDS = {
    "ru": {
        "title": "Мои файлы", "back": "Личный кабинет", "all": "Все файлы",
        "upload": "Загрузить файл", "choose": "Файл", "name": "Название",
        "quota": "Хранилище, байт", "of": "из", "available": "Свободно",
        "search": "Поиск по имени и тексту", "next": "Далее", "previous": "Назад",
        "empty": "Файлы не найдены.", "download": "Скачать", "backup": "Предыдущая копия",
        "export": "Скачать выбранные файлы в ZIP",
        "invalid_export_selection": "Выберите файлы для скачивания.",
        "export_unavailable": "Выгрузка недоступна. Выберите файлы заново.",
        "file_in_use": "Файл связан с сохранённым заданием.",
        "file_missing": "Один из выбранных файлов недоступен.",
        "replace": "Заменить содержимое", "rename": "Переименовать", "restore": "Восстановить",
        "delete": "Удалить", "approve": "Подтверждаю удаление файла и предыдущей копии",
        "revision": "Версия", "size": "Размер, байт", "export_all": "Скачать все файлы в ZIP",
        "bad_name": "Проверьте название файла.", "name_taken": "Файл с таким названием уже есть.",
        "changed_file": "Версия изменилась. Проверьте файл и повторите действие.",
        "quota_exceeded": "В хранилище недостаточно места.",
        "confirmation_required": "Подтвердите удаление.", "no_previous": "Предыдущей копии нет.",
        "invalid_request": "Проверьте данные формы.",
    },
    "kk": {
        "title": "Менің файлдарым", "back": "Жеке кабинет", "all": "Барлық файлдар",
        "upload": "Файл жүктеу", "choose": "Файл", "name": "Атауы",
        "quota": "Қойма, байт", "of": "/", "available": "Бос орын",
        "search": "Атауы және мәтіні бойынша іздеу", "next": "Келесі", "previous": "Алдыңғы",
        "empty": "Файлдар табылмады.", "download": "Жүктеп алу", "backup": "Алдыңғы көшірме",
        "export": "Таңдалған файлдарды ZIP ретінде жүктеп алу",
        "invalid_export_selection": "Жүктеп алу үшін файлдарды таңдаңыз.",
        "export_unavailable": "Жүктеп алу қолжетімсіз. Файлдарды қайта таңдаңыз.",
        "file_in_use": "Файл сақталған тапсырмамен байланысты.",
        "file_missing": "Таңдалған файлдардың бірі қолжетімсіз.",
        "replace": "Мазмұнын ауыстыру", "rename": "Атауын өзгерту", "restore": "Қалпына келтіру",
        "delete": "Жою", "approve": "Файлды және алдыңғы көшірмені жоюды растаймын",
        "revision": "Нұсқа", "size": "Өлшемі, байт", "export_all": "Барлық файлдарды ZIP ретінде жүктеу",
        "bad_name": "Файл атауын тексеріңіз.", "name_taken": "Бұл атаумен файл бар.",
        "changed_file": "Нұсқа өзгерді. Файлды тексеріп, әрекетті қайталаңыз.",
        "quota_exceeded": "Қоймада орын жеткіліксіз.",
        "confirmation_required": "Жоюды растаңыз.", "no_previous": "Алдыңғы көшірме жоқ.",
        "invalid_request": "Пішін деректерін тексеріңіз.",
    },
}


class DiskUpload(TemporaryFileUploadHandler):
    """Bound the upload by account capacity. Headers and multipart boundaries are free."""
    def receive_data_chunk(self, raw_data, start):
        if start + len(raw_data) > self.request.disk_capacity:
            self.request.over_quota = True
            raise StopUpload()
        return super().receive_data_chunk(raw_data, start)


def workspace_uploads(get_response):
    def respond(request):
        if request.content_type == "multipart/form-data" and request.path_info.startswith("/workspace/"):
            if not request.user.is_authenticated:
                return HttpResponse(status=403)
            request.disk_capacity = Disk(request.user.pk).transfer_capacity()
            request.upload_handlers = [DiskUpload(request)]
        return get_response(request)
    return respond


class DiskResponse(FileResponse):
    """Keep the original lazy FileResponse path for WSGI and stream under ASGI too."""
    block_size = blocks.BLOCK

    async def __aiter__(self):
        while part := await to_thread(self.file_to_stream.read, self.block_size):
            yield part


def _integer(value, *, default=None):
    if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 12:
        return int(value)
    return default


def _bad():
    return DiskError("invalid_request", 422)


def _upload(request, field):
    upload = request.FILES.get(field)
    if getattr(request, "over_quota", False):
        raise DiskError("quota_exceeded", 413)
    if upload is None:
        raise _bad()
    return upload.name, upload


def _context(request, error=None):
    lang = language_for(request)
    labels = WORDS[lang]
    return {"lang": lang, "t": labels, "title": labels["title"],
            "problem": labels.get(error.code) if error else None,
            "quota": quota(request.user.pk)}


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
            row, _ = Disk(owner).create(request.POST.get("name") or upload_name, data)
            return redirect("workspace_detail", file_id=row.pk)
        except DiskError as problem:
            error = problem
    query = request.POST.get("q", "")[:120].strip() if searching else ""
    params = request.POST if searching else request.GET
    page = max(1, min(1000000, _integer(params.get("page"), default=1)))
    files, more = Disk(owner).listing(query, page)
    context = {**_context(request, error), "files": files, "query": query,
               "next_page": page + 1 if more else None, "previous_page": page - 1 if page > 1 else None}
    return render(request, "seller_plugin/workspace.html", context, status=error.status if error else 200)


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def file_detail(request, file_id):
    owner = request.user.pk
    error = None
    if request.method == "POST":
        try:
            revision = _integer(request.POST.get("revision"))
            action = request.POST.get("action")
            disk = Disk(owner)
            if action == "replace":
                disk.change(file_id, revision, "update", _upload(request, "file")[1])
            elif action == "rename":
                disk.change(file_id, revision, "rename", request.POST.get("name", ""))
            elif action == "restore":
                disk.change(file_id, revision, "restore")
            elif action == "delete":
                if request.POST.get("approve") != "yes":
                    raise DiskError("confirmation_required", 403)
                disk.change(file_id, revision, "delete")
                return redirect("workspace")
            else:
                raise _bad()
            return redirect("workspace_detail", file_id=file_id)
        except DiskError as problem:
            error = problem
    try:
        row = Disk(owner).get(file_id)
    except DiskError as problem:
        raise Http404 from problem
    return render(request, "seller_plugin/workspace_file.html",
                  {**_context(request, error), "file": row},
                  status=error.status if error else 200)


@login_required
@never_cache
@require_GET
def file_download(request, file_id):
    previous = request.GET.get("copy") == "previous"
    try:
        revision = _integer(request.GET["revision"], default=0) if "revision" in request.GET else None
        row = Disk(request.user.pk).get(file_id, revision=revision)
        data = blocks.snapshot(row, previous)
    except DiskError as error:
        raise Http404 from error
    name = f"previous-{row.name}" if previous else row.name
    response = DiskResponse(data, as_attachment=True, filename=name,
                            content_type="application/octet-stream")
    response["X-Content-Type-Options"] = "nosniff"
    return response


def _export_link_current(owner, identity):
    if settings.CHATGPT_OAUTH_ENABLED:
        from .direct_oauth import workspace_link_active
        if workspace_link_active(owner, identity):
            return
    if not settings.STAGE_LINK_ENABLED or not StageIdentity.objects.filter(
        pk=identity, owner_id=owner, owner__is_active=True, owner__customer_account__isnull=False,
        issuer=settings.STAGE_OIDC_ISSUER, channel=StageIdentity.Channel.STAGE,
    ).exists():
        raise DiskError("export_unavailable", 404)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def export_files(request):
    owner = request.user.pk
    identity = None
    try:
        if request.method == "POST":
            if request.POST.get("all") == "yes":
                files = list(Disk(owner).rows)
                if not files:
                    raise DiskError("invalid_export_selection")
            else:
                files = Disk(owner).selection(request.POST.getlist("file_ids"))
        else:
            ticket = request.GET.get("ticket", "")
            if len(ticket) != 32 or any(ch not in "0123456789abcdef" for ch in ticket):
                raise DiskError("export_unavailable", 404)
            claim = WorkspaceExport.objects.filter(
                pk=ticket, identity__owner_id=owner, expires__gt=timezone.now()).first()
            if claim is None:
                raise DiskError("export_unavailable", 404)
            identity = claim.identity_id
            _export_link_current(owner, identity)
            revisions = claim.revisions
            files = Disk(owner).selection(list(revisions))
            if any(row.revision != revisions[str(row.pk)] for row in files):
                raise DiskError("changed_file", 409)
        archive = Disk(owner).archive(files)
        if identity is not None:
            try:
                _export_link_current(owner, identity)
            except DiskError:
                archive.close()
                raise
    except DiskError as problem:
        return render(request, "seller_plugin/workspace_export_error.html",
                      _context(request, problem), status=problem.status)

    response = DiskResponse(archive, as_attachment=True, filename=EXPORT_NAME, content_type="application/zip")
    response["X-Content-Type-Options"] = "nosniff"
    response["Referrer-Policy"] = "no-referrer"
    receipt = uuid4().hex
    response["X-Plugin-Export-ID"] = receipt
    LOG.info("workspace_export request_id=%s files=%d", receipt, len(files))
    return response


@csrf_exempt  # Accept only the dedicated credential from the authenticated local Stage gateway.
@never_cache
@require_POST
@record_stage_success
def stage_files(request):
    try:
        owner = authenticate_stage(request)
        if request.content_type != "application/json":
            raise _bad()
        try:
            body = json.load(request)
        except (ValueError, RecursionError):
            raise _bad() from None
        if not isinstance(body, dict):
            raise _bad()
        action = body.get("action")
        identity_id = request._stage_identity_id

        def check_stage():
            if authenticate_stage(request) != owner or request._stage_identity_id != identity_id:
                raise permissions.AccessDenied("stage_link_required", 403)

        return JsonResponse(execute(
            owner, identity_id, action, body, request.headers.get("X-Plugin-Request-ID", ""), check_stage,
        ))
    except permissions.AccessDenied as error:
        return JsonResponse({"error": error.code}, status=error.http_status)
    except DiskError as error:
        return JsonResponse({"error": error.code}, status=error.status)
