"""Resolve a Direct principal from the cabinet. No request parameter identifies an owner."""
from dataclasses import dataclass
from uuid import UUID

from django.conf import settings
from django.contrib.auth import get_user_model

from seller_plugin.disk.ledger import Fault
from seller_plugin.models import StageIdentity, StageStoreGrant


def uid(value):
    try:
        return UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        raise Fault("invalid_id", 422) from None


def stamp(grant):
    return [grant.key_revision, grant.revision]


@dataclass(frozen=True)
class CabinetWorkspace:
    """Files of the signed-in member. A web session has no selected OAuth stores."""
    owner: int

    def check(self):
        if not get_user_model().objects.filter(pk=self.owner, is_active=True).exists():
            raise Fault("workspace_required", 403)

    def stores(self):
        return {"connections": []}

    def grant(self, key_id, expected=None):
        raise Fault("store_connection_required", 403)


@dataclass(frozen=True)
class Context:
    owner: int
    identity: int
    family: str | None = None

    def check(self, workspace=True):
        from seller_plugin.direct_oauth import _active_grants

        links = StageIdentity.objects.filter(
            owner_id=self.owner, pk=self.identity, channel=StageIdentity.Channel.DIRECT,
            issuer=settings.PUBLIC_ORIGIN, owner__is_active=True,
        )
        if self.family is not None:
            links = links.filter(subject=self.family)
        link = links.first()
        if link is None or not _active_grants(self.owner).filter(token_family=link.subject).exists():
            raise Fault("connection_revoked", 403)
        if workspace and not link.workspace_enabled:
            raise Fault("workspace_reconnect_required", 403)
        return link

    def grants(self):
        link = self.check(workspace=False)
        return StageStoreGrant.objects.filter(
            identity=link, key__owner_id=self.owner,
        ).select_related("key").defer("key__sealed")

    def grant(self, key_id, expected=None):
        row = self.grants().filter(key_id=uid(key_id)).first()
        if row is None:
            raise Fault("key_not_found", 404)
        if row.key_revision != row.key.revision or (expected is not None and stamp(row) != expected):
            raise Fault("changed_key")
        return row

    def stores(self):
        from seller_plugin.permissions import describe_grant
        return {"connections": [describe_grant(row) for row in self.grants().order_by("key__provider", "key_id")]}


def check_link(owner, identity):
    return Context(owner, identity).check()
