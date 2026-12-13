"""Cabinet token settings for Wildberries."""
import base64
import json
import re
from sellrum_core.gateway import VerificationError


def _wb_claims(token):
    # Unsigned claims guide routing. WB must accept the credential before permissions are recorded.
    match = re.fullmatch(r"[A-Za-z0-9_-]+\.([A-Za-z0-9_-]+)\.[A-Za-z0-9_-]+", token)
    if not match:
        raise VerificationError("credential_format")
    blob = match[1]
    try:
        claims = json.loads(base64.urlsafe_b64decode(blob + "=" * (-len(blob) % 4)))
    except (ValueError, UnicodeError):
        raise VerificationError("credential_format") from None
    if not isinstance(claims, dict):
        raise VerificationError("credential_format")
    return claims


def wb_authorization(token, *, owner_id):
    from django.conf import settings

    claims = _wb_claims(token)
    kind = claims.get("acc")
    if kind == 2 and claims.get("t") is True:
        raise VerificationError("wb_promotion_sandbox_unavailable")
    if type(kind) is not int or kind not in (1, 3, 4) or claims.get("t") is not False:
        raise VerificationError("credential_format")

    headers = {"Authorization": token, "Accept": "application/json"}
    target = claims.get("for")
    if kind == 3:
        if target != "self":
            raise VerificationError("credential_format")
        if not settings.LOCAL_STAGE and str(owner_id) != settings.WB_PERSONAL_OWNER_ID:
            raise VerificationError("wb_personal_owner_only")
        return claims, headers
    if kind == 4:
        if not settings.WB_SERVICE_ID or not settings.WB_SERVICE_SECRET:
            raise VerificationError("wb_service_unconfigured")
        if target != f"asid:{settings.WB_SERVICE_ID}":
            raise VerificationError("wb_service_mismatch")
    elif "for" in claims:
        raise VerificationError("credential_format")
    if settings.WB_SERVICE_SECRET:
        headers["X-Client-Secret"] = settings.WB_SERVICE_SECRET
    return claims, headers
