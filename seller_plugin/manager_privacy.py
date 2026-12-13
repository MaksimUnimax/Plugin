"""Owner-only export and deletion of Sellrum Manager chat history."""

from uuid import uuid4

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.http import HttpResponseRedirect, StreamingHttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from . import manager_engine as engine
from .accounts import language_for
from .manager_views import available, problem
from .models import ManagerTurn


WORDS = {
    "ru": {
        "heading": "История Менеджера Sellrum",
        "export": "Скачать историю чата",
        "delete": "Удалить историю чата",
        "confirm": "Подтверждаю удаление моих сообщений и ответов Менеджера.",
        "removed": "История чата удалена.",
        "busy": "Дождитесь ответа Менеджера и повторите удаление.",
        "about": "Вернуться к Sellrum",
        "details": "Обращения в поддержку и учёт запросов хранятся отдельно.",
        "disabled": "История чата недоступна в этом окружении.",
    },
    "kk": {
        "heading": "Sellrum менеджерімен чат тарихы",
        "export": "Чат тарихын жүктеп алу",
        "delete": "Чат тарихын жою",
        "confirm": "Өз хабарламаларымды және менеджердің жауаптарын жоюды растаймын.",
        "removed": "Чат тарихы жойылды.",
        "busy": "Менеджердің жауабын күтіп, жоюды қайталаңыз.",
        "about": "Sellrum қызметіне оралу",
        "details": "Қолдау өтініштері мен сұраулар есебі бөлек сақталады.",
        "disabled": "Бұл ортада чат тарихы қолжетімсіз.",
    },
}


def private(response):
    response["X-Robots-Tag"] = "noindex, nofollow"
    response["Cache-Control"] = "no-store, private"
    return response


def page(request, *, result=None, status=200):
    lang = language_for(request)
    return private(render(request, "seller_plugin/manager_history.html", {
        "lang": lang,
        "words": WORDS[lang],
        "result": WORDS[lang][result] if result else None,
        "data_allowed": settings.MANAGER_DATA_ALLOWED,
    }, status=status))


@never_cache
@require_GET
def history_page(request):
    available()
    result = "removed" if request.session.pop("manager_history_deleted", False) else None
    return page(request, result=result)


def owned_turns(actor):
    if actor is None:
        return ManagerTurn.objects.none()
    return ManagerTurn.objects.filter(
        conversation__owner_id=actor["owner_id"],
        conversation__guest_digest=actor["guest_digest"],
    )


def stream_history(turns):
    fields = ("id", "question", "answer", "status", "created_at", "finished_at")
    encoder = DjangoJSONEncoder(ensure_ascii=False)
    yield '{"version":1,"messages":['
    separator = ""
    for turn in turns.order_by("created_at", "id").values(*fields).iterator(chunk_size=200):
        yield separator + encoder.encode(turn)
        separator = ","
    yield "]}\n"


@never_cache
@require_GET
def export_history(request):
    available()
    try:
        engine.data_allowed()
    except engine.ManagerProblem as exc:
        return problem(exc)
    response = StreamingHttpResponse(
        stream_history(owned_turns(engine.actor(request))),
        content_type="application/json; charset=utf-8",
    )
    response["Content-Disposition"] = 'attachment; filename="sellrum-manager-history.json"'
    return private(response)


@never_cache
@require_POST
def delete_history(request):
    available()
    try:
        engine.data_allowed()
    except engine.ManagerProblem as exc:
        return problem(exc)
    if request.POST.getlist("confirmed") != ["1"]:
        return problem(engine.ManagerProblem("confirmation_required", 403))

    actor = engine.actor(request)
    if actor is not None:
        with transaction.atomic():
            engine.config(lock=True)
            turns = owned_turns(actor)
            if turns.filter(status="pending").exists():
                return page(request, result="busy", status=409)
            deleted, _ = turns.delete()
            if deleted:
                engine.event("delete-history:" + uuid4().hex, "chat_history_deleted", actor,
                             details={"scope": "chat"})
    request.session["manager_history_deleted"] = True
    destination = reverse("manager_history") + "?lang=" + language_for(request)
    return private(HttpResponseRedirect(destination))
