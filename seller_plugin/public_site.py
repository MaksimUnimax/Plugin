"""R6 public site: server HTML, isolated from authenticated workspaces.

Only an explicitly enabled instance exposes these routes. No model, tracking,
shop credentials, or paid requests are wired into the initial landing candidate.
"""
import json
from pathlib import Path
from django.conf import settings
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_safe
from django.utils.html import escape
from . import views

PAGES = tuple(json.loads(Path(__file__).with_name("public_site_catalog.json").read_text(encoding="utf-8")))
BY_KEY = {p["key"]: p for p in PAGES}

def root(request):
    # Preserve the existing authenticated cabinet and every POST path.
    if not settings.PUBLIC_SITE_ENABLED or request.user.is_authenticated or request.method not in ("GET", "HEAD"):
        return views.cabinet(request)
    # Preserve legacy cabinet-specific deep links rather than consuming them.
    if "chat" in request.GET or "lang" in request.GET:
        return views.cabinet(request)
    return page(request, "home", root_shell=True)

@require_safe
def page(request, key, root_shell=False):
    if not settings.PUBLIC_SITE_ENABLED or key not in BY_KEY:
        raise Http404
    p = BY_KEY[key]
    canonical = settings.PUBLIC_ORIGIN + p["url"]
    indexable = settings.PUBLIC_SITE_INDEXABLE and not root_shell and not request.user.is_authenticated
    response = render(request, "seller_plugin/public_site.html", {
        "page": p, "pages": PAGES, "related": [BY_KEY[k] for k in p["links"]],
        "canonical": canonical, "indexable": indexable,
        "root_shell": root_shell, "signup_enabled": settings.CUSTOMER_SIGNUP_ENABLED,
        "manager_enabled": settings.MANAGER_ENABLED,
    })
    if not indexable or request.user.is_authenticated:
        response["X-Robots-Tag"] = "noindex, nofollow"
    if request.user.is_authenticated:
        from django.utils.cache import add_never_cache_headers
        add_never_cache_headers(response)
    return response

@require_safe
def ask(request):
    if not settings.PUBLIC_SITE_ENABLED:
        raise Http404
    return redirect("/?panel=chat")

@require_safe
def robots(request):
    if not settings.PUBLIC_SITE_ENABLED:
        raise Http404
    if not settings.PUBLIC_SITE_INDEXABLE:
        return HttpResponse("User-agent: *\nDisallow: /\n", content_type="text/plain")
    return HttpResponse("User-agent: *\nDisallow: /\nAllow: /$\nAllow: /about/\nAllow: /public-site/assets/\nDisallow: /about/ask\nSitemap: " + settings.PUBLIC_ORIGIN + "/sitemap.xml\n", content_type="text/plain")

@require_safe
def sitemap(request):
    if not settings.PUBLIC_SITE_ENABLED:
        raise Http404
    urls = PAGES if settings.PUBLIC_SITE_INDEXABLE else ()
    body = "".join("<url><loc>" + escape(settings.PUBLIC_ORIGIN + p["url"]) + "</loc></url>" for p in urls)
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
