"""Self-service OpenID Connect linking on the closed Stage cabinet."""

from hmac import compare_digest
import logging
import secrets
import time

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

from .accounts import language_for
from .models import CustomerAccount, StageIdentity


LOG = logging.getLogger(__name__)
PENDING = "stage_oidc_link"
LINK_AGE = 300
WORDS = {
    "ru": {
        "title": "Подключение ChatGPT", "back": "Личный кабинет",
        "linked": "ChatGPT подключён. Расчёты доступны в MCP Hub Stage.",
        "unlinked": "Подтвердите свою учётную запись MCP Hub Stage, чтобы запускать расчёты из ChatGPT.",
        "connect": "Подключить ChatGPT", "revoke": "Отозвать подключение",
        "verify_email": "Для подключения подтвердите почту в Plugin.",
        "invalid": "Срок подтверждения истёк или запрос недействителен. Начните подключение заново.",
        "conflict": "Эта учётная запись MCP Hub Stage уже связана с другим кабинетом.",
        "unavailable": "Не удалось подтвердить вход в MCP Hub Stage. Повторите попытку.",
    },
    "kk": {
        "title": "ChatGPT қосылымы", "back": "Жеке кабинет",
        "linked": "ChatGPT қосылды. Есептеулер MCP Hub Stage ішінде қолжетімді.",
        "unlinked": "ChatGPT ішінен есептеу үшін MCP Hub Stage аккаунтыңызды растаңыз.",
        "connect": "ChatGPT қосу", "revoke": "Қосылымды қайтарып алу",
        "verify_email": "Қосу үшін Plugin поштасын растаңыз.",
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
    return render(request, "seller_plugin/stage_connection.html", {
        "lang": lang, "title": t["title"], "t": t, "error": t.get(error),
        "linked": StageIdentity.objects.filter(owner_id=request.user.pk, issuer=settings.STAGE_OIDC_ISSUER).exists(),
    }, status=status)


def _verified_cabinet(request):
    return CustomerAccount.objects.filter(owner_id=request.user.pk).exists()


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def connection(request):
    if request.method == "GET":
        return _page(request)
    if not _verified_cabinet(request):
        return _page(request, "verify_email", 403)
    action = request.POST.get("action")
    if action == "revoke":
        request.session.pop(PENDING, None)
        StageIdentity.objects.filter(owner_id=request.user.pk).delete()
        return redirect("stage_connection")
    if action != "connect":
        return _page(request, "invalid", 400)
    if StageIdentity.objects.filter(owner_id=request.user.pk).exists():
        return redirect("stage_connection")
    state = secrets.token_urlsafe(32)
    request.session[PENDING] = {"owner": request.user.pk, "state": state, "at": time.time()}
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
            current, _ = StageIdentity.objects.get_or_create(
                owner_id=request.user.pk, defaults={"issuer": settings.STAGE_OIDC_ISSUER, "subject": subject},
            )
            if current.issuer != settings.STAGE_OIDC_ISSUER or current.subject != subject:
                return _reply(request, "conflict", 409)
    except IntegrityError:
        return _reply(request, "conflict", 409)
    return _reply(request)


def _reply(request, error=None, status=200):
    response = _page(request, error, status) if error else redirect("stage_connection")
    response["Referrer-Policy"] = "no-referrer"
    return response
