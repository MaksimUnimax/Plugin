"""OAuth for the direct Sellrum MCP, using the existing cabinet session."""

import json
import re
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import redirect
from django.urls import path
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST
from oauth2_provider.models import get_application_model, get_refresh_token_model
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

from .accounts import consume_request_budget, language_for
from .models import CustomerAccount, DirectMCPReceipt


CALLBACK = "https://chatgpt.com/connector_platform_oauth_redirect"
SCOPE = "sellrum"
APPROVAL_SALT = "seller_plugin.direct_oauth.approval"
APPROVAL_MAX_AGE = 300
APPROVAL_FIELDS = (
    "client_id", "redirect_uri", "response_type", "scope", "state",
    "code_challenge", "code_challenge_method", "resource", "nonce", "claims",
)
WORDS = {
    "ru": {
        "title": "Разрешить подключение ChatGPT",
        "scope": "Разрешить ChatGPT проверить подключение к вашему аккаунту Sellrum.",
        "approve": "Разрешить", "cancel": "Отклонить",
        "invalid": "Запрос подтверждения истёк. Начните подключение заново из ChatGPT.",
    },
    "kk": {
        "title": "ChatGPT қосылымына рұқсат беру",
        "scope": "ChatGPT-ге Sellrum аккаунтыңыздың қосылымын тексеруге рұқсат беріңіз.",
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


def exact_resource(request_uri, audiences):
    return request_uri == settings.CHATGPT_MCP_URL and audiences == [settings.CHATGPT_MCP_URL]


def _active_grants(owner_id):
    return get_refresh_token_model().objects.filter(
        user_id=owner_id, user__is_active=True, user__customer_account__isnull=False,
        resource=[settings.CHATGPT_MCP_URL], application__registration_source=get_application_model().RegistrationSource.DCR,
        revoked__isnull=True, token_family__isnull=False, access_token__isnull=False,
    )


def cabinet_connections(owner_id):
    active = _active_grants(owner_id).order_by("application__name", "created", "id")
    names = dict(active.values_list("token_family", "application__name"))
    receipts = {
        receipt.token_family: receipt
        for receipt in DirectMCPReceipt.objects.filter(
            owner_id=owner_id, resource=settings.CHATGPT_MCP_URL, token_family__in=names,
        )
    }
    return [
        {"name": name or "Sellrum", "family": family, "receipt": receipts.get(family)}
        for family, name in names.items()
    ]


@login_required
@never_cache
@require_POST
def revoke_cabinet_connection(request, family):
    with transaction.atomic():
        active = _active_grants(request.user.pk).select_for_update()
        if not active.filter(token_family=family).exists():
            raise Http404
        get_refresh_token_model().revoke_family(family)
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
        response["Referrer-Policy"] = "no-referrer"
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
            "fields": {field: values.get(field) or "" for field in APPROVAL_FIELDS},
        }

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        language = language_for(self.request)
        words = WORDS[language]
        context.update(lang=language, title=words["title"], t=words)
        if self.request.method == "GET" and self.oauth2_data:
            context["approval"] = signing.dumps(self._approval_data(context["form"].initial), salt=APPROVAL_SALT)
        return context

    def form_valid(self, form):
        try:
            approval = signing.loads(self.request.POST.get("approval", ""), salt=APPROVAL_SALT,
                                     max_age=APPROVAL_MAX_AGE)
        except signing.BadSignature:
            approval = None
        if approval != self._approval_data(form.cleaned_data):
            return _error("invalid_request")
        return super().form_valid(form)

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
