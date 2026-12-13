"""Email registration, localized recovery and request throttles."""

import logging
from smtplib import SMTPException
from datetime import timedelta
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from django import forms
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import AuthenticationForm, PasswordResetForm, SetPasswordForm
from django.contrib.auth.views import (
    PasswordResetCompleteView, PasswordResetConfirmView, PasswordResetDoneView, PasswordResetView,
)
from django.core import signing
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone, translation
from django.utils.crypto import salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from .manager_funnel import record_registration_click
from .models import AccountRequestLimit, CustomerAccount


logger = logging.getLogger(__name__)
ACTIVATION_SALT = "seller_plugin.activate_email"
ACTIVATION_AGE = 60 * 60
ACCOUNT_WORDS = {
    "ru": {
        "email": "Электронная почта", "identifier": "Электронная почта или имя пользователя",
        "login": "Войти", "register": "Создать аккаунт", "reset": "Восстановить пароль",
        "continue": "Продолжить", "activate": "Подтвердить почту и создать аккаунт",
        "reset_confirm": "Установить новый пароль", "password": "Новый пароль",
        "repeat": "Повторите пароль", "check_mail": "Проверьте почту",
        "notice": "Если адрес подходит для этой операции, на него придёт письмо со ссылкой.",
        "reset_complete": "Пароль обновлён", "invalid_link": "Ссылка недействительна или уже использована.",
        "rate_limited": "Слишком много попыток. Повторите позже.",
        "mail_failed": "Отправка письма временно недоступна. Повторите позже.",
        "activation_mail": "Подтвердите почту в Plugin",
        "activation_body": "Откройте ссылку и установите пароль. Ссылка действует один час.",
        "recovery_mail": "Восстановление пароля Plugin",
        "recovery_body": "Откройте ссылку, чтобы установить новый пароль. Ссылка действует один час.",
    },
    "kk": {
        "email": "Электрондық пошта", "identifier": "Электрондық пошта немесе пайдаланушы аты",
        "login": "Кіру", "register": "Аккаунт ашу", "reset": "Құпиясөзді қалпына келтіру",
        "continue": "Жалғастыру", "activate": "Поштаны растау және аккаунт ашу",
        "reset_confirm": "Жаңа құпиясөз орнату", "password": "Жаңа құпиясөз",
        "repeat": "Құпиясөзді қайталаңыз", "check_mail": "Поштаңызды тексеріңіз",
        "notice": "Мекенжай осы әрекетке жараса, поштаңызға сілтемесі бар хат келеді.",
        "reset_complete": "Құпиясөз жаңартылды", "invalid_link": "Сілтеме жарамсыз немесе пайдаланылған.",
        "rate_limited": "Әрекет тым көп орындалды. Кейін қайталап көріңіз.",
        "mail_failed": "Хат жіберу уақытша қолжетімсіз. Кейін қайталап көріңіз.",
        "activation_mail": "Plugin аккаунтының поштасын растаңыз",
        "activation_body": "Сілтемені ашып, құпиясөз орнатыңыз. Сілтеме бір сағат жарамды.",
        "recovery_mail": "Plugin құпиясөзін қалпына келтіру",
        "recovery_body": "Жаңа құпиясөз орнату үшін сілтемені ашыңыз. Сілтеме бір сағат жарамды.",
    },
}


def language_revision(session):
    return session.get("lang_revision", "")


def set_language(request, selected):
    if selected not in ACCOUNT_WORDS:
        raise ValueError("invalid_language")
    if selected != request.session.get("lang", "ru"):
        request.session["lang_revision"] = uuid4().hex
        request.session["lang"] = selected
    return selected


def language_for(request):
    selected = request.GET.get("lang")
    if selected in ACCOUNT_WORDS:
        set_language(request, selected)
    return request.session.get("lang", "ru")


def _context(request, title):
    lang = language_for(request)
    return {"lang": lang, "t": ACCOUNT_WORDS[lang], "page": title,
            "title": ACCOUNT_WORDS[lang][title], "signup_enabled": settings.CUSTOMER_SIGNUP_ENABLED}


def _request_bucket(operation, identity):
    return salted_hmac("seller_plugin.account_requests", f"{operation}:{identity}", algorithm="sha256").hexdigest()


def request_usage(operation, identity, maximum):
    now = timezone.now()
    bucket = _request_bucket(operation, identity)
    limit = AccountRequestLimit.objects.filter(bucket=bucket, expires_at__gt=now).first()
    used = limit.count if limit else 0
    return dict(limit=maximum, used=used, remaining=max(0, maximum-used),
                resets_at=limit.expires_at.isoformat() if limit else None)


def consume_request_budget(operation, identity, maximum, seconds=600):
    bucket = _request_bucket(operation, identity)
    now = timezone.now()
    with transaction.atomic():
        limit, created = AccountRequestLimit.objects.select_for_update().get_or_create(
            bucket=bucket, defaults={"expires_at": now + timedelta(seconds=seconds)},
        )
        if created:
            return True
        if limit.expires_at <= now:
            limit.count = 1
            limit.expires_at = now + timedelta(seconds=seconds)
            limit.save(update_fields=["count", "expires_at"])
            return True
        if limit.count >= maximum:
            return False
        limit.count += 1
        limit.save(update_fields=["count"])
        return True


def allow_login(request):
    address = request.META.get("REMOTE_ADDR", "")
    identity = request.POST.get("username", "")[:150].lower()
    return consume_request_budget("login.ip", address, 60) and consume_request_budget("login.account", f"{address}:{identity}", 10)


def _allow_email(request, operation, email):
    address = request.META.get("REMOTE_ADDR", "")
    return consume_request_budget(f"{operation}.ip", address, 25) and consume_request_budget(f"{operation}.email", email, 5, 3600)


class CabinetAuthenticationForm(AuthenticationForm):
    def clean_username(self):
        username = self.cleaned_data["username"]
        if "@" in username and CustomerAccount.objects.filter(email=username.lower(), owner__isnull=False).exists():
            return username.lower()
        return username


class EmailForm(forms.Form):
    email = forms.EmailField(max_length=150)


def _page(request, title, status=200, **context):
    return render(request, "seller_plugin/account.html", {**_context(request, title), **context}, status=status)


def _send_activation(account, lang):
    token = signing.dumps(str(account.pk), salt=ACTIVATION_SALT)
    path = reverse("activation_link", kwargs={"token": token})
    url = f"{settings.PUBLIC_ORIGIN}{path}?lang={lang}"
    words = ACCOUNT_WORDS[lang]
    return send_mail(words["activation_mail"], f'{words["activation_body"]}\n\n{url}\n',
                     None, [account.email]) == 1


@never_cache
@require_http_methods(["GET", "POST"])
def register(request):
    if not settings.CUSTOMER_SIGNUP_ENABLED:
        raise Http404
    if request.user.is_authenticated:
        return redirect("cabinet")
    lang = language_for(request)
    with translation.override(lang):
        form = EmailForm(request.POST if request.method == "POST" else None)
        form.fields["email"].label = ACCOUNT_WORDS[lang]["email"]
        if form.is_valid():
            email = form.cleaned_data["email"].lower()
            if not _allow_email(request, "register", email):
                return _page(request, "register", 429, form=form, problem="rate_limited")
            if not get_user_model().objects.filter(username__iexact=email).exists():
                account, _ = CustomerAccount.objects.get_or_create(email=email)
                if account.owner_id is None:
                    try:
                        if not _send_activation(account, lang):
                            return _page(request, "register", 503, form=form, problem="mail_failed")
                    except (SMTPException, OSError):
                        logger.warning("Account activation mail delivery unavailable")
                        return _page(request, "register", 503, form=form, problem="mail_failed")
            return redirect("register_done")
        response = _page(request, "register", form=form)
    record_registration_click(request)
    return response


@never_cache
@require_http_methods(["GET"])
def register_done(request):
    if not settings.CUSTOMER_SIGNUP_ENABLED:
        raise Http404
    return _page(request, "check_mail", notice=True)


def _pending_account(token):
    if not token:
        return None
    try:
        account_id = UUID(signing.loads(token, salt=ACTIVATION_SALT, max_age=ACTIVATION_AGE))
    except (signing.BadSignature, ValueError, TypeError, AttributeError):
        return None
    return CustomerAccount.objects.filter(pk=account_id, owner__isnull=True).first()


@never_cache
@require_http_methods(["GET"])
def activation_link(request, token):
    if not settings.CUSTOMER_SIGNUP_ENABLED:
        raise Http404
    request.session["plugin_activation"] = token
    language_for(request)
    response = redirect("activate")
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@never_cache
@sensitive_post_parameters("new_password1", "new_password2")
@require_http_methods(["GET", "POST"])
def activate(request):
    if not settings.CUSTOMER_SIGNUP_ENABLED:
        raise Http404
    lang = language_for(request)
    if request.user.is_authenticated:
        return redirect("cabinet")
    token = request.session.get("plugin_activation")
    account = _pending_account(token)
    if account is None:
        return _page(request, "activate", 400, problem="invalid_link")
    user = get_user_model()(username=account.email, email=account.email)
    with translation.override(lang):
        form = SetPasswordForm(user, request.POST if request.method == "POST" else None)
        form.fields["new_password1"].label = ACCOUNT_WORDS[lang]["password"]
        form.fields["new_password2"].label = ACCOUNT_WORDS[lang]["repeat"]
        if form.is_valid():
            try:
                with transaction.atomic():
                    current = CustomerAccount.objects.select_for_update().get(pk=account.pk)
                    if current.owner_id is not None:
                        return _page(request, "activate", 400, problem="invalid_link")
                    form.save()
                    current.owner = user
                    current.save(update_fields=["owner"])
            except IntegrityError:
                if get_user_model().objects.filter(username__iexact=account.email).exists():
                    return _page(request, "activate", 400, problem="invalid_link")
                raise
            request.session.pop("plugin_activation", None)
            if settings.MANAGER_DATA_ALLOWED:
                try:
                    from .manager_engine import registration_event
                    registration_event(request, account.pk)
                except Exception:
                    # Telemetry must never turn an already activated account into an error.
                    logger.warning("Manager registration event unavailable")
            return redirect("login")
        return _page(request, "activate", form=form)


class CustomerPasswordResetForm(PasswordResetForm):
    def get_users(self, email):
        account = CustomerAccount.objects.select_related("owner").filter(email=email.lower()).first()
        if account and account.owner and account.owner.is_active and account.owner.has_usable_password():
            yield account.owner


class AccountPage:
    template_name = "seller_plugin/account.html"

    def dispatch(self, request, *args, **kwargs):
        if not settings.CUSTOMER_SIGNUP_ENABLED:
            raise Http404
        with translation.override(language_for(request)):
            return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(_context(self.request, self.page_title))
        form = context.get("form")
        if form:
            for field, label in self.labels.items():
                form.fields[field].label = context["t"][label]
        return context

    labels = {}


class RequestPasswordReset(AccountPage, PasswordResetView):
    page_title = "reset"
    labels = {"email": "email"}
    form_class = CustomerPasswordResetForm
    success_url = reverse_lazy("password_reset_done")
    email_template_name = "seller_plugin/password_reset_email.txt"
    subject_template_name = "seller_plugin/password_reset_subject.txt"

    def form_valid(self, form):
        if not _allow_email(self.request, "reset", form.cleaned_data["email"].lower()):
            return _page(self.request, "reset", 429, form=form, problem="rate_limited")
        origin = urlsplit(settings.PUBLIC_ORIGIN)
        context = _context(self.request, self.page_title)
        self.extra_email_context = {
            "protocol": origin.scheme, "domain": origin.netloc, "lang": context["lang"],
            "body_text": context["t"]["recovery_body"], "subject_text": context["t"]["recovery_mail"],
        }
        return super().form_valid(form)


class PasswordResetSent(AccountPage, PasswordResetDoneView):
    page_title = "check_mail"
    extra_context = {"notice": True}


class ConfirmPasswordReset(AccountPage, PasswordResetConfirmView):
    page_title = "reset_confirm"
    labels = {"new_password1": "password", "new_password2": "repeat"}
    success_url = reverse_lazy("password_reset_complete")

    def dispatch(self, request, *args, **kwargs):
        response = super().dispatch(request, *args, **kwargs)
        if kwargs.get("token") != self.reset_url_token:
            response.headers["Referrer-Policy"] = "no-referrer"
        return response


class PasswordChanged(AccountPage, PasswordResetCompleteView):
    page_title = "reset_complete"
