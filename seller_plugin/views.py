"""Cabinet forms and authenticated checks at the chat adapter boundary."""

import json
from uuid import UUID

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone, translation
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST, require_http_methods
from django.views.decorators.debug import sensitive_post_parameters

from . import permissions
from .accounts import ACCOUNT_WORDS, CabinetAuthenticationForm, allow_login, language_for
from sellrum_core.gateway import WB_TOKEN_ERRORS, VerificationError, name_for, observations
from .models import ChatConnection, Consent, Provider, StoreKey


_WORDS = {
    "ru": {
        "title": "Подключения магазинов", "key": "Ключ", "add": "Подключить магазин",
        "name": "Название подключения", "provider": "Площадка и API", "chat": "Подключение ChatGPT",
        "id": "Client ID для Ozon", "secret": "Ключ или токен", "save": "Сохранить согласие",
        "readonly": "Только чтение", "edit": "Чтение и редактирование", "mode": "Режим ChatGPT",
        "verified": "Подтверждённые операции записи", "available": "Чтение по данным проверки ключа",
        "api_checks": "Последние ответы API по методам",
        "api_note": "Показан последний ответ для текущей версии ключа. Площадка проверяет доступ при каждом запросе.",
        "unknown": "Право записи не подтверждено", "empty": "Нет подтверждённых операций",
        "allow": "Разрешить редактирование через этот ключ скриптами ChatGPT",
        "connect": "Подключить", "refresh": "Проверить права", "replace": "Заменить ключ",
        "new_secret": "Новый ключ или токен", "logout": "Выйти", "no_chat": "Подключение ChatGPT отсутствует",
        "password": "Пароль", "billing": "Доступ", "sandbox": "Песочница", "stage_connection": "Подключить ChatGPT",
        "scripts": "Мои скрипты",
        "unavailable": "API площадки не ответил. Текущий ключ и согласие сохранены.",
        "rate_limit": "Площадка ограничила частоту запросов. Повторите проверку позже.",
        "wb_personal_owner_only": "Персональный токен доступен в собственной установке владельца.",
        "wb_service_unconfigured": "Для сервисного токена администратор должен настроить ID и секрет сервиса WB.",
        "wb_service_mismatch": "Этот сервисный токен выдан для другого сервиса WB.",
        "wb_promotion_sandbox_unavailable": "WB отключил песочницу продвижения. Тестовый токен не читает реальные кампании.",
        "other_key": "Для другого магазина создайте отдельное подключение.",
        "failed": "Права не подтверждены. Проверьте ключ и повторите попытку.",
        "bad_form": "Проверьте поля формы и обновите страницу.",
        "changed": "Подключение изменилось. Обновите страницу и проверьте права.",
    },
    "kk": {
        "title": "Дүкен қосылымдары", "key": "Кілт", "add": "Дүкенді қосу",
        "name": "Қосылым атауы", "provider": "Платформа және API", "chat": "ChatGPT қосылымы",
        "id": "Ozon үшін Client ID", "secret": "Кілт немесе токен", "save": "Келісімді сақтау",
        "readonly": "Тек оқу", "edit": "Оқу және өңдеу", "mode": "ChatGPT режимі",
        "verified": "Расталған жазу операциялары", "available": "Кілтті тексеру кезіндегі оқу әдістері",
        "api_checks": "Әр әдіс бойынша API соңғы жауаптары",
        "api_note": "Кілттің ағымдағы нұсқасына берілген соңғы жауап көрсетіледі. Платформа рұқсатты әр сұрауда тексереді.",
        "unknown": "Жазу құқығы расталмаған", "empty": "Расталған операциялар жоқ",
        "allow": "Осы кілт арқылы ChatGPT скрипттеріне өңдеуге рұқсат беру",
        "connect": "Қосу", "refresh": "Құқықтарды тексеру", "replace": "Кілтті ауыстыру",
        "new_secret": "Жаңа кілт немесе токен", "logout": "Шығу", "no_chat": "ChatGPT қосылымы жоқ",
        "password": "Құпиясөз", "billing": "Қолжетімділік", "sandbox": "Оқшауланған орта", "stage_connection": "ChatGPT қосу",
        "scripts": "Менің скрипттерім",
        "unavailable": "Платформа API жауап бермеді. Ағымдағы кілт пен келісім сақталды.",
        "rate_limit": "Платформа сұрау жиілігін шектеді. Тексеруді кейін қайталаңыз.",
        "wb_personal_owner_only": "Жеке токен иесінің жеке орнатылымында қолжетімді.",
        "wb_service_unconfigured": "Сервистік токен үшін әкімші WB сервисінің ID және құпиясын баптауы керек.",
        "wb_service_mismatch": "Бұл сервистік токен басқа WB сервисіне берілген.",
        "wb_promotion_sandbox_unavailable": "WB жарнаманың сынақ ортасын өшірді. Сынақ токені нақты науқандарды оқи алмайды.",
        "other_key": "Басқа дүкен үшін бөлек қосылым жасаңыз.",
        "failed": "Құқықтар расталмады. Кілтті тексеріп, қайта көріңіз.",
        "bad_form": "Өрістерді тексеріп, бетті жаңартыңыз.",
        "changed": "Қосылым өзгерді. Бетті жаңартып, құқықтарды тексеріңіз.",
    },
}


def _language(request):
    return language_for(request)


class CabinetLogin(LoginView):
    template_name = "seller_plugin/login.html"
    authentication_form = CabinetAuthenticationForm

    def dispatch(self, request, *args, **kwargs):
        self.language = _language(request)
        with translation.override(self.language):
            return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        words = ACCOUNT_WORDS[self.language]
        context.update(t=words, title=words["login"], lang=self.language,
                       signup_enabled=settings.CUSTOMER_SIGNUP_ENABLED)
        form = context["form"]
        form.fields["username"].label = words["identifier"]
        form.fields["password"].label = _WORDS[self.language]["password"]
        return context

    def post(self, request, *args, **kwargs):
        if not allow_login(request):
            context = self.get_context_data(form=self.get_form_class()(), rate_limited=True)
            return self.render_to_response(context, status=429)
        return super().post(request, *args, **kwargs)


def _verification_failure(request, error):
    if error.code in WB_TOKEN_ERRORS:
        return _display(request, error.code, 422)
    if error.status == 429:
        return _display(request, "rate_limit", 429)
    if error.code == "provider_unavailable":
        return _display(request, "unavailable", 503)
    return _display(request, "failed", 422)


def support_operator(user):
    if not settings.MANAGER_ENABLED:
        return False
    from .manager_views import has_support_role
    return has_support_role(user)


def _display(request, error=None, status=200):
    language = _language(request)
    owner = request.user.pk
    connections = list(ChatConnection.objects.filter(
        owner_id=owner, active=True, expires_at__gt=timezone.now()
    ).order_by("label", "id"))
    chat_id = request.GET.get("chat")
    current = next((connection for connection in connections if str(connection.id) == chat_id), None)
    current = current or (connections[0] if connections else None)
    consents = {
        consent.key_id: consent for consent in Consent.objects.filter(connection=current)
    } if current else {}
    checked = observations(owner)
    cards = []
    for key in StoreKey.objects.defer("sealed").filter(owner_id=owner).order_by("created_at", "id"):
        writes = key.capabilities.get("writes", [])
        consent = consents.get(key.id)
        allowed = bool(consent and consent.key_revision == key.revision and
                       any(action in consent.actions for action in writes))
        cards.append({
            "checks": checked.get(str(key.id), []),
            "key": key, "can_edit": bool(writes), "has_consent": allowed,
            "consent_revision": consent.revision if consent else 0,
            "reads": [name_for(action, language) for action in key.capabilities.get("reads", [])],
            "writes": [name_for(action, language) for action in writes],
        })
    return render(request, "seller_plugin/cabinet.html", {
        "telegram_available": settings.CHATGPT_OAUTH_ENABLED,
        "t": _WORDS[language], "lang": language, "cards": cards,
        "providers": Provider.choices, "connections": connections, "chat": current,
        "error": _WORDS[language].get(error) if error else None,
        "chatgpt_link": reverse("stage_connection" if settings.STAGE_LINK_ENABLED else "chatgpt_connection")
        if settings.STAGE_LINK_ENABLED or settings.CHATGPT_LINK_ENABLED else "",
        "manager_shell": settings.PUBLIC_SITE_ENABLED,
        "manager_enabled": settings.MANAGER_ENABLED,
        "support_operator": support_operator(request.user),
    }, status=status)


_CHATGPT_WORDS = {
    "ru": {
        "title": "Подключение ChatGPT", "back": "Личный кабинет", "name": "Название",
        "setup_steps": (
            "В разделе «Плагины» ChatGPT нажмите «+» и выберите «Добавить пользовательский MCP-сервер».",
            "Укажите имя Sellrum, скопируйте адрес с этой страницы и выберите OAuth. Расширенные поля OAuth оставьте пустыми. Подтвердите предупреждение ChatGPT и создайте плагин.",
            "Если вы уже вошли в Sellrum, продолжите в этой сессии. Выберите магазины и подтвердите доступ.",
            "Установите созданный плагин. Откройте новый обычный чат, выберите Sellrum через @ и отправьте запрос проверки.",
        ),
        "auth": "Авторизация", "mcp_address": "Адрес MCP-сервера",
        "copy": "Скопировать", "copied": "Адрес скопирован",
        "copy_hint": "Адрес выделен. Скопируйте его через меню браузера.",
        "open_plugins": "Открыть плагины ChatGPT",
        "connections": "Подключения", "unlinked": "Активных подключений пока нет.",
        "pending": "Ожидает первого вызова", "connected": "Подключение проверено",
        "receipt": "ID проверки", "revoke": "Отозвать доступ",
        "revoked": "Доступ ChatGPT отозван.",
        "store_rights": "Магазины и права",
        "no_stores": "Подключению не предоставлен доступ к магазинам.",
        "read_operations": "Чтение по данным проверки ключа",
        "no_read_operations": "При проверке ключа чтение не подтверждено.",
        "self_check": "Проверка подключения",
        "self_check_help": "Вставьте запрос в обычный чат с подключённым Sellrum. После ответа обновите страницу и сравните ID проверки с request_id из чата.",
        "self_check_prompt": "Один раз вызови sellrum_onboarding_check через Sellrum. Верни фактические status и request_id. При ошибке верни её точный текст.",
        "self_check_copied": "Запрос скопирован",
        "self_check_copy_hint": "Запрос выделен. Скопируйте его через меню браузера.",
        "troubleshoot": "Если проверка не прошла",
        "auth_issue": "Срок авторизации истёк или доступ отозван",
        "auth_help": "Откройте Sellrum в настройках плагинов ChatGPT и подтвердите OAuth. Если вы уже вошли в Sellrum, используйте эту сессию.",
        "scope_issue": "Магазин или права недоступны",
        "scope_help": "Проверьте, что магазин подключён в личном кабинете и выбран при согласии OAuth.",
        "platform_issue": "Политика рабочего пространства и тариф",
        "platform_help": "Если Sellrum недоступен при установке или в чате, проверьте, разрешены ли приложения и пользовательские MCP-серверы в вашем рабочем пространстве и на вашем тарифе.",
    },
    "kk": {
        "title": "ChatGPT қосылымы", "back": "Жеке кабинет", "name": "Атауы",
        "setup_steps": (
            "ChatGPT плагиндер бөлімінде «+» түймесін басып, «Пайдаланушы MCP серверін қосу» тармағын таңдаңыз.",
            "Sellrum атауын енгізіп, осы беттегі мекенжайды көшіріңіз және OAuth таңдаңыз. OAuth қосымша өрістерін бос қалдырыңыз. ChatGPT ескертуін растап, плагин жасаңыз.",
            "Sellrum жүйесіне кіріп қойған болсаңыз, сол сеанспен жалғастырыңыз. Дүкендерді таңдаңыз және кіру рұқсатын растаңыз.",
            "Жасалған плагинді орнатыңыз. Жаңа кәдімгі чат ашып, @ арқылы Sellrum таңдаңыз және тексеру сұрауын жіберіңіз.",
        ),
        "auth": "Авторизация", "mcp_address": "MCP серверінің мекенжайы",
        "copy": "Көшіру", "copied": "Мекенжай көшірілді",
        "copy_hint": "Мекенжай белгіленді. Оны браузер мәзірінен көшіріңіз.",
        "open_plugins": "ChatGPT плагиндерін ашу",
        "connections": "Қосылымдар", "unlinked": "Белсенді қосылымдар әлі жоқ.",
        "pending": "Алғашқы сұрау күтілуде", "connected": "Қосылым тексерілді",
        "receipt": "Тексеру ID", "revoke": "Рұқсатты қайтарып алу",
        "revoked": "ChatGPT рұқсаты қайтарып алынды.",
        "store_rights": "Дүкендер мен рұқсаттар",
        "no_stores": "Бұл қосылымға дүкендерге кіру рұқсаты берілмеген.",
        "read_operations": "Кілтті тексеру кезіндегі оқу әдістері",
        "no_read_operations": "Кілтті тексеру кезінде оқу мүмкіндігі расталмады.",
        "self_check": "Қосылымды тексеру",
        "self_check_help": "Сұрауды Sellrum қосылған кәдімгі чатқа енгізіңіз. Жауап келген соң бетті жаңартып, тексеру ID мәнін чаттағы request_id мәнімен салыстырыңыз.",
        "self_check_prompt": "Sellrum арқылы sellrum_onboarding_check құралын бір рет шақыр. Нақты status пен request_id мәндерін қайтар. Қате болса, оның дәл мәтінін қайтар.",
        "self_check_copied": "Сұрау көшірілді",
        "self_check_copy_hint": "Сұрау белгіленді. Оны браузер мәзірінен көшіріңіз.",
        "troubleshoot": "Тексеру сәтсіз аяқталса",
        "auth_issue": "Авторизация мерзімі өтті немесе рұқсат қайтарылды",
        "auth_help": "ChatGPT плагиндерінің баптауларында Sellrum қолданбасын ашып, OAuth рұқсатын растаңыз. Sellrum жүйесіне кіріп қойған болсаңыз, сол сеансты пайдаланыңыз.",
        "scope_issue": "Дүкен немесе рұқсаттар қолжетімсіз",
        "scope_help": "Дүкеннің жеке кабинетте қосылғанын және OAuth рұқсатын берген кезде таңдалғанын тексеріңіз.",
        "platform_issue": "Жұмыс кеңістігінің саясаты және тариф",
        "platform_help": "Орнату кезінде немесе чатта Sellrum қолжетімсіз болса, жұмыс кеңістігіңіз бен тарифіңіз қолданбаларға және пайдаланушы MCP серверлеріне рұқсат беретінін тексеріңіз.",
    },
}


@login_required
@never_cache
@require_GET
def chatgpt_connection(request):
    language = _language(request)
    words = _CHATGPT_WORDS[language]
    connections = []
    revoked = False
    if settings.CHATGPT_OAUTH_ENABLED:
        from .direct_oauth import REVOCATION_NOTICE, cabinet_connections

        connections = cabinet_connections(request.user.pk)
        for connection in connections:
            for store in connection["stores"]:
                store["provider_name"] = Provider(store["provider"]).label
                store["read_names"] = [name_for(action, language) for action in store["read"]]
        revoked = request.session.pop(REVOCATION_NOTICE, False)
    return render(request, "seller_plugin/chatgpt_connection.html", {
        "title": words["title"], "t": words, "lang": language, "mcp_url": settings.CHATGPT_MCP_URL,
        "connections_enabled": settings.CHATGPT_OAUTH_ENABLED, "connections": connections, "revoked": revoked,
    })


def _values(form, provider):
    secret = form.get("secret", "").strip()
    client_id = form.get("client_id", "").strip()
    if not secret or len(secret) > 8192 or not secret.isascii() or not secret.isprintable():
        raise ValueError
    if provider == Provider.WB:
        return {"secret": secret}
    if not client_id or len(client_id) > 128 or not client_id.isascii() or not client_id.isprintable():
        raise ValueError
    return {"client_id": client_id, "secret": secret}


def _revision(value, minimum=1):
    result = int(value if value is not None else "")
    if not minimum <= result <= 2 ** 31 - 1:
        raise ValueError
    return result


def _leave(connection_id=None):
    from django.urls import reverse
    url = reverse("cabinet")
    if connection_id:
        try:
            selected = UUID(str(connection_id))
        except ValueError:
            return redirect(url)
        url += f"?chat={selected}"
    return redirect(url)


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
@sensitive_post_parameters("secret")
def cabinet(request):
    if request.method == "GET":
        return _display(request)
    provider = request.POST.get("provider")
    label = request.POST.get("label", "").strip()
    try:
        if provider not in Provider.values or not 1 <= len(label) <= 90:
            raise ValueError
        permissions.create_key(request.user.pk, provider, label, _values(request.POST, provider))
    except ValueError:
        return _display(request, "bad_form", 400)
    except VerificationError as error:
        return _verification_failure(request, error)
    return _leave(request.POST.get("chat"))


@login_required
@never_cache
@require_POST
@sensitive_post_parameters("secret")
def update_key(request, key_id, mutation):
    key = StoreKey.objects.defer("sealed").filter(pk=key_id, owner_id=request.user.pk).first()
    if not key:
        raise Http404
    try:
        revision = _revision(request.POST.get("revision"))
        credentials = _values(request.POST, key.provider) if mutation == "replace" else None
        permissions.refresh_key(request.user.pk, key.id, revision, credentials)
    except ValueError:
        return _display(request, "bad_form", 400)
    except VerificationError as error:
        return _verification_failure(request, error)
    except permissions.AccessDenied as error:
        return _display(request, "other_key" if error.code == "different_store" else "changed", error.http_status)
    return _leave(request.POST.get("chat"))


@login_required
@never_cache
@require_POST
def consent(request, key_id, connection_id):
    try:
        revision = _revision(request.POST.get("revision"))
        grant = _revision(request.POST.get("consent_revision"), minimum=0)
        permissions.set_consent(
            request.user.pk, key_id, connection_id, revision, grant, request.POST.get("enabled") == "yes"
        )
    except ValueError:
        return _display(request, "bad_form", 400)
    except permissions.AccessDenied as error:
        if error.http_status == 404:
            raise Http404 from None
        return _display(request, "changed", error.http_status)
    return _leave(connection_id)


@never_cache
@require_GET
def chat_access_overview(request):
    try:
        connection = permissions.authenticate_chat(request.headers.get("Authorization", ""))
        data = permissions.list_chat_permissions(connection.owner_id, connection.id)
    except permissions.AccessDenied as error:
        return JsonResponse({"error": error.code}, status=error.http_status)
    return JsonResponse({"connections": data})


@never_cache
@require_GET
def chat_access(request, key_id):
    try:
        connection = permissions.authenticate_chat(request.headers.get("Authorization", ""))
        data = permissions.effective_permissions(connection.owner_id, key_id, connection.id)
    except permissions.AccessDenied as error:
        return JsonResponse({"error": error.code}, status=error.http_status)
    return JsonResponse(data)


@csrf_exempt  # This endpoint accepts only the dedicated bearer, never a browser session.
@never_cache
@require_POST
def chat_write_check(request, key_id):
    try:
        connection = permissions.authenticate_chat(request.headers.get("Authorization", ""))
        body = json.loads(request.body) if request.content_type == "application/json" else None
        if not isinstance(body, dict) or not isinstance(body.get("operation"), str):
            raise ValueError
        revision = body.get("key_revision")
        grant = body.get("consent_revision")
        if type(revision) is not int or type(grant) is not int:
            raise ValueError
        with permissions.authorized_write(
            connection.owner_id, connection.id, key_id, revision, grant, body["operation"]
        ):
            return JsonResponse({"authorized": True})
    except ValueError:
        return JsonResponse({"error": "invalid_request"}, status=400)
    except permissions.AccessDenied as error:
        return JsonResponse({"error": error.code}, status=error.http_status)
