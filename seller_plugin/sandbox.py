"""Run a calculation through the local socket without passing account data."""

import json
import socket

from django import forms
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.utils import translation
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .accounts import consume_request_budget, language_for


WORDS = {
    "ru": {
        "title": "Песочница", "back": "Личный кабинет", "source": "Код Starlark", "data": "Данные JSON",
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
    source = forms.CharField(max_length=MAX_SOURCE_BYTES, strip=False, widget=forms.Textarea(attrs={"rows": 9}))
    data = forms.CharField(max_length=MAX_REQUEST_BYTES, widget=forms.Textarea(attrs={"rows": 5}))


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
            initial={"source": 'result = {"total": data["a"] + data["b"]}', "data": '{"a": 8, "b": 5}'},
        )
        for field in form.fields:
            form.fields[field].label = words[field]
        if request.method == "POST":
            with translation.override(lang):
                if form.is_valid():
                    problem, result, status = _submit(request, address, form.cleaned_data)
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


def _submit(request, address, values):
    if not consume_request_budget("sandbox", request.user.pk, 30, 60):
        return "limit", None, 429
    try:
        data = json.loads(values["data"])
        if not isinstance(data, dict):
            return "bad_input", None, 422
        source = values["source"]
        envelope = json.dumps({"source": source, "input": data}, ensure_ascii=False, allow_nan=False).encode()
    except (ValueError, RecursionError):
        return "bad_input", None, 422
    if len(source.encode()) > MAX_SOURCE_BYTES or len(envelope) > MAX_REQUEST_BYTES:
        return "too_large", None, 422
    try:
        reply = calculate(address, envelope)
    except (OSError, ValueError):
        return "unavailable", None, 503
    if "error" in reply:
        error = reply["error"]
        if error not in {"step_limit", "output_limit", "result_object_required"}:
            error = "rejected"
        return error, None, 422
    return None, json.dumps(reply["result"], ensure_ascii=False, indent=2), 200
