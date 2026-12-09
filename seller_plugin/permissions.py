"""Owner consent and the mandatory server-side gate for chat writes."""

from contextlib import contextmanager
from datetime import timedelta
import base64
import hashlib
import json
import os
import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.db import transaction
from django.utils import timezone

from .market_access import READ_PROVIDER, WRITE_PROVIDER, discover
from .models import ChatConnection, Consent, PermissionEvent, Provider, StageIdentity, StageStoreGrant, StoreKey


class AccessDenied(Exception):
    def __init__(self, code, http_status=403):
        self.code = code
        self.http_status = http_status


def _cipher():
    encoded_key = os.environ["PLUGIN_CREDENTIAL_KEY"]
    return AESGCM(base64.b64decode(encoded_key, validate=True))


def _associated_data(key):
    return f"{key.owner_id}:{key.id}:{key.provider}".encode()


def _seal(key, credentials):
    nonce = secrets.token_bytes(12)
    return nonce + _cipher().encrypt(
        nonce, json.dumps(credentials).encode(), _associated_data(key)
    )


def _open(key):
    sealed = bytes(key.sealed)
    return json.loads(_cipher().decrypt(sealed[:12], sealed[12:], _associated_data(key)))


def open_stage_credentials(key):
    try:
        values = _open(key)
    except (InvalidTag, KeyError, TypeError, ValueError):
        raise AccessDenied("credential_unavailable", 503) from None
    fields = ("secret",) if key.provider == Provider.WB else ("client_id", "secret")
    if not isinstance(values, dict) or any(
        not isinstance(values.get(field), str) or not values[field] for field in fields
    ):
        raise AccessDenied("credential_unavailable", 503)
    return values


def _record(key, action, connection=None, operations=()):
    PermissionEvent.objects.create(
        owner_id=key.owner_id, key_id=key.id, key_revision=key.revision,
        connection_id=connection.id if connection else None,
        action=action, operations=list(operations),
    )


def _key(owner_id, key_id, *, lock=False):
    source = StoreKey.objects.select_for_update() if lock else StoreKey.objects
    key = source.filter(owner_id=owner_id, pk=key_id).first()
    if not key:
        raise AccessDenied("key_not_found", 404)
    return key


def _connection(owner_id, connection_id, *, lock=False):
    source = ChatConnection.objects.select_for_update() if lock else ChatConnection.objects
    connection = source.filter(
        owner_id=owner_id, pk=connection_id, active=True, expires_at__gt=timezone.now()
    ).first()
    if not connection:
        raise AccessDenied("connection_not_found", 404)
    return connection


def _inspect(provider, credentials):
    from django.conf import settings
    return discover(provider, credentials, owner_stage=settings.LOCAL_STAGE,
                    verify_wb_finance=settings.STAGE_WB_FINANCE_ENABLED)


def create_key(owner_id, provider, label, credentials):
    access = _inspect(provider, credentials)
    key = StoreKey(
        owner_id=owner_id, provider=provider, label=label, identity=access.identity,
        capabilities=access.as_dict(), verified_at=timezone.now(),
    )
    key.sealed = _seal(key, credentials)
    with transaction.atomic():
        key.save()
        _record(key, "key_connected")
    return key


def refresh_key(owner_id, key_id, expected_revision, credentials=None):
    old = _key(owner_id, key_id)
    if old.revision != expected_revision:
        raise AccessDenied("changed_key", 409)
    access = _inspect(old.provider, _open(old) if credentials is None else credentials)
    with transaction.atomic():
        key = _key(owner_id, key_id, lock=True)
        if key.revision != expected_revision:
            raise AccessDenied("changed_key", 409)
        if access.identity != key.identity:
            raise AccessDenied("different_store", 409)
        changed = credentials is not None or key.capabilities != access.as_dict()
        if credentials is not None:
            key.sealed = _seal(key, credentials)
        if changed:
            key.revision += 1
            Consent.objects.filter(key=key).delete()
        key.capabilities = access.as_dict()
        key.verified_at = timezone.now()
        key.save()
        _record(key, "key_changed" if changed else "rights_checked")
    return key


def create_chat_connection(owner_id, label, expires_in=timedelta(hours=8)):
    token = secrets.token_urlsafe(32)
    connection = ChatConnection.objects.create(
        owner_id=owner_id, label=label, bearer_digest=_digest(token),
        expires_at=timezone.now() + expires_in,
    )
    return connection, token


def _digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def authenticate_chat(header):
    kind, _, token = header.partition(" ")
    if kind.lower() != "bearer" or not token.isascii() or not 30 <= len(token) <= 100:
        raise AccessDenied("login_required", 401)
    connection = ChatConnection.objects.filter(
        bearer_digest=_digest(token), active=True, expires_at__gt=timezone.now()
    ).first()
    if not connection or not connection.owner.is_active:
        raise AccessDenied("login_required", 401)
    return connection


@transaction.atomic
def set_consent(owner_id, key_id, connection_id, key_revision, consent_revision, enabled):
    # Lock the connection before the key, in the same order as dispatch.
    connection = _connection(owner_id, connection_id, lock=True)
    key = _key(owner_id, key_id, lock=True)
    if key.revision != key_revision:
        raise AccessDenied("changed_key", 409)
    consent = Consent.objects.filter(key=key, connection=connection).first()
    current_revision = consent.revision if consent else 0
    if current_revision != consent_revision:
        raise AccessDenied("changed_consent", 409)
    actions = key.capabilities.get("writes", []) if enabled else []
    if enabled and not actions:
        raise AccessDenied("unverified_write")
    if (consent.actions if consent else []) == actions:
        return enabled

    Consent.objects.update_or_create(
        key=key, connection=connection, defaults={
            "actions": actions, "key_revision": key.revision, "granted_at": timezone.now(),
            "revision": current_revision + 1,
        },
    )
    _record(key, "consent_granted" if enabled else "consent_revoked", connection, actions)
    return enabled


def effective_permissions(owner_id, key_id, connection_id):
    connection = _connection(owner_id, connection_id)
    key = _key(owner_id, key_id)
    consent = Consent.objects.filter(
        key=key, connection=connection, key_revision=key.revision
    ).first()
    return _effective(key, consent)


def list_chat_permissions(owner_id, connection_id):
    connection = _connection(owner_id, connection_id)
    keys = list(StoreKey.objects.filter(owner_id=owner_id).defer("sealed").order_by("provider", "label", "id")[:51])
    if len(keys) > 50:
        raise AccessDenied("too_many_keys", 409)
    consents = {
        consent.key_id: consent
        for consent in Consent.objects.filter(connection=connection, key_id__in=[key.id for key in keys])
    }
    results = []
    for key in keys:
        consent = consents.get(key.id)
        active = consent if consent and consent.key_revision == key.revision else None
        state = _effective(key, active)
        results.append({
            "provider": key.provider, "label": key.label,
            "read": state["read"],
            "write_capabilities": state["write_capabilities"],
            "write_state": state["write_state"],
            "consent_state": state["consent_state"],
            "edit": state["edit"],
        })
    return results


def _effective(key, consent):
    verified = key.capabilities.get("writes", [])
    permitted = [action for action in verified if consent and action in consent.actions]
    if not verified:
        consent_state = "not_applicable"
    elif not consent:
        consent_state = "not_granted"
    elif consent.actions:
        consent_state = "granted"
    else:
        consent_state = "revoked"
    return {
        "key_revision": key.revision,
        "consent_revision": consent.revision if consent else 0,
        "read": key.capabilities.get("reads", []),
        "write_capabilities": verified,
        "consent_state": consent_state,
        "edit": permitted,
        "write_state": key.capabilities.get("write_state", "unknown"),
    }


@contextmanager
def authorized_write(owner_id, connection_id, key_id, key_revision, consent_revision, operation):
    """Keep the key and grant locked across the adapter's dispatch boundary.

    The caller must enforce confirmation, campaign scope and money limits.
    """
    with transaction.atomic():
        connection = _connection(owner_id, connection_id, lock=True)
        if not connection.owner.is_active:
            raise AccessDenied("login_required", 401)
        key = _key(owner_id, key_id, lock=True)
        if key.revision != key_revision:
            raise AccessDenied("changed_key", 409)
        if WRITE_PROVIDER.get(operation) != key.provider:
            raise AccessDenied("unsupported_operation")
        if operation not in key.capabilities.get("writes", []):
            raise AccessDenied("unverified_write")
        consent = Consent.objects.filter(
            key=key, connection=connection, key_revision=key.revision
        ).first()
        if not consent or operation not in consent.actions:
            raise AccessDenied("consent_required")
        if consent.revision != consent_revision:
            raise AccessDenied("changed_consent", 409)
        yield key


def _locked_stage_identity(owner_id, identity_id):
    identity = StageIdentity.objects.select_for_update().filter(
        pk=identity_id, owner_id=owner_id, owner__is_active=True,
    ).first()
    if identity is None:
        raise AccessDenied("stage_link_required", 403)
    return identity


def _record_stage_scope(key, identity, action, actions=()):
    PermissionEvent.objects.create(
        owner_id=identity.owner_id, key_id=key.id, key_revision=key.revision,
        stage_identity_id=identity.pk, action=action, operations=list(actions),
    )


@transaction.atomic
def set_stage_store_scope(owner_id, identity_id, expected_revision, choices):
    identity = _locked_stage_identity(owner_id, identity_id)
    if identity.scope_revision != expected_revision:
        raise AccessDenied("changed_stage_scope", 409)
    keys = list(StoreKey.objects.select_for_update().filter(
        owner_id=owner_id, pk__in=choices,
    ).defer("sealed").order_by("pk"))
    if len(keys) != len(choices):
        raise AccessDenied("key_not_found", 404)

    revision = identity.scope_revision + 1
    desired = {}
    for key in keys:
        pick = choices[str(key.pk)]
        if key.revision != pick["revision"]:
            raise AccessDenied("changed_key", 409)
        actions = key.capabilities.get("writes", []) if pick["write"] else []
        if pick["write"] and not actions:
            raise AccessDenied("unverified_write")
        desired[key.pk] = StageStoreGrant(
            identity=identity, key=key, key_revision=key.revision, revision=revision, actions=actions,
        )

    prior = {grant.key_id: grant for grant in identity.store_grants.select_related("key").defer("key__sealed")}
    for key_id, grant in prior.items():
        if key_id not in desired:
            _record_stage_scope(grant.key, identity, "stage_scope_revoked")
    for key_id, grant in desired.items():
        old = prior.get(key_id)
        if not old or old.key_revision != grant.key_revision or old.actions != grant.actions:
            _record_stage_scope(grant.key, identity, "stage_scope_granted", grant.actions)
    identity.store_grants.all().delete()
    StageStoreGrant.objects.bulk_create(desired.values())
    identity.scope_revision = revision
    identity.save(update_fields=("scope_revision",))


@transaction.atomic
def revoke_stage_connection(owner_id, identity_id):
    identity = _locked_stage_identity(owner_id, identity_id)
    for grant in identity.store_grants.select_related("key").filter(key__owner_id=owner_id).defer("key__sealed"):
        _record_stage_scope(grant.key, identity, "stage_scope_revoked")
    identity.delete()


def _stage_store_grants(owner_id, identity_id):
    return StageStoreGrant.objects.filter(
        identity_id=identity_id, identity__owner_id=owner_id, identity__owner__is_active=True,
        identity__owner__customer_account__isnull=False, key__owner_id=owner_id,
    ).select_related("key")


def _stage_permission(grant):
    consent = grant if grant.actions and grant.key_revision == grant.key.revision else None
    return {"key_id": str(grant.key_id), "provider": grant.key.provider, "label": grant.key.label,
            **_effective(grant.key, consent)}


def list_stage_permissions(owner_id, identity_id):
    grants = list(_stage_store_grants(owner_id, identity_id).defer("key__sealed").order_by("key__provider", "key__label", "key_id")[:51])
    if len(grants) > 50:
        raise AccessDenied("too_many_keys", 409)
    return [_stage_permission(grant) for grant in grants]


def stage_effective_permissions(owner_id, identity_id, key_id):
    grant = _stage_store_grants(owner_id, identity_id).defer("key__sealed").filter(key_id=key_id).first()
    if grant is None:
        raise AccessDenied("key_not_found", 404)
    return _stage_permission(grant)


def stage_read_key(owner_id, identity_id, key_id, operation, *, revision=None):
    # Capture grant, owner, capability, revision and encrypted credentials in one
    # query. Rechecks exclude the blob and reject rotation during a provider call.
    grants = _stage_store_grants(owner_id, identity_id).filter(key_id=key_id)
    if revision is not None:
        grants = grants.defer("key__sealed")
    grant = grants.first()
    if grant is None:
        raise AccessDenied("key_not_found", 404)
    key = grant.key
    if READ_PROVIDER.get(operation) != key.provider or operation not in key.capabilities.get("reads", []):
        raise AccessDenied("unverified_read")
    if revision is not None and key.revision != revision:
        raise AccessDenied("changed_key", 409)
    return key
