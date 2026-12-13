"""OAuth for the direct Sellrum MCP, using the existing cabinet session."""

from datetime import timedelta
from hashlib import sha256
import json
import re
from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import redirect
from django.urls import path
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST
from oauth2_provider.models import get_application_model, get_grant_model, get_refresh_token_model
from oauthlib.oauth2 import InvalidGrantError
from oauth2_provider.oauth2_validators import OAuth2Validator
from oauth2_provider.views import (
    AuthorizationView,
    DynamicClientRegistrationManagementView,
    DynamicClientRegistrationView,
    OAuthProtectedResourceMetadataView,
    OAuthServerMetadataView,
    RevokeTokenView,
    TokenView,
)

from . import permissions
from .accounts import consume_request_budget, language_for
from .models import (
    CustomerAccount, DirectAccessOverlap, DirectMCPReceipt, DirectOAuthSelection, StageIdentity, StoreKey,
)
from .store_scope import store_scope_choices


CALLBACK = "https://chatgpt.com/connector_platform_oauth_redirect"
SCOPE = "sellrum"
OFFLINE_SCOPE = "offline_access"
REVOCATION_NOTICE = "sellrum_chatgpt_access_revoked"
APPROVAL_SALT = "seller_plugin.direct_oauth.approval"
APPROVAL_MAX_AGE = 300
PARALLEL_ACCESS_SECONDS = 8
APPROVAL_FIELDS = (
    "client_id", "redirect_uri", "response_type", "scope", "state",
    "code_challenge", "code_challenge_method", "resource", "nonce", "claims",
)
WORDS = {
    "ru": {
        "title": "Разрешить подключение ChatGPT",
        "scope": "Подключить к ChatGPT файлы, правила, песочницу, скрипты и расписания Sellrum. Уведомления доступны после привязки Telegram. Режим ключа общий для чата и всех скриптов. На этом стенде вызовы площадок ограничены чтением.",
        "offline_access": "ChatGPT сможет обновлять подключение после завершения сеанса Sellrum.",
        "stores": "Магазины",
        "readonly": "Только чтение", "edit": "Чтение и редактирование",
        "unverified": "Права ключа на изменение данных не подтверждены.",
        "no_stores": "В ЛК пока нет подключённых магазинов.",
        "approve": "Разрешить", "cancel": "Отклонить",
        "invalid": "Запрос подтверждения истёк. Начните подключение заново из ChatGPT.",
    },
    "kk": {
        "title": "ChatGPT қосылымына рұқсат беру",
        "scope": "ChatGPT-ге Sellrum файлдарын, ережелерін, оқшауланған ортасын, скрипттері мен кестелерін қосыңыз. Хабарландырулар Telegram байланыстырылған соң қолжетімді. Кілт режимі чатқа және барлық скрипттерге ортақ. Сынақ ортасында дүкен деректерін тек оқуға болады.",
        "offline_access": "Sellrum сеансы аяқталғаннан кейін ChatGPT қосылымды жаңарта алады.",
        "stores": "Дүкендер",
        "readonly": "Тек оқу", "edit": "Оқу және өңдеу",
        "unverified": "Кілттің деректерді өзгерту құқығы расталмаған.",
        "no_stores": "Жеке кабинетте қосылған дүкендер әзірге жоқ.",
        "approve": "Рұқсат беру", "cancel": "Бас тарту",
        "invalid": "Растау мерзімі өтті. Қосуды ChatGPT ішінен қайта бастаңыз.",
    },
}


def _error(error, status=400):
    return JsonResponse({"error": error}, status=status)


def _verified_user(user):
    return bool(user and user.is_active and CustomerAccount.objects.filter(owner_id=user.pk).exists())


class SellrumOAuthValidator(OAuth2Validator):
    def validate_code(self, client_id, code, client, request, *args, **kwargs):
        return (super().validate_code(client_id, code, client, request, *args, **kwargs)
                and _verified_user(request.user))

    def validate_refresh_token(self, refresh_token, client, request, *args, **kwargs):
        return (super().validate_refresh_token(refresh_token, client, request, *args, **kwargs)
                and _verified_user(request.user))


    @transaction.atomic
    def revoke_token(self, token, token_type_hint, request, *args, **kwargs):
        # Explicit revocation of any still usable bearer ends its grant immediately.
        if getattr(request.client, "pk", None) and token:
            row = DirectAccessOverlap.objects.select_related("identity").filter(
                checksum=sha256(token.encode()).hexdigest(), expires_at__gt=timezone.now(),
                identity__channel=StageIdentity.Channel.DIRECT, identity__issuer=settings.PUBLIC_ORIGIN,
            ).first()
            if row:
                grant = _active_grants(row.identity.owner_id).select_for_update().filter(
                    token_family=row.identity.subject, application_id=request.client.pk,
                ).first()
                if grant:
                    get_refresh_token_model().revoke_family(grant.token_family)
                    DirectAccessOverlap.objects.filter(identity_id=row.identity_id).delete()
        return super().revoke_token(token, token_type_hint, request, *args, **kwargs)

    @transaction.atomic
    def save_bearer_token(self, token, request, *args, **kwargs):
        if request.grant_type == "refresh_token":
            # Lock and revalidate the parent. Never retry or accept a spent refresh token.
            parent = getattr(request, "refresh_token_instance", None)
            if not parent:
                raise InvalidGrantError(request=request)
            grant = _active_grants(request.user.pk).select_for_update().filter(
                pk=parent.pk, application=request.client,
            ).first()
            if not grant:
                raise InvalidGrantError(request=request)
            old = grant.access_token
            now = timezone.now()
            DirectAccessOverlap.objects.filter(expires_at__lte=now).delete()
            identity = StageIdentity.objects.filter(
                owner=request.user, issuer=settings.PUBLIC_ORIGIN, subject=str(grant.token_family),
                channel=StageIdentity.Channel.DIRECT,
            ).first()
            if not identity:
                raise InvalidGrantError(request=request)
            result = super().save_bearer_token(token, request, *args, **kwargs)
            if set(old.scope.split()) != set(token.get("scope", "").split()):
                DirectAccessOverlap.objects.filter(identity=identity).delete()
            elif (
                old.application_id == request.client.pk and old.user_id == request.user.pk
                and old.resource == [settings.CHATGPT_MCP_URL] and old.is_valid([SCOPE])
            ):
                DirectAccessOverlap.objects.create(
                    checksum=old.token_checksum, identity=identity,
                    expires_at=min(old.expires, now + timedelta(seconds=PARALLEL_ACCESS_SECONDS)),
                )
            return result
        if request.grant_type != "authorization_code":
            return super().save_bearer_token(token, request, *args, **kwargs)
        selection = DirectOAuthSelection.objects.select_for_update().filter(
            code_digest=sha256(request.code.encode()).hexdigest(), owner_id=request.user.pk,
            client_id=request.client.client_id, resource=settings.CHATGPT_MCP_URL, expires_at__gt=timezone.now(),
        ).first()
        if selection is None:
            raise InvalidGrantError(request=request)

        super().save_bearer_token(token, request, *args, **kwargs)
        refresh = get_refresh_token_model().objects.get(
            token_checksum=sha256(token["refresh_token"].encode()).hexdigest(), user=request.user,
            application=request.client, revoked__isnull=True,
        )
        identity = StageIdentity.objects.create(
            owner=request.user, issuer=settings.PUBLIC_ORIGIN, subject=str(refresh.token_family),
            channel=StageIdentity.Channel.DIRECT, workspace_enabled=selection.workspace_enabled,
        )
        try:
            permissions.set_stage_store_scope(request.user.pk, identity.pk, 0, selection.stores)
        except permissions.AccessDenied:
            raise InvalidGrantError(request=request) from None
        selection.delete()


def exact_resource(request_uri, audiences):
    return request_uri == settings.CHATGPT_MCP_URL and audiences == [settings.CHATGPT_MCP_URL]


def _active_grants(owner_id):
    return get_refresh_token_model().objects.filter(
        user_id=owner_id, user__is_active=True, user__customer_account__isnull=False,
        resource=[settings.CHATGPT_MCP_URL], application__registration_source=get_application_model().RegistrationSource.DCR,
        revoked__isnull=True, token_family__isnull=False, access_token__isnull=False,
    )


def cabinet_connection_status(owner_id):
    families = _active_grants(owner_id).values("token_family")
    if DirectMCPReceipt.objects.filter(
        owner_id=owner_id, resource=settings.CHATGPT_MCP_URL, token_family__in=families,
    ).exists():
        return "linked"
    return "pending" if families.exists() else "unlinked"


def cabinet_connections(owner_id):
    active = _active_grants(owner_id).order_by("application__name", "created", "id")
    names = dict(active.values_list("token_family", "application__name"))
    receipts = {
        receipt.token_family: receipt
        for receipt in DirectMCPReceipt.objects.filter(
            owner_id=owner_id, resource=settings.CHATGPT_MCP_URL, token_family__in=names,
        )
    }
    identities = dict(StageIdentity.objects.filter(
        owner_id=owner_id, issuer=settings.PUBLIC_ORIGIN, channel=StageIdentity.Channel.DIRECT,
        subject__in=[str(family) for family in names],
    ).values_list("subject", "pk"))
    connections = []
    for family, name in names.items():
        identity_id = identities.get(str(family))
        stores = permissions.list_stage_permissions(owner_id, identity_id) if identity_id else []
        connections.append({
            "name": name or "Sellrum", "family": family, "receipt": receipts.get(family), "stores": stores,
        })
    return connections


@login_required
@never_cache
@require_POST
def revoke_cabinet_connection(request, family):
    with transaction.atomic():
        active = _active_grants(request.user.pk).select_for_update()
        if not active.filter(token_family=family).exists():
            raise Http404
        get_refresh_token_model().revoke_family(family)
        identity = StageIdentity.objects.filter(
            owner_id=request.user.pk, issuer=settings.PUBLIC_ORIGIN, subject=str(family),
            channel=StageIdentity.Channel.DIRECT,
        ).first()
        if identity:
            permissions.revoke_stage_connection(request.user.pk, identity.pk)
    request.session[REVOCATION_NOTICE] = True
    return redirect("chatgpt_connection")


@method_decorator(never_cache, name="dispatch")
class RegisterClient(DynamicClientRegistrationView):
    def post(self, request, *args, **kwargs):
        if request.user.is_authenticated or request.content_type != "application/json":
            return _error("invalid_client_metadata")
        if not consume_request_budget("oauth.dcr", request.META.get("REMOTE_ADDR", ""), 60, 60):
            response = _error("temporarily_unavailable", 429)
            response["Retry-After"] = "60"
            return response
        try:
            if len(request.body) > 8192:
                return _error("invalid_client_metadata")
            data = json.loads(request.body)
        except (ValueError, RecursionError):
            return _error("invalid_client_metadata")
        if not isinstance(data, dict):
            return _error("invalid_client_metadata")
        if data.get("redirect_uris") != [CALLBACK]:
            return _error("invalid_redirect_uri")
        grant_types = data.get("grant_types", ["authorization_code"])
        if (data.get("token_endpoint_auth_method") != "none"
                or data.get("response_types", ["code"]) != ["code"]
                or grant_types not in (["authorization_code"], ["authorization_code", "refresh_token"],
                                       ["refresh_token", "authorization_code"])):
            return _error("invalid_client_metadata")
        return super().post(request, *args, **kwargs)


class ReadClientRegistration(DynamicClientRegistrationManagementView):
    http_method_names = ["get", "options"]


@method_decorator(never_cache, name="dispatch")
class CabinetAuthorization(AuthorizationView):
    template_name = "seller_plugin/oauth_direct.html"

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not _verified_user(request.user):
            return _error("access_denied", 403)
        response = super().dispatch(request, *args, **kwargs)
        consent_page = request.method == "GET" and response.status_code == 200
        # Keep the origin on the browser's same-origin form submission.
        response["Referrer-Policy"] = "same-origin" if consent_page else "no-referrer"
        return response

    def get(self, request, *args, **kwargs):
        params = request.GET
        if params.getlist("resource") != [settings.CHATGPT_MCP_URL]:
            return _error("invalid_target")
        if (params.getlist("redirect_uri") != [CALLBACK] or params.getlist("response_type") != ["code"]
                or params.getlist("code_challenge_method") != ["S256"]
                or not re.fullmatch(r"[A-Za-z0-9_-]{43}", params.get("code_challenge", ""))
                or not 1 <= len(params.get("state", "")) <= 512
                or params.get("approval_prompt", "force") != "force"
                or params.get("prompt", "consent") != "consent"
                or any(len(params.getlist(field)) > 1 for field in APPROVAL_FIELDS)):
            return _error("invalid_request")
        requested_scopes = params.get("scope", "").split()
        if requested_scopes and SCOPE not in requested_scopes:
            return _error("invalid_scope")
        application = get_application_model()
        if not application.objects.filter(
            client_id=params.get("client_id", ""), registration_source=application.RegistrationSource.DCR,
            skip_authorization=False,
        ).exists():
            return _error("invalid_client")
        return super().get(request, *args, **kwargs)

    def _approval_data(self, values):
        return {
            "owner": self.request.user.pk,
            "session": self.request.session.session_key,
            "workspace_version": 1,
            "fields": {field: values.get(field) or "" for field in APPROVAL_FIELDS},
        }

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        language = language_for(self.request)
        words = WORDS[language]
        context.update(lang=language, title=words["title"], t=words)
        if self.request.method == "GET" and self.oauth2_data:
            initial = context["form"].initial
            context["approval"] = signing.dumps(self._approval_data(initial), salt=APPROVAL_SALT)
            context["offline_access"] = OFFLINE_SCOPE in initial["scope"].split()
            context["stores"] = StoreKey.objects.filter(owner_id=self.request.user.pk).defer("sealed").order_by(
                "provider", "label", "pk",
            )
        return context

    @transaction.atomic
    def form_valid(self, form):
        try:
            approval = signing.loads(self.request.POST.get("approval", ""), salt=APPROVAL_SALT,
                                     max_age=APPROVAL_MAX_AGE)
        except signing.BadSignature:
            approval = None
        if approval != self._approval_data(form.cleaned_data):
            return _error("invalid_request")
        if not form.cleaned_data["allow"]:
            return super().form_valid(form)
        if self.request.POST.getlist("edit_store"):
            return _error("invalid_scope")
        try:
            choices = store_scope_choices(self.request.POST)
        except permissions.AccessDenied:
            return _error("invalid_scope")
        keys = {
            str(key.pk): key for key in StoreKey.objects.select_for_update().filter(
                owner_id=self.request.user.pk, pk__in=choices,
            ).only("revision", "capabilities")
        }
        for key_id, choice in choices.items():
            modes = self.request.POST.getlist("mode_" + key_id) or ["read"]
            key = keys.get(key_id)
            if not key or key.revision != choice["revision"] or modes not in (["read"], ["edit"]):
                return _error("invalid_scope")
            choice["write"] = modes == ["edit"]
            if choice["write"] and not key.capabilities.get("writes"):
                return _error("invalid_scope")

        response = super().form_valid(form)
        if response.status_code == 302:
            code = parse_qs(urlsplit(response["Location"]).query).get("code")
            if code:
                grant = get_grant_model().objects.get(
                    code=code[0], user_id=self.request.user.pk, application__client_id=form.cleaned_data["client_id"],
                )
                DirectOAuthSelection.objects.filter(expires_at__lte=timezone.now()).delete()
                DirectOAuthSelection.objects.create(
                    code_digest=sha256(code[0].encode()).hexdigest(),
                    owner_id=self.request.user.pk, client_id=form.cleaned_data["client_id"],
                    resource=settings.CHATGPT_MCP_URL, expires_at=grant.expires, stores=choices, workspace_enabled=True,
                )
        return response

    def form_invalid(self, form):
        return _error("invalid_request")


class ResourceToken(TokenView):
    def post(self, request, *args, **kwargs):
        if request.content_type != "application/x-www-form-urlencoded":
            return _error("invalid_request")
        if request.POST.getlist("resource") != [settings.CHATGPT_MCP_URL]:
            return _error("invalid_target")
        if request.POST.get("grant_type") not in {"authorization_code", "refresh_token"}:
            return _error("unsupported_grant_type")
        return super().post(request, *args, **kwargs)


metadata_routes = [
    path(".well-known/oauth-authorization-server", OAuthServerMetadataView.as_view(), name="oauth-server-metadata"),
    path(".well-known/oauth-protected-resource", OAuthProtectedResourceMetadataView.as_view()),
]
resource_path = urlsplit(settings.CHATGPT_MCP_URL).path.strip("/")
if resource_path:
    metadata_routes.append(path(
        ".well-known/oauth-protected-resource/" + resource_path, OAuthProtectedResourceMetadataView.as_view(),
    ))

oauth_routes = [
    path("register/", RegisterClient.as_view(), name="dcr-register"),
    path("register/<str:client_id>/", ReadClientRegistration.as_view(), name="dcr-register-management"),
    path("authorize/", CabinetAuthorization.as_view(), name="authorize"),
    path("token/", ResourceToken.as_view(), name="token"),
    path("revoke_token/", RevokeTokenView.as_view(), name="revoke-token"),
]
