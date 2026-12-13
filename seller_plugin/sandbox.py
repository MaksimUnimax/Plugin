"""Run a calculation through the local socket without passing account data."""

from functools import partial, wraps
from hmac import compare_digest
import json
import logging
import socket

from django import forms
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone, translation
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods, require_POST

from . import permissions
from .accounts import consume_request_budget, language_for
from .manager_funnel import record_member_milestone
from .models import StageIdentity


LOG = logging.getLogger(__name__)


WORDS = {
    "ru": {
        "title": "Песочница", "back": "Личный кабинет", "source": "Код Starlark", "data": "Данные JSON",
        "source_file": "Файл Starlark", "data_file": "Файл JSON",
        "file_priority": "Если выбран файл, расчёт использует его вместо соответствующего текстового поля.",
        "run": "Выполнить расчёт", "result": "Результат",
        "instructions": "Входные данные доступны как data. Сохраните результат в result как объект JSON.",
        "bad_input": "Введите объект JSON.", "too_large": "Код или данные превышают допустимый размер.",
        "unavailable": "Исполнитель временно недоступен.", "rejected": "Исполнитель отклонил скрипт.",
        "limit": "Превышен лимит запусков. Повторите через минуту.",
        "step_limit": "Превышен лимит шагов.", "output_limit": "Результат превышает 16 КиБ.",
        "result_object_required": "Запишите итоговый объект в result.",
    },
    "kk": {
        "title": "Оқшауланған орта", "back": "Жеке кабинет", "source": "Starlark коды", "data": "JSON деректері",
        "source_file": "Starlark файлы", "data_file": "JSON файлы",
        "file_priority": "Файл таңдалса, есеп тиісті мәтін өрісінің орнына сол файлды пайдаланады.",
        "run": "Есептеуді орындау", "result": "Нәтиже",
        "instructions": "Кіріс деректері data ішінде. Нәтижені JSON нысаны түрінде result ішіне сақтаңыз.",
        "bad_input": "JSON нысанын енгізіңіз.", "too_large": "Код немесе деректер рұқсат етілген өлшемнен асты.",
        "unavailable": "Орындаушы уақытша қолжетімсіз.", "rejected": "Орындаушы скриптті қабылдамады.",
        "limit": "Іске қосу шегінен астыңыз. Бір минуттан кейін қайталаңыз.",
        "step_limit": "Қадамдар шегінен асты.", "output_limit": "Нәтиже 16 КиБ шегінен асты.",
        "result_object_required": "Қорытынды нысанды result ішіне жазыңыз.",
    },
}
MAX_REQUEST_BYTES = 128 * 1024
MAX_SOURCE_BYTES = 16 * 1024
MAX_REPLY_BYTES = 17 * 1024


class CalculationForm(forms.Form):
    source = forms.CharField(required=False, max_length=MAX_SOURCE_BYTES, strip=False,
                             widget=forms.Textarea(attrs={"rows": 9}))
    source_file = forms.FileField(required=False)
    data = forms.CharField(required=False, max_length=MAX_REQUEST_BYTES,
                           widget=forms.Textarea(attrs={"rows": 5}))
    data_file = forms.FileField(required=False)

    def read_input(self, field, byte_limit):
        upload = self.cleaned_data[field + "_file"]
        if upload is None:
            return self.cleaned_data[field]
        if upload.size > byte_limit:
            raise OverflowError
        return upload.read().decode("utf-8-sig")


def calculate(address, envelope):
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(7)
        client.connect(address)
        client.sendall(envelope)
        client.shutdown(socket.SHUT_WR)
        with client.makefile("rb") as response:
            payload = response.read(MAX_REPLY_BYTES + 1)
    if len(payload) > MAX_REPLY_BYTES:
        raise ValueError("Invalid sandbox reply size")
    reply = json.loads(payload)
    if not isinstance(reply, dict) or not (
        isinstance(reply.get("result"), dict) or isinstance(reply.get("error"), str)
    ):
        raise ValueError("Invalid sandbox reply")
    return reply


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def sandbox(request):
    lang = language_for(request)
    words = WORDS[lang]
    address = settings.SANDBOX_SOCKET
    form = None
    problem = None
    result = None
    status = 200
    if address:
        form = CalculationForm(
            request.POST if request.method == "POST" else None,
            request.FILES if request.method == "POST" else None,
            initial={"source": 'result = {"total": data["a"] + data["b"]}', "data": '{"a": 8, "b": 5}'},
        )
        for field in form.fields:
            form.fields[field].label = words[field]
        if request.method == "POST":
            with translation.override(lang):
                if form.is_valid():
                    try:
                        source = form.read_input("source", MAX_SOURCE_BYTES)
                        data = json.loads(form.read_input("data", MAX_REQUEST_BYTES))
                    except OverflowError:
                        problem, status = "too_large", 422
                    except (ValueError, RecursionError):
                        problem, status = "bad_input", 422
                    else:
                        problem, output, status = run_calculation(request.user.pk, source, data)
                        if output is not None:
                            result = json.dumps(output, ensure_ascii=False, indent=2)
                else:
                    status = 422
    else:
        problem = "unavailable"
        if request.method == "POST":
            status = 503
    return render(request, "seller_plugin/sandbox.html", {
        "lang": lang, "title": words["title"], "t": words, "form": form,
        "problem": words.get(problem), "result": result,
    }, status=status)


@csrf_exempt  # The calculation API accepts only a dedicated ChatConnection bearer.
@never_cache
@require_POST
def chat_calculation(request):
    try:
        connection = permissions.authenticate_chat(request.headers.get("Authorization", ""))
    except permissions.AccessDenied as error:
        return JsonResponse({"error": error.code}, status=error.http_status)
    return _calculation_response(request, connection.owner_id)


def record_stage_success(view=None, *, business_operation=None):
    if view is None:
        return partial(record_stage_success, business_operation=business_operation)

    @wraps(view)
    def wrapped(request, *args, **kwargs):
        response = view(request, *args, **kwargs)
        identity_id = getattr(request, "_stage_identity_id", None)
        if identity_id is not None and 200 <= response.status_code < 300:
            observed = timezone.now()
            try:
                StageIdentity.objects.filter(pk=identity_id).filter(
                    Q(last_mcp_call_at__isnull=True) | Q(last_mcp_call_at__lt=observed),
                ).update(last_mcp_call_at=observed)
            except DatabaseError:
                # A telemetry failure must not turn an already applied mutation into a retriable error.
                LOG.warning("Could not update Stage connection activity")
            subject = str(request._stage_owner_id)
            record_member_milestone("mcp_connection_verified", subject, {"channel": "mcp_stage"})
            if business_operation is not None:
                record_member_milestone("first_business_task_success", subject, {"operation": business_operation})
        return response
    return wrapped


@csrf_exempt  # Authenticated only by the local Stage service.
@never_cache
@require_POST
@record_stage_success
def stage_calculation(request):
    try:
        owner_id = authenticate_stage(request)
    except permissions.AccessDenied as error:
        return JsonResponse({"error": error.code}, status=error.http_status)
    return _calculation_response(request, owner_id)


def authenticate_stage(request):
    kind, _, bearer = request.headers.get("Authorization", "").partition(" ")
    if (not settings.STAGE_LINK_ENABLED or request.META.get("REMOTE_ADDR") not in {"127.0.0.1", "::1"}
            or kind.lower() != "bearer" or not bearer.isascii()
            or not compare_digest(bearer, settings.STAGE_CALC_SERVICE_TOKEN)):
        raise permissions.AccessDenied("login_required", 401)
    if request.headers.get("X-Plugin-Stage-Issuer") != settings.STAGE_OIDC_ISSUER:
        raise permissions.AccessDenied("login_required", 401)
    subject = request.headers.get("X-Plugin-Stage-Subject", "")
    if not 1 <= len(subject) <= 255 or not subject.isascii() or not subject.isprintable():
        raise permissions.AccessDenied("invalid_request", 400)
    identity = StageIdentity.objects.filter(
        issuer=settings.STAGE_OIDC_ISSUER, subject=subject, channel=StageIdentity.Channel.STAGE,
        owner__is_active=True, owner__customer_account__isnull=False,
    ).values_list("pk", "owner_id").first()
    if identity is None:
        raise permissions.AccessDenied("stage_link_required", 403)
    request._stage_identity_id, request._stage_owner_id = identity
    return request._stage_owner_id


def read_calculation_fields(request, keys):
    try:
        if request.content_type != "application/json":
            raise ValueError
        payload = request.body
        if len(payload) > MAX_REQUEST_BYTES:
            raise permissions.AccessDenied("too_large", 422)
        values = json.loads(payload)
        if not isinstance(values, dict) or values.keys() != keys:
            raise ValueError
    except (ValueError, RecursionError):
        raise permissions.AccessDenied("invalid_request", 400) from None
    return values


def _calculation_response(request, owner_id):
    try:
        values = read_calculation_fields(request, {"source", "data"})
    except permissions.AccessDenied as error:
        return JsonResponse({"error": error.code}, status=error.http_status)
    problem, result, status = run_calculation(owner_id, values["source"], values["data"])
    return JsonResponse({"error": problem} if problem else {"result": result}, status=status)


def run_calculation(owner_id, source, data):
    address = settings.SANDBOX_SOCKET
    if not address:
        return "unavailable", None, 503
    if not consume_request_budget("sandbox", owner_id, 30, 60):
        return "limit", None, 429
    if not isinstance(source, str) or not source or not isinstance(data, dict):
        return "bad_input", None, 422
    try:
        envelope = json.dumps({"source": source, "input": data}, ensure_ascii=False, allow_nan=False).encode()
        if len(source.encode()) > MAX_SOURCE_BYTES or len(envelope) > MAX_REQUEST_BYTES:
            return "too_large", None, 422
    except (ValueError, RecursionError):
        return "bad_input", None, 422
    try:
        reply = calculate(address, envelope)
    except (OSError, ValueError):
        return "unavailable", None, 503
    if "error" in reply:
        error = reply["error"]
        if error not in {"step_limit", "output_limit", "result_object_required"}:
            error = "rejected"
        return error, None, 422
    return None, reply["result"], 200
