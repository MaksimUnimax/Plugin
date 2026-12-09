"""Same-origin manager and owner-only administration. No generic execution API."""
import json
import re
from decimal import Decimal, InvalidOperation
from uuid import UUID

from asgiref.sync import async_to_sync
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import render, redirect
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST
from django.views.decorators.debug import sensitive_variables, sensitive_post_parameters

from . import manager_engine as engine, manager_sources as sources, manager_reporting, workspace
from .accounts import language_for
from .models import (ManagerConfig, ManagerConversation, ManagerAttempt, ManagerSourceCredential,
                     ManagerAdminAudit, ManagerSupportTicket, ManagerEvent, WorkspaceQuota)


def available():
    if not settings.MANAGER_ENABLED:raise Http404


def admin_only(request):
    available()
    if not request.user.is_authenticated or not request.user.is_active or not request.user.is_superuser:
        raise Http404


def reply(data, status=200):
    response=JsonResponse(data,status=status,json_dumps_params={"ensure_ascii":False})
    response["X-Robots-Tag"]="noindex, nofollow"
    response["Cache-Control"]="no-store, private"
    return response


def problem(exc):
    return reply({"error":exc.code},exc.status)


def payload(request, allowed, required=None):
    if request.content_type!="application/json" or len(request.body)>24000:
        raise engine.ManagerProblem("invalid_request",400)
    try:v=json.loads(request.body)
    except (ValueError,UnicodeError):raise engine.ManagerProblem("invalid_request") from None
    if not isinstance(v,dict) or set(v)-set(allowed) or not set(required if required is not None else allowed)<=set(v):
        raise engine.ManagerProblem("invalid_request")
    return v


@never_cache
@ensure_csrf_cookie
@require_GET
def state(request):
    available()
    if not settings.MANAGER_DATA_ALLOWED:return reply({"available":False,"dataAllowed":False,"history":[]})
    a=engine.actor(request)
    c=engine.conversation(a)
    cfg=engine.config()
    adoptable=bool(request.user.is_authenticated and request.session.get(engine.GUEST_TOKEN) and not c and
        ManagerConversation.objects.filter(owner_id=None,guest_digest=engine.digest("guest",request.session[engine.GUEST_TOKEN])).exists())
    rows=[] if c is None else list(c.turns.order_by("-created_at","-id")[:50])
    return reply({"available":engine.configured(cfg),"dataAllowed":True,"mode":"member" if request.user.is_authenticated else "guest",
                  "history":[engine.turn_result(x) for x in reversed(rows)],"adoptable":adoptable})


@never_cache
@require_POST
@sensitive_variables("v")
def send(request):
    available()
    try:
        v=payload(request,("requestId","text","consent"))
        if v["consent"] is not True:raise engine.ManagerProblem("consent_required",403)
        return reply(engine.complete(request,v["requestId"],v["text"]))
    except engine.ManagerProblem as exc:return problem(exc)


@never_cache
@require_POST
def adopt(request):
    available()
    try:
        v=payload(request,("confirmed",))
        if v["confirmed"] is not True:raise engine.ManagerProblem("confirmation_required",403)
        c=engine.adopt(request)
        return reply({"conversationId":str(c.id)})
    except engine.ManagerProblem as exc:return problem(exc)


@never_cache
@require_GET
def own_state(request):
    available()
    if not settings.MANAGER_DATA_ALLOWED:return reply({"error":"manager_data_not_authorized"},503)
    if not request.user.is_authenticated:return reply({"error":"login_required"},403)
    return reply(engine.member_context(engine.actor(request)))


SUPPORT_WORDS = {
    "ru": {
        "title": "Поддержка", "heading": "Поддержка Sellrum", "about": "О сервисе", "ticket": "Обращение",
        "notice": "Обращение сохраняется во внутренней системе поддержки Sellrum. Не вводите ключи, пароли и личные данные.",
        "text": "Текст обращения", "confirm": "Подтверждаю текст и отправку в поддержку Sellrum.",
        "send": "Создать обращение", "unavailable": "Приём обращений в этом окружении пока не разрешён.",
        "mine": "Мои обращения", "empty": "Пока нет обращений.",
        "statuses": {"open": "Открыто", "in_progress": "В работе", "resolved": "Решено"},
    },
    "kk": {
        "title": "Қолдау", "heading": "Sellrum қолдау қызметі", "about": "Қызмет туралы", "ticket": "Өтініш",
        "notice": "Өтініш Sellrum қолдау жүйесінде сақталады. Кілттерді, құпиясөздерді және жеке деректерді енгізбеңіз.",
        "text": "Өтініш мәтіні", "confirm": "Өтініш мәтінін және оны Sellrum қолдау қызметіне жіберуді растаймын.",
        "send": "Өтініш жіберу", "unavailable": "Бұл ортада өтініш қабылдауға әзірге рұқсат берілмеген.",
        "mine": "Менің өтініштерім", "empty": "Әзірге өтініш жоқ.",
        "statuses": {"open": "Ашық", "in_progress": "Қаралуда", "resolved": "Шешілді"},
    },
}


@never_cache
@require_GET
def support_page(request):
    available()
    lang = language_for(request)
    words = SUPPORT_WORDS[lang]
    tickets = []
    if request.user.is_authenticated and settings.MANAGER_DATA_ALLOWED:
        conversation = engine.conversation(engine.actor(request))
        if conversation:
            tickets = [
                (ticket.id, words["statuses"].get(ticket.status, ticket.status), ticket.created_at)
                for ticket in ManagerSupportTicket.objects.filter(conversation=conversation).order_by("-created_at")[:50]
            ]
    return render(request, "seller_plugin/manager_support.html", {
        "lang": lang, "words": words, "tickets": tickets, "data_allowed": settings.MANAGER_DATA_ALLOWED,
    })


@never_cache
@require_POST
def support_send(request):
    available()
    try:
        v=payload(request,("requestId","text","confirmed"))
        t=engine.support(request,v["requestId"],v["text"],v["confirmed"])
        return reply({"id":str(t.id),"status":t.status,"delivery":"stored_in_sellrum_support"})
    except engine.ManagerProblem as exc:return problem(exc)


@never_cache
@require_GET
def support_status(request, ticket_id):
    available()
    if not settings.MANAGER_DATA_ALLOWED:return reply({"error":"manager_data_not_authorized"},503)
    if not request.user.is_authenticated:return reply({"error":"login_required"},403)
    t=ManagerSupportTicket.objects.filter(pk=ticket_id,conversation__owner_id=request.user.pk).first()
    if not t:return reply({"error":"not_found"},404)
    return reply({"id":str(t.id),"status":t.status})


def audit(request, action, details=None):
    ManagerAdminAudit.objects.create(actor=request.user,action=action,details=details or {})


def config_json(c):
    values={k:getattr(c,k) for k in ("enabled","source","model","effort","daily_limit","actor_daily_limit",
              "parallel_limit","max_provider_percent","api_budget_usd","api_attempt_reserve_usd","max_output_tokens","revision")}
    for k in ("api_budget_usd","api_attempt_reserve_usd"):
        values[k]=format(values[k],"f")
    return values


@never_cache
@ensure_csrf_cookie
@require_GET
def admin_page(request):
    admin_only(request)
    c=engine.config()
    audit(request,"admin_open")
    return render(request,"seller_plugin/manager_admin.html",{"config":c,"config_data":config_json(c),"sources":sources.registered(),
        "data_allowed":settings.MANAGER_DATA_ALLOWED,"cli_allowed":settings.MANAGER_CLI_ALLOWED,"api_allowed":settings.MANAGER_API_ALLOWED,
        "credential_sources":list(ManagerSourceCredential.objects.values_list("source",flat=True)),
        "tickets":ManagerSupportTicket.objects.order_by("-created_at")[:50],
        "customers":customer_rows()})


@never_cache
@require_POST
def admin_overview(request):
    admin_only(request)
    try:
        v=payload(request,("source",));s=sources.source_for(v["source"])
        value=async_to_sync(s.overview)()
        audit(request,"source_overview",{"source":s.info.id})
        # Device codes and source catalog are intentionally admin-only.
        return reply(value)
    except (ValueError,KeyError,TypeError):return reply({"error":"source_unavailable"},503)
    except engine.ManagerProblem as exc:return problem(exc)


@never_cache
@require_POST
def admin_authorize(request):
    admin_only(request)
    try:
        v=payload(request,("action",))
        if v["action"] not in ("start","cancel","logout"):raise engine.ManagerProblem("invalid_action")
        # Disable generation before a sign-out; do not revoke an in-flight attempt.
        with transaction.atomic():
            c=engine.config(lock=True)
            if ManagerAttempt.objects.filter(status="pending",source="codex-subscription").exists():
                raise engine.ManagerProblem("source_busy",409)
            if c.source=="codex-subscription":c.enabled=False
            c.revision+=1;c.save()
        value=async_to_sync(sources.CodexSource().authorize)(v["action"])
        audit(request,"cli_"+v["action"])
        return reply(value)
    except engine.ManagerProblem as exc:return problem(exc)


@never_cache
@require_POST
@sensitive_variables("v")
@sensitive_post_parameters()
def admin_credential(request):
    admin_only(request)
    try:
        v=payload(request,("source","key","remove"))
        if v["source"] not in sources.API_ENDPOINTS or type(v["remove"]) is not bool:
            raise engine.ManagerProblem("invalid_source")
        with transaction.atomic():
            c=engine.config(lock=True)
            if ManagerAttempt.objects.filter(status="pending",source=v["source"]).exists():raise engine.ManagerProblem("source_busy",409)
            if v["remove"]:
                if v["key"]:raise engine.ManagerProblem("invalid_request")
                ManagerSourceCredential.objects.filter(source=v["source"]).delete()
            else:sources.save_credential(v["source"],v["key"])
            if c.source==v["source"]:c.enabled=False
            c.revision+=1;c.save()
            audit(request,"credential_removed" if v["remove"] else "credential_saved",{"source":v["source"]})
        return reply({"saved":not v["remove"],"source":v["source"]})
    except engine.ManagerProblem as exc:return problem(exc)
    except (ValueError,KeyError,TypeError):return reply({"error":"credential_store_unavailable_or_invalid"},400)


def int_field(v,k,low,high):
    n=v.get(k)
    if type(n) is not int or not low<=n<=high:raise engine.ManagerProblem("invalid_"+k)
    return n


def decimal_field(v,k):
    n=v.get(k)
    if not isinstance(n,str) or not re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]{1,8})?",n):
        raise engine.ManagerProblem("invalid_"+k)
    return Decimal(n)


@never_cache
@require_POST
def admin_config(request):
    admin_only(request)
    try:
        fields=tuple(config_json(engine.config()))
        v=payload(request,fields)
        if type(v["enabled"]) is not bool or not isinstance(v["source"],str) or v["source"] not in {x["id"] for x in sources.registered()}:
            raise engine.ManagerProblem("invalid_source")
        if not isinstance(v["model"],str) or (v["model"] and not sources.MODEL_RE.fullmatch(v["model"])) or not isinstance(v["effort"],str) or not re.fullmatch(r"[A-Za-z0-9_-]{0,32}",v["effort"]):
            raise engine.ManagerProblem("invalid_model")
        values={"enabled":v["enabled"],"source":v["source"],"model":v["model"],"effort":v["effort"],
          "daily_limit":int_field(v,"daily_limit",0,100000),"actor_daily_limit":int_field(v,"actor_daily_limit",0,10000),
          "parallel_limit":int_field(v,"parallel_limit",1,8),"max_provider_percent":int_field(v,"max_provider_percent",1,100),
          "api_budget_usd":decimal_field(v,"api_budget_usd"),"api_attempt_reserve_usd":decimal_field(v,"api_attempt_reserve_usd"),
          "max_output_tokens":int_field(v,"max_output_tokens",1,8192)}
        rev=int_field(v,"revision",1,2147483647)
        candidate=ManagerConfig(**values)
        if candidate.enabled:
            if not engine.configured(candidate) or (candidate.source!="codex-subscription" and candidate.api_attempt_reserve_usd>candidate.api_budget_usd):
                raise engine.ManagerProblem("generation_not_authorized",403)
            meta=async_to_sync(sources.source_for(candidate.source).overview)()
            if not sources.model_allowed(meta,candidate):raise engine.ManagerProblem("source_or_model_unavailable",409)
        with transaction.atomic():
            c=engine.config(lock=True)
            if c.revision!=rev:raise engine.ManagerProblem("revision_conflict",409)
            for k,value in values.items():setattr(c,k,value)
            c.revision+=1;c.save()
            audit(request,"config_saved",{"source":c.source,"enabled":c.enabled,"revision":c.revision})
        return reply({"config":config_json(c)})
    except engine.ManagerProblem as exc:return problem(exc)
    except (ValueError,KeyError,TypeError,InvalidOperation):return reply({"error":"invalid_config"},400)


@never_cache
@require_GET
def admin_report(request):
    admin_only(request)
    try:
        source = request.GET.get("source", "")
        if source and source not in {adapter["id"] for adapter in sources.registered()}:
            raise ValueError("invalid_source")
        download = request.GET.get("download")
        if download not in (None, "aggregate"):
            raise ValueError("invalid_download")
        report = manager_reporting.filtered_report(
            request.GET.get("period", "today"), request.GET.get("mode", ""),
            request.GET.get("origin", ""), source, include_history=download is None,
        )
    except ValueError:
        return reply({"error": "invalid_report_or_window"}, 400)
    response = reply(report)
    if download == "aggregate":
        audit(request, "report_export", {key: report[key] for key in ("period", "mode", "origin", "source")})
        response["Content-Disposition"] = 'attachment; filename="sellrum-manager-summary.json"'
    else:
        audit(request, "report_read")
    return response


@never_cache
@require_POST
def admin_ticket(request,ticket_id):
    admin_only(request)
    try:
        v=payload(request,("status",))
        if v["status"] not in ("open","in_progress","resolved"):raise engine.ManagerProblem("invalid_status")
        with transaction.atomic():
            t=ManagerSupportTicket.objects.filter(pk=ticket_id).first()
            if not t:raise Http404
            t.status=v["status"];t.save(update_fields=["status"])
            audit(request,"support_status",{"id":str(t.id),"status":t.status})
        return reply({"id":str(t.id),"status":t.status})
    except engine.ManagerProblem as exc:return problem(exc)


@never_cache
@require_POST
def confirm_action(request, action_id):
    available()
    try:
        v=payload(request,("confirmed",))
        from .manager_actions import confirm
        return reply(confirm(request,action_id,v["confirmed"]))
    except engine.ManagerProblem as exc:return problem(exc)


def customer_rows():
    # No merchant secrets, account credential hashes or files in this view.
    return [{"id":u.pk,"email":u.email,"active":u.is_active,
             "quota":workspace.quota(u.pk)}
            for u in get_user_model().objects.filter(is_superuser=False).order_by("pk").only("pk","email","is_active")[:50]]


@never_cache
@require_GET
def admin_customers(request):
    admin_only(request)
    audit(request,"customer_list_read")
    return reply({"customers":customer_rows(),"limit":50})


@never_cache
@require_POST
def admin_customer_quota(request,owner_id):
    admin_only(request)
    try:
        v=payload(request,("expected","limit_bytes","confirmed"))
        if v["confirmed"] is not True:raise engine.ManagerProblem("confirmation_required",403)
        previous=int_field(v,"expected",0,2**53-1)
        desired=int_field(v,"limit_bytes",0,2**53-1)
        with transaction.atomic():
            user=get_user_model().objects.select_for_update().filter(pk=owner_id,is_superuser=False).first()
            if not user:raise Http404
            workspace.lock_owner(user.pk)
            current=workspace.quota(user.pk)
            if current["limit_bytes"]!=previous:raise engine.ManagerProblem("revision_conflict",409)
            if desired<current["used_bytes"]:raise engine.ManagerProblem("quota_below_usage",409)
            WorkspaceQuota.objects.update_or_create(owner_id=user.pk,defaults={"limit_bytes":desired})
            after=workspace.quota(user.pk)
            audit(request,"customer_quota_saved",{"owner_id":user.pk,"previous":previous,"limit_bytes":desired})
        return reply({"ownerId":user.pk,"quota":after})
    except engine.ManagerProblem as exc:return problem(exc)
