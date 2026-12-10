"""Serve the direct Sellrum MCP from the optional OAuth-enabled cabinet."""

from hashlib import sha256
import logging
from urllib.parse import urlsplit
from uuid import uuid4

from django.conf import settings
from django.urls import Resolver404, resolve
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from oauth2_provider.models import get_access_token_model, get_application_model
from pydantic import AnyHttpUrl
from starlette.responses import PlainTextResponse

from .direct_oauth import SCOPE


LOG = logging.getLogger(__name__)


class CabinetTokenVerifier:
    async def verify_token(self, token):
        if not 30 <= len(token) <= 128 or not token.isascii():
            return None

        model = get_access_token_model()
        registration_source = get_application_model().RegistrationSource.DCR
        access = await model.objects.select_related("application").filter(
            token_checksum=sha256(token.encode()).hexdigest(),
            user__is_active=True,
            user__customer_account__isnull=False,
            application__registration_source=registration_source,
        ).afirst()
        if not access or access.resource != [settings.CHATGPT_MCP_URL] or not access.is_valid([SCOPE]):
            return None

        return AccessToken(
            token=token, client_id=access.application.client_id, subject=str(access.user_id),
            scopes=list(access.scopes), expires_at=int(access.expires.timestamp()),
            resource=access.resource[0],
        )


def mount_mcp(cabinet):
    resource = urlsplit(settings.CHATGPT_MCP_URL)
    mcp_path = resource.path or "/"
    try:
        resolve(mcp_path)
    except Resolver404:
        pass
    else:
        raise ValueError("The direct MCP path overlaps a cabinet route")
    server = FastMCP(
        "Sellrum", streamable_http_path=mcp_path, stateless_http=True, json_response=True,
        token_verifier=CabinetTokenVerifier(),
        auth=AuthSettings(
            issuer_url=AnyHttpUrl(settings.PUBLIC_ORIGIN), resource_server_url=AnyHttpUrl(settings.CHATGPT_MCP_URL),
            required_scopes=[SCOPE], validate_token_resource=True,
        ),
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True, allowed_hosts=[resource.netloc],
            allowed_origins=[settings.PUBLIC_ORIGIN, "https://chatgpt.com"],
        ),
    )

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False), structured_output=True)
    def sellrum_onboarding_check() -> dict[str, str]:
        """Verify a Sellrum connection and return its request ID."""
        if get_access_token() is None:
            raise ToolError("Sellrum authorization is required.")
        request_id = uuid4().hex
        LOG.info("request_id=%s tool=sellrum_onboarding_check status=connected", request_id)
        return {"status": "connected", "request_id": request_id}

    mcp_app = server.streamable_http_app()

    async def application(scope, receive, send):
        if scope["type"] == "lifespan":
            await mcp_app(scope, receive, send)
        elif scope["type"] == "http" and scope["path"] == mcp_path:
            if scope["scheme"] != "https":
                response = PlainTextResponse("HTTPS is required", status_code=400)
                await response(scope, receive, send)
                return
            await mcp_app(scope, receive, send)
        else:
            await cabinet(scope, receive, send)

    return application
