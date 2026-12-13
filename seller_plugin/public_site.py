"""Server-rendered public landing pages, separate from authenticated workspaces."""
import json
from pathlib import Path

from django.conf import settings
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.utils.cache import add_never_cache_headers
from django.utils.html import escape
from django.views.decorators.http import require_safe

from . import manager_funnel, views


PAGES = tuple(json.loads(Path(__file__).with_name("public_site_catalog.json").read_text(encoding="utf-8")))
KK_TRANSLATIONS = json.loads(Path(__file__).with_name("public_site_catalog_kk.json").read_text(encoding="utf-8"))
BY_KEY = {p["key"]: p for p in PAGES}
PAGES_BY_LANGUAGE = {
    "ru": BY_KEY,
    "kk": {
        p["key"]: {**p, **KK_TRANSLATIONS[p["key"]], "url": "/kk" + p["url"]}
        for p in PAGES
        if p["key"] in KK_TRANSLATIONS
    },
}
WORDS = {
    "ru": {
        "skip": "К содержанию", "panels": "Панели", "chat": "Чат", "description": "Описание",
        "theme": "Сменить тему", "menu": "Меню Sellrum", "collapse": "Свернуть", "sections": "Разделы Sellrum",
        "locales": "Язык страницы", "ask": "Задать вопрос", "cabinet": "Личный кабинет", "login": "Войти",
        "register": "Создать аккаунт", "support": "Поддержка", "info": "Информация о сервисе", "manager": "Менеджер Sellrum",
        "connect": "Как подключить",
        "stage": "Сайт в разработке. Описания относятся к целевому продукту, подтверждённые примеры отмечены как Stage.",
        "evidence": "Что уже проверялось", "related": "Читайте также",
        "footer": "Рабочее пространство вашего ChatGPT.", "registration_closed": "Регистрация в этом окружении отключена.",
    },
    "kk": {
        "skip": "Мазмұнға өту", "panels": "Панельдер", "chat": "Чат", "description": "Сипаттама",
        "theme": "Тақырыпты ауыстыру", "menu": "Sellrum мәзірі", "collapse": "Жию", "sections": "Sellrum бөлімдері",
        "locales": "Бет тілі", "ask": "Сұрақ қою", "cabinet": "Жеке кабинет", "login": "Кіру",
        "register": "Аккаунт ашу", "support": "Қолдау", "info": "Қызмет туралы ақпарат", "manager": "Sellrum менеджері",
        "connect": "Қалай қосылуға болады",
        "stage": "Сайт әзірленіп жатыр. Сипаттамалар жоспарланған өнімге қатысты, тексерілген мысалдар Stage деп белгіленген.",
        "evidence": "Не тексерілді", "related": "Қосымша бөлімдер",
        "footer": "Сіздің ChatGPT жұмыс кеңістігіңіз.", "registration_closed": "Бұл ортада тіркелу өшірілген.",
    },
}


def root(request):
    # Preserve the existing authenticated cabinet and every POST path.
    if not settings.PUBLIC_SITE_ENABLED or request.user.is_authenticated or request.method not in ("GET", "HEAD"):
        return views.cabinet(request)
    # Preserve legacy cabinet-specific deep links rather than consuming them.
    if "chat" in request.GET or "lang" in request.GET:
        return views.cabinet(request)
    return page(request, "home", root_shell=True)


@require_safe
def page(request, key, root_shell=False, lang="ru"):
    pages = PAGES_BY_LANGUAGE.get(lang, {})
    if not settings.PUBLIC_SITE_ENABLED or key not in pages:
        raise Http404
    current = pages[key]
    translations = {language: catalog[key]["url"] for language, catalog in PAGES_BY_LANGUAGE.items() if key in catalog}
    canonical = settings.PUBLIC_ORIGIN + current["url"]
    indexable = settings.PUBLIC_SITE_INDEXABLE and not root_shell and not request.user.is_authenticated
    visit_id = manager_funnel.landing_id(request)
    response = render(request, "seller_plugin/public_site.html", {
        "page": current, "pages": pages.values(),
        "related": [pages[k] for k in current["links"] if k in pages],
        "canonical": canonical, "indexable": indexable, "lang": lang, "words": WORDS[lang],
        "language_paths": translations, "connect_url": pages["connect"]["url"], "brand_url": pages["home"]["url"] if lang == "kk" else "/",
        "ask_url": "/kk/about/ask" if lang == "kk" else "/about/ask",
        "alternate_urls": {
            language: settings.PUBLIC_ORIGIN + url for language, url in translations.items()
        } if len(translations) > 1 and not root_shell else {},
        "signup_enabled": settings.CUSTOMER_SIGNUP_ENABLED, "manager_enabled": settings.MANAGER_ENABLED,
        "register_url": manager_funnel.registration_url(lang, visit_id) if settings.CUSTOMER_SIGNUP_ENABLED else "",
    })
    response["X-Robots-Tag"] = "index, follow" if indexable else "noindex, nofollow"
    if visit_id:
        manager_funnel.record_landing(visit_id, key, lang)
    if request.user.is_authenticated or (visit_id and settings.CUSTOMER_SIGNUP_ENABLED):
        add_never_cache_headers(response)
    return response


def index_headers(get_response):
    """Only public landing pages explicitly opt in to indexing."""
    def middleware(request):
        response = get_response(request)
        if request.path_info not in ("/robots.txt", "/sitemap.xml") and not request.path_info.startswith("/public-site/assets/"):
            response.setdefault("X-Robots-Tag", "noindex, nofollow")
        return response
    return middleware


@require_safe
def ask(request, lang="ru"):
    if not settings.PUBLIC_SITE_ENABLED:
        raise Http404
    path = PAGES_BY_LANGUAGE["kk"]["home"]["url"] if lang == "kk" else "/"
    return redirect(path + "?panel=chat")


@require_safe
def robots(request):
    if not settings.PUBLIC_SITE_ENABLED:
        raise Http404
    if not settings.PUBLIC_SITE_INDEXABLE:
        return HttpResponse("User-agent: *\nDisallow: /\n", content_type="text/plain")
    return HttpResponse(
        "User-agent: *\nAllow: /$\nAllow: /about/\nAllow: /kk/about/\nAllow: /public-site/assets/\n"
        "Disallow: /about/ask\nDisallow: /kk/about/ask\nSitemap: " + settings.PUBLIC_ORIGIN + "/sitemap.xml\n",
        content_type="text/plain",
    )


@require_safe
def sitemap(request):
    if not settings.PUBLIC_SITE_ENABLED:
        raise Http404
    pages = (p for catalog in PAGES_BY_LANGUAGE.values() for p in catalog.values()) if settings.PUBLIC_SITE_INDEXABLE else ()
    body = "".join("<url><loc>" + escape(settings.PUBLIC_ORIGIN + p["url"]) + "</loc></url>" for p in pages)
    return HttpResponse('<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + body + "</urlset>", content_type="application/xml")


@require_safe
def asset(request, name):
    if not settings.PUBLIC_SITE_ENABLED or name not in ("layout.css", "layout.js", "cabinet.css", "manager.js", "manager-admin.js", "manager-admin.css"):
        raise Http404
    path = Path(__file__).with_name("public_site_assets") / name
    response = HttpResponse(path.read_bytes(), content_type="text/css; charset=utf-8" if name.endswith(".css") else "application/javascript; charset=utf-8")
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "public, max-age=300"
    return response
