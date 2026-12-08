"""Store grants visible to the owner through the signed-in Stage gateway."""

from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from . import permissions
from .sandbox import authenticate_stage, record_stage_success


@never_cache
@require_GET
@record_stage_success
def access(request, key_id=None):
    try:
        owner_id = authenticate_stage(request)
        identity_id = request._stage_identity_id
        if key_id is None:
            entries = permissions.list_stage_permissions(owner_id, identity_id)
        else:
            entries = [permissions.stage_effective_permissions(owner_id, identity_id, key_id)]
    except permissions.AccessDenied as error:
        return JsonResponse({"error": error.code}, status=error.http_status)
    return JsonResponse({"connections": entries})
