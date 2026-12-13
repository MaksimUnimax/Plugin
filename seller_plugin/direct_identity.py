"""OAuth adapter and cabinet connection receipts for Direct."""
from hashlib import sha256
from uuid import UUID
from asgiref.sync import sync_to_async
from django.conf import settings
from django.db.models import F
from django.utils import timezone
from mcp.server.auth.provider import AccessToken
from oauth2_provider.models import get_access_token_model, get_application_model
from .direct_oauth import SCOPE
from .manager_funnel import record_member_milestone
from .models import DirectAccessOverlap, DirectMCPReceipt, StageIdentity


class CabinetAccessToken(AccessToken):
    token_family: UUID
    identity_id: int


class CabinetTokenVerifier:
    async def verify_token(self, token):
        if not 30 <= len(token) <= 128 or not token.isascii():
            return None

        model = get_access_token_model()
        registration_source = get_application_model().RegistrationSource.DCR
        checksum = sha256(token.encode()).hexdigest()
        eligible = model.objects.select_related("application", "refresh_token").filter(
            refresh_token__application_id=F("application_id"),
            refresh_token__user_id=F("user_id"),
            user__is_active=True,
            user__customer_account__isnull=False,
            application__registration_source=registration_source,
            refresh_token__resource=[settings.CHATGPT_MCP_URL],
            refresh_token__revoked__isnull=True,
            refresh_token__token_family__isnull=False,
        )
        access = await eligible.filter(token_checksum=checksum).afirst()
        # The OAuth client can refresh again between initialize and tools/call.
        # Only a routine rotation creates an overlap. Resolve the *live* grant on
        # every request so revocation and a scope reduction take immediate effect.
        deadline = None
        if access is None:
            previous = await DirectAccessOverlap.objects.select_related("identity").filter(
                checksum=checksum, expires_at__gt=timezone.now(),
                identity__channel=StageIdentity.Channel.DIRECT, identity__issuer=settings.PUBLIC_ORIGIN,
            ).afirst()
            if not previous:
                return None
            deadline = previous.expires_at
            access = await eligible.filter(
                user_id=previous.identity.owner_id,
                refresh_token__token_family=previous.identity.subject,
            ).afirst()
        if not access or access.resource != [settings.CHATGPT_MCP_URL] or not access.is_valid([SCOPE]):
            return None

        identity = await StageIdentity.objects.filter(
            owner_id=access.user_id, issuer=settings.PUBLIC_ORIGIN, subject=str(access.refresh_token.token_family),
            channel=StageIdentity.Channel.DIRECT,
        ).only("pk").afirst()
        if identity is None or (deadline is not None and timezone.now() >= deadline):
            return None

        return CabinetAccessToken(
            token_family=access.refresh_token.token_family, identity_id=identity.pk,
            token=token, client_id=access.application.client_id, subject=str(access.user_id),
            scopes=list(access.scopes), expires_at=int(min(access.expires, deadline or access.expires).timestamp()),
            resource=access.resource[0],
        )


async def _record_receipt(access: CabinetAccessToken, request_id: UUID, *, business_operation=None):
    await DirectMCPReceipt.objects.aupdate_or_create(
        owner_id=access.subject, resource=settings.CHATGPT_MCP_URL, token_family=access.token_family,
        defaults={"client_id": access.client_id, "request_id": request_id, "called_at": timezone.now},
    )
    await sync_to_async(record_member_milestone)(
        "mcp_connection_verified", access.subject, {"channel": "direct_mcp", "requestId": request_id.hex},
    )
    if business_operation is not None:
        await sync_to_async(record_member_milestone)(
            "first_business_task_success", access.subject,
            {"operation": business_operation, "requestId": request_id.hex},
        )
