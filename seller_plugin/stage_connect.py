"""Self-service OpenID Connect linking on the closed Stage cabinet."""

from hmac import compare_digest
import logging
import secrets
import time
from uuid import UUID

from authlib.common.errors import AuthlibBaseError
from authlib.integrations.django_client import OAuth
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods
from joserfc.errors import JoseError
from requests.exceptions import RequestException

from . import permissions
from .accounts import language_for
from .market_access import name_for
from .models import CustomerAccount, StageIdentity, StoreKey


LOG = logging.getLogger(__name__)
PENDING = "stage_oidc_link"
LINK_AGE = 300
WORDS = {
    "ru": {
        "title": "Подключение ChatGPT", "back": "Личный кабинет",
        "linked": "Подключение проверено успешным вызовом MCP.",
        "pending": "Аккаунт привязан. Ожидается первый успешный вызов MCP.",
        "unlinked": "Подтвердите учётную запись MCP Hub Stage.",
        "last_success": "Последний успешный вызов",
        "mcp_address": "Адрес MCP-сервера", "copy": "Скопировать", "copied": "Адрес скопирован",
        "copy_hint": "Адрес выделен. Скопируйте его через меню браузера.",
        "open_plugins": "Открыть плагины ChatGPT",
        "setup": "Добавьте пользовательский MCP-сервер с именем MCP Hub Stage, укажите этот адрес и выберите OAuth.",
        "check_hint": "В чате с MCP Hub Stage попросите показать список ваших скриптов. Затем обновите эту страницу.",
        "connect": "Подключить ChatGPT", "revoke": "Отозвать подключение",
        "verify_email": "Для подключения подтвердите почту в Plugin.",
        "stores": "Магазины и права",
        "choose_stores": "Выберите подключения, которые будут доступны ChatGPT. Без магазинов доступны файлы и расчёты.",
        "allow_read": "Разрешить чтение",
        "allow_write": "Разрешить редактирование через этот ключ скриптами ChatGPT",
        "no_stores": "В кабинете пока нет подключённых магазинов.",
        "save_scope": "Сохранить доступ к магазинам",
        "invalid_stage_scope": "Проверьте выбранные магазины и отметки прав.",
        "changed_stage_scope": "Область доступа изменилась. Обновите страницу и повторите выбор.",
        "changed_key": "Ключ или его права изменились. Повторите выбор для новой версии ключа.",
        "key_not_found": "Одно из выбранных подключений недоступно.",
        "unverified_write": "Для этого ключа право редактирования не подтверждено.",
        "stage_link_required": "Подтвердите подключение ChatGPT заново.",
        "invalid": "Срок подтверждения истёк или запрос недействителен. Начните подключение заново.",
        "conflict": "Эта учётная запись MCP Hub Stage уже связана с другим кабинетом.",
        "unavailable": "Не удалось подтвердить вход в MCP Hub Stage. Повторите попытку.",
    },
    "kk": {
        "title": "ChatGPT қосылымы", "back": "Жеке кабинет",
        "linked": "Қосылым сәтті MCP сұрауымен тексерілді.",
        "pending": "Аккаунт байланыстырылды. Алғашқы сәтті MCP сұрауы күтілуде.",
        "unlinked": "MCP Hub Stage аккаунтыңызды растаңыз.",
        "last_success": "Соңғы сәтті сұрау",
        "mcp_address": "MCP серверінің мекенжайы", "copy": "Көшіру", "copied": "Мекенжай көшірілді",
        "copy_hint": "Мекенжай белгіленді. Оны браузер мәзірінен көшіріңіз.",
        "open_plugins": "ChatGPT плагиндерін ашу",
        "setup": "MCP Hub Stage атты MCP серверін қосыңыз, осы мекенжайды енгізіп, OAuth таңдаңыз.",
        "check_hint": "MCP Hub Stage қосылған чатта скрипттеріңіздің тізімін сұраңыз. Содан кейін осы бетті жаңартыңыз.",
        "connect": "ChatGPT қосу", "revoke": "Қосылымды қайтарып алу",
        "verify_email": "Қосу үшін Plugin поштасын растаңыз.",
        "stores": "Дүкендер және рұқсаттар",
        "choose_stores": "ChatGPT қол жеткізе алатын қосылымдарды таңдаңыз. Дүкенсіз де файлдар мен есептер қолжетімді.",
        "allow_read": "Оқуға рұқсат беру",
        "allow_write": "ChatGPT скрипттеріне осы кілт арқылы өңдеуге рұқсат беру",
        "no_stores": "Жеке кабинетте қосылған дүкендер әзірге жоқ.",
        "save_scope": "Дүкендерге берілген рұқсаттарды сақтау",
        "invalid_stage_scope": "Таңдалған дүкендер мен рұқсаттарды тексеріңіз.",
        "changed_stage_scope": "Қолжетімділік өзгерді. Бетті жаңартып, қайта таңдаңыз.",
        "changed_key": "Кілт немесе оның рұқсаттары өзгерді. Кілттің жаңа нұсқасы үшін қайта таңдаңыз.",
        "key_not_found": "Таңдалған қосылымдардың бірі қолжетімсіз.",
        "unverified_write": "Бұл кілттің өңдеу рұқсаты расталмаған.",
        "stage_link_required": "ChatGPT қосылымын қайта растаңыз.",
        "invalid": "Растау мерзімі өтті немесе сұрау жарамсыз. Қосуды қайта бастаңыз.",
        "conflict": "Бұл MCP Hub Stage аккаунты басқа кабинетке байланыстырылған.",
        "unavailable": "MCP Hub Stage жүйесіне кіруді растау мүмкін болмады. Қайта көріңіз.",
    },
}

oauth = OAuth()
stage = oauth.register(
    name="plugin_stage",
    client_id=settings.STAGE_OIDC_CLIENT_ID,
    server_metadata_url=settings.STAGE_OIDC_ISSUER + "/.well-known/openid-configuration",
    client_kwargs={
        "scope": "openid",
        "token_endpoint_auth_method": "none",
        "code_challenge_method": "S256",
        "default_timeout": 7,
    },
)


def _page(request, error=None, status=200):
    lang = language_for(request)
    t = WORDS[lang]
    identity = StageIdentity.objects.filter(
        owner_id=request.user.pk, issuer=settings.STAGE_OIDC_ISSUER,
    ).only("last_mcp_call_at", "scope_revision").first()
    state = "unlinked"
    if identity is not None:
        state = "linked" if identity.last_mcp_call_at else "pending"
    selected = {grant.key_id: grant for grant in identity.store_grants.all()} if identity else {}
    stores = []
    for key in StoreKey.objects.filter(owner_id=request.user.pk).defer("sealed").order_by("provider", "label", "pk"):
        grant = selected.get(key.pk)
        writes = key.capabilities.get("writes", [])
        stores.append({
            "key": key, "selected": grant is not None,
            "editable": bool(grant and grant.key_revision == key.revision and
                             any(operation in grant.actions for operation in writes)),
            "writes": [name_for(action, lang) for action in writes],
        })
    return render(request, "seller_plugin/stage_connection.html", {
        "lang": lang, "title": t["title"], "t": t, "error": t.get(error),
        "identity": identity, "connection_state": state, "connection_status": t[state],
        "mcp_url": settings.STAGE_MCP_URL, "stores": stores,
    }, status=status)


def _verified_cabinet(request):
    return CustomerAccount.objects.filter(owner_id=request.user.pk).exists()


def _number(form, field, minimum):
    value = form.get(field, "")
    if not value.isascii() or not value.isdecimal() or len(value) > 10:
        raise permissions.AccessDenied("invalid_stage_scope", 422)
    number = int(value)
    if not minimum <= number <= 2147483647:
        raise permissions.AccessDenied("invalid_stage_scope", 422)
    return number


def _scope_choices(form):
    selected, editing = form.getlist("store"), form.getlist("edit_store")
    if len(selected) > 50 or len(editing) > 50:
        raise permissions.AccessDenied("invalid_stage_scope", 422)
    if len(set(selected)) != len(selected) or not set(editing).issubset(selected):
        raise permissions.AccessDenied("invalid_stage_scope", 422)
    for key_id in selected:
        try:
            if str(UUID(key_id)) != key_id:
                raise ValueError
        except ValueError:
            raise permissions.AccessDenied("invalid_stage_scope", 422) from None
    return {
        key_id: {"revision": _number(form, "key_revision_" + key_id, 1), "write": key_id in editing}
        for key_id in selected
    }


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def connection(request):
    if request.method == "GET":
        return _page(request)
    if not _verified_cabinet(request):
        return _page(request, "verify_email", 403)
    action = request.POST.get("action")
    owner_id = request.user.pk
    identity = StageIdentity.objects.filter(owner_id=owner_id, issuer=settings.STAGE_OIDC_ISSUER).first()
    try:
        if action == "revoke":
            request.session.pop(PENDING, None)
            if identity:
                permissions.revoke_stage_connection(owner_id, identity.pk)
            return redirect("stage_connection")
        if action == "scope" and identity:
            permissions.set_stage_store_scope(owner_id, identity.pk, _number(request.POST, "scope_revision", 0),
                                              _scope_choices(request.POST))
            return redirect("stage_connection")
        if action != "connect":
            return _page(request, "invalid", 400)
        if identity:
            return redirect("stage_connection")
        choices = _scope_choices(request.POST)
    except permissions.AccessDenied as error:
        return _page(request, error.code, error.http_status)

    state = secrets.token_urlsafe(32)
    request.session[PENDING] = {"owner": owner_id, "state": state, "at": time.time(), "stores": choices}
    try:
        redirect_uri = settings.PUBLIC_ORIGIN + reverse("stage_connect_return")
        return stage.authorize_redirect(request, redirect_uri, state=state, prompt="login")
    except (AuthlibBaseError, RequestException, ValueError):
        request.session.pop(PENDING, None)
        LOG.warning("Stage OIDC authorize request unavailable")
        return _page(request, "unavailable", 503)


@login_required
@never_cache
@require_GET
def oauth_return(request):
    pending = request.session.get(PENDING)
    state = request.GET.get("state", "")
    if (not pending or pending["owner"] != request.user.pk or not state.isascii()
            or not compare_digest(state, pending["state"])):
        return _reply(request, "invalid", 400)
    request.session.pop(PENDING, None)
    if (time.time() - pending["at"] > LINK_AGE or not _verified_cabinet(request)
            or request.GET.get("iss") != settings.STAGE_OIDC_ISSUER):
        return _reply(request, "invalid", 400)
    try:
        token = stage.authorize_access_token(request)
        claims = token.get("userinfo") or {}
        subject = claims.get("sub")
        if (claims.get("iss") != settings.STAGE_OIDC_ISSUER or not isinstance(subject, str)
                or not 1 <= len(subject) <= 255 or not subject.isascii() or not subject.isprintable()):
            return _reply(request, "invalid", 400)
    except (AuthlibBaseError, JoseError, RequestException, ValueError):
        LOG.warning("Stage OIDC callback rejected")
        return _reply(request, "unavailable", 400)
    try:
        with transaction.atomic():
            current, created = StageIdentity.objects.get_or_create(
                owner_id=request.user.pk, defaults={"issuer": settings.STAGE_OIDC_ISSUER, "subject": subject},
            )
            if current.issuer != settings.STAGE_OIDC_ISSUER or current.subject != subject:
                return _reply(request, "conflict", 409)
            if created:
                permissions.set_stage_store_scope(request.user.pk, current.pk, 0, pending.get("stores", {}))
    except permissions.AccessDenied as error:
        return _reply(request, error.code, error.http_status)
    except IntegrityError:
        return _reply(request, "conflict", 409)
    return _reply(request)


def _reply(request, error=None, status=200):
    response = _page(request, error, status) if error else redirect("stage_connection")
    response["Referrer-Policy"] = "no-referrer"
    return response
