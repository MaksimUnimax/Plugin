"""Manage one customer's disk allocation without disclosing file contents."""

import logging
from uuid import uuid4

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import workspace
from .accounts import language_for
from .models import CustomerAccount, WorkspaceQuota

LOG = logging.getLogger(__name__)
WORDS = {
    "ru": {
        "title": "Диск аккаунта", "back": "Личный кабинет", "all": "Все аккаунты",
        "find": "Найти по почте", "search": "Найти", "missing": "Аккаунт не найден.",
        "default": "По умолчанию", "custom": "Индивидуальный лимит",
        "used": "Занято", "free": "Свободно", "limit": "Лимит", "unit": "байт",
        "save": "Сохранить лимит", "reset": "Вернуть общий лимит", "saved": "Лимит сохранён.",
        "help": "1 МБ = 1 000 000 байт. Уменьшение лимита сохраняет файлы. Если занято больше лимита, увеличить расход можно будет после освобождения места или повышения лимита.",
        "invalid_limit": "Введите целое число байт от 0 до 9 223 372 036 854 775 807.",
        "changed_limit": "Лимит уже изменён. Проверьте новое значение перед сохранением.",
        "next": "Далее", "prev": "Назад",
    },
    "kk": {
        "title": "Аккаунт дискісі", "back": "Жеке кабинет", "all": "Барлық аккаунттар",
        "find": "Пошта арқылы іздеу", "search": "Іздеу", "missing": "Аккаунт табылмады.",
        "default": "Әдепкі шек", "custom": "Жеке шек",
        "used": "Қолданылған орын", "free": "Бос орын", "limit": "Шек", "unit": "байт",
        "save": "Шекті сақтау", "reset": "Әдепкі шекті қайтару", "saved": "Шек сақталды.",
        "help": "1 МБ = 1 000 000 байт. Шек азайса да файлдар сақталады. Қолданылған орын шектен асса, жаңа дерек қосу үшін орын босатыңыз немесе шекті арттырыңыз.",
        "invalid_limit": "0 мен 9 223 372 036 854 775 807 аралығындағы бүтін санды енгізіңіз.",
        "changed_limit": "Шек өзгерді. Сақтау алдында жаңа мәнді тексеріңіз.",
        "next": "Келесі", "prev": "Артқа",
    },
}


def _bytes(value):
    if not value.isascii() or not value.isdecimal() or len(value) > 19 or int(value) >= 2**63:
        raise workspace.WorkspaceProblem("invalid_limit", 422)
    return int(value)


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def manage(request, account_id=None):
    if not workspace.can_manage_quota(request.user):
        raise PermissionDenied
    lang = language_for(request)
    labels = WORDS[lang]
    context = dict(lang=lang, title=labels["title"], t=labels, default=settings.WORKSPACE_DEFAULT_BYTES)
    accounts = CustomerAccount.objects.exclude(owner_id=None).order_by("email")
    status = 200
    if account_id is None:
        if request.method == "POST":
            match = accounts.filter(email__iexact=request.POST.get("email", "").strip()).first()
            if match:
                return redirect("quota_detail", account_id=match.pk)
            context["problem"] = labels["missing"]
        context["page"] = Paginator(accounts, 25).get_page(request.GET.get("page"))
    else:
        account = get_object_or_404(accounts, pk=account_id)
        if request.method == "POST":
            try:
                action = request.POST.get("action")
                if action not in ("save", "reset"):
                    raise workspace.WorkspaceProblem("invalid_limit", 422)
                expected = _bytes(request.POST.get("expected", ""))
                amount = _bytes(request.POST.get("limit_bytes", "")) if action == "save" else None
                info = workspace.set_quota(account.owner_id, amount, expected=expected)
            except workspace.WorkspaceProblem as error:
                context["problem"] = labels[error.code]
                status = error.status
            else:
                receipt = uuid4().hex
                LOG.info("quota request_id=%s actor=%s owner=%s old=%s new=%s action=%s",
                         receipt, request.user.pk, account.owner_id, expected, info["limit_bytes"], action)
                request.session["quota_saved"] = [str(account.pk), receipt]
                return redirect("quota_detail", account_id=account.pk)
        saved = request.session.pop("quota_saved", None)
        context.update(account=account, quota=workspace.quota(account.owner_id),
                       custom=WorkspaceQuota.objects.filter(owner_id=account.owner_id).exists(),
                       receipt=saved[1] if saved and saved[0] == str(account.pk) else None)
    return render(request, "seller_plugin/quota_admin.html", context, status=status)
