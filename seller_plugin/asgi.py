"""ASGI entry point for the cabinet and the optional direct Sellrum MCP."""

import os

from django.conf import settings
from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "seller_plugin.settings")


def _application():
    cabinet = get_asgi_application()
    if not settings.CHATGPT_OAUTH_ENABLED:
        return cabinet

    from .direct_mcp import mount_mcp
    from .disk.transfer import wrap
    return wrap(mount_mcp(cabinet))


application = _application()
