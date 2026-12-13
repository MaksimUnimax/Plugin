"""An account and its current Direct grant are the only authority for a run."""
from dataclasses import dataclass
from uuid import UUID

from django.conf import settings
from django.utils import timezone
from seller_plugin.models import StageIdentity, StageStoreGrant


class Fault(Exception):
    def __init__(self, code, status=409):
        self.code, self.status = code, status
        super().__init__(code)


def uid(value):
    try:
        return UUID(str(value))
    except ValueError:
        raise Fault("invalid_id", 422) from None


@dataclass(frozen=True)
class Context:
    owner: int
    identity: int

    def check(self, workspace=True):
        from seller_plugin.direct_oauth import _active_grants
        link = StageIdentity.objects.filter(
            id=self.identity, owner_id=self.owner, owner__is_active=True,
            owner__customer_account__isnull=False, issuer=settings.PUBLIC_ORIGIN,
            channel=StageIdentity.Channel.DIRECT,
        ).first()
        if not link or not _active_grants(self.owner).filter(token_family=link.subject).exists():
            raise Fault("connection_revoked", 403)
        if workspace and not link.workspace_enabled:
            raise Fault("workspace_reconnect_required", 403)
        return link

    def grants(self):
        self.check(False)
        return StageStoreGrant.objects.select_related("key").filter(
            identity_id=self.identity, key__owner_id=self.owner, identity__owner_id=self.owner)

    def grant(self, key_id, expected=None):
        grant = self.grants().filter(key_id=uid(key_id)).first()
        if not grant:
            raise Fault("key_not_found", 404)
        if grant.key_revision != grant.key.revision or (expected is not None and stamp(grant) != expected):
            raise Fault("changed_key")
        return grant

    def stores(self):
        entries = []
        for grant in self.grants().defer("key__sealed").order_by("key__provider", "key_id"):
            key = grant.key
            current = grant.key_revision == key.revision
            caps = key.capabilities if current else {}
            edits = sorted(set(grant.actions).intersection(caps.get("writes", [])))
            entries.append(dict(key_id=str(key.pk), provider=key.provider, label=key.label,
                                revision=key.revision, current=current, read=caps.get("reads", []),
                                edit=edits, advertised=len(caps.get("paths", [])),
                                write_state=caps.get("write_state", "unknown"),
                                write_capabilities=caps.get("writes", []),
                                consent_state="granted" if edits else "not_granted"))
        return {"connections": entries}


def stamp(grant):
    return [grant.key_revision, grant.revision]


def check_link(owner, identity):
    return Context(owner, identity).check()
