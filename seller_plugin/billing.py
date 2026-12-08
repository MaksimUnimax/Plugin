"""Plans, current subscriptions and checkout in the isolated payment test environment."""

from datetime import timedelta
import secrets

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST, require_http_methods

from . import epay_stage
from .accounts import consume_request_budget, language_for
from .models import Checkout, Plan, Subscription


WORDS = {
    "ru": {
        "title": "Подписка и тарифы", "back": "Личный кабинет", "current": "Действующая подписка",
        "access_title": "Доступ к Plugin", "free_access": "Первый выпуск бесплатный для всех пользователей.",
        "until": "Действует до", "none": "Действующей подписки нет.",
        "plans": "Тарифы", "no_plans": "Тарифы пока не опубликованы.",
        "per_period": "дней",
        "checkout": "Тестовая оплата", "open": "Открыть форму Halyk ePay TEST",
        "check": "Проверить оплату", "paid": "Тестовый платёж подтверждён.",
        "waiting": "Подтверждение платежа пока не получено.",
        "declined": "Тестовый платёж отклонён.",
        "failed": "Провайдер временно недоступен или не подтвердил данные счёта.",
        "limited": "Слишком много запросов. Повторите через минуту.",
        "all_plans": "Вернуться к тарифам",
    },
    "kk": {
        "title": "Жазылым және тарифтер", "back": "Жеке кабинет", "current": "Белсенді жазылым",
        "access_title": "Plugin қызметіне қолжетімділік", "free_access": "Алғашқы нұсқа барлық пайдаланушыға тегін.",
        "until": "Жарамдылық мерзімі", "none": "Белсенді жазылым жоқ.",
        "plans": "Тарифтер", "no_plans": "Тарифтер әлі жарияланған жоқ.",
        "per_period": "күн",
        "checkout": "Сынақ төлемі", "open": "Halyk ePay TEST нысанын ашу",
        "check": "Төлемді тексеру", "paid": "Сынақ төлемі расталды.",
        "waiting": "Төлем растауы әлі алынған жоқ.",
        "declined": "Сынақ төлемі қабылданбады.",
        "failed": "Провайдер уақытша қолжетімсіз немесе шот деректерін растаған жоқ.",
        "limited": "Сұраулар тым көп. Бір минуттан кейін қайталаңыз.",
        "all_plans": "Тарифтерге оралу",
    },
}


def active_subscription_for(owner_id, now=None):
    now = timezone.now() if now is None else now
    return Subscription.objects.select_related("plan").filter(
        owner_id=owner_id, starts_at__lte=now, ends_at__gt=now, revoked_at__isnull=True,
    ).first()


@login_required
@never_cache
@require_GET
def billing(request):
    lang = language_for(request)
    words = WORDS[lang]
    context = {"lang": lang, "title": words["access_title"], "t": words}
    if settings.EPAY_STAGE_ENABLED:
        context.update(
            title=words["title"],
            subscription=active_subscription_for(request.user.pk),
            plans=Plan.objects.filter(listed=True).order_by("price_kzt", "code"),
            test_plan=settings.EPAY_STAGE_PLAN,
        )
    return render(request, "seller_plugin/billing.html", context)


@transaction.atomic
def _reserve_checkout(owner_id, plan):
    get_user_model().objects.select_for_update().get(pk=owner_id)
    existing = Checkout.objects.filter(
        owner_id=owner_id, plan=plan, paid_at__isnull=True, declined_at__isnull=True,
        created_at__gt=timezone.now() - timedelta(days=1, minutes=1),
    ).order_by("-created_at").first()
    if existing:
        return existing, False
    for _ in range(5):
        try:
            with transaction.atomic():
                return Checkout.objects.create(
                    owner_id=owner_id, plan=plan, amount_kzt=plan.price_kzt,
                    period_days=plan.period_days, invoice_number=str(100000 + secrets.randbelow(900000)),
                ), True
        except IntegrityError:
            continue
    raise epay_stage.EpayUnavailable


@login_required
@never_cache
@require_POST
def begin_checkout(request):
    if not settings.EPAY_STAGE_ENABLED:
        raise Http404
    plan = get_object_or_404(Plan, code=settings.EPAY_STAGE_PLAN, listed=True, price_kzt__gt=0)
    if not consume_request_budget("billing.begin", request.user.pk, 4, 60):
        return _checkout(request, None, "limited", 429)
    try:
        checkout, created = _reserve_checkout(request.user.pk, plan)
    except epay_stage.EpayUnavailable:
        return _checkout(request, None, "failed", 503)
    if created:
        try:
            checkout.checkout_url = epay_stage.open_form(checkout, language_for(request))
        except epay_stage.EpayUnavailable:
            return _checkout(request, checkout, "failed", 503)
        checkout.save(update_fields=["checkout_url"])
    return redirect("checkout", checkout_id=checkout.pk)


@transaction.atomic
def _confirm_payment(checkout_id, operation):
    checkout = Checkout.objects.select_for_update().get(pk=checkout_id)
    if checkout.paid_at:
        return checkout
    get_user_model().objects.select_for_update().get(pk=checkout.owner_id)
    now = timezone.now()
    current = active_subscription_for(checkout.owner_id, now)
    if current and current.plan_id != checkout.plan_id:
        raise epay_stage.EpayUnavailable
    start = current.starts_at if current else now
    end = (current.ends_at if current else now) + timedelta(days=checkout.period_days)
    Subscription.objects.update_or_create(owner_id=checkout.owner_id, defaults={
        "plan_id": checkout.plan_id, "starts_at": start, "ends_at": end, "revoked_at": None,
    })
    checkout.paid_at = now
    checkout.transaction_id = operation
    checkout.save(update_fields=["paid_at", "transaction_id"])
    return checkout


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def checkout_page(request, checkout_id):
    if not settings.EPAY_STAGE_ENABLED:
        raise Http404
    checkout = get_object_or_404(Checkout, pk=checkout_id, owner_id=request.user.pk)
    if checkout.paid_at or checkout.declined_at or request.method == "GET":
        state = "paid" if checkout.paid_at else "declined" if checkout.declined_at else None
        return _checkout(request, checkout, state)
    if not consume_request_budget("billing.check", request.user.pk, 10, 60):
        return _checkout(request, checkout, "limited", 429)
    try:
        operation = epay_stage.check_payment(checkout)
        if operation:
            checkout = _confirm_payment(checkout.pk, operation)
    except epay_stage.PaymentDeclined:
        Checkout.objects.filter(pk=checkout.pk, paid_at__isnull=True).update(declined_at=timezone.now())
        checkout.refresh_from_db()
        return _checkout(request, checkout, "paid" if checkout.paid_at else "declined")
    except (epay_stage.EpayUnavailable, IntegrityError):
        return _checkout(request, checkout, "failed", 503)
    return _checkout(request, checkout, "paid" if checkout.paid_at else "waiting")


def _checkout(request, checkout, message, status=200):
    lang = language_for(request)
    words = WORDS[lang]
    return render(request, "seller_plugin/checkout.html", {
        "lang": lang, "title": words["checkout"], "t": words, "checkout": checkout,
        "message": words.get(message),
    }, status=status)
