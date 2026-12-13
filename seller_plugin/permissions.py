"""Connection ownership, key binding and revocation."""

from datetime import timedelta
import base64
import hashlib
import json
import os
import secrets

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.db import transaction
from django.utils import timezone

from .manager_funnel import record_verified_shop
from sellrum_core.gateway import discover
from .models import ChatConnection, PermissionEvent, StageIdentity, StageStoreGrant, StoreKey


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


def _inspect(owner_id, provider, credentials):
    return discover(provider, credentials, owner_id=owner_id)


def create_key(owner_id, provider, label, credentials):
    access = _inspect(owner_id, provider, credentials)
    key = StoreKey(
        owner_id=owner_id, provider=provider, label=label, identity=access.identity,
        capabilities=access.as_dict(), verified_at=timezone.now(),
    )
    key.sealed = _seal(key, credentials)
    with transaction.atomic():
        key.save()
        _record(key, "key_connected")
        transaction.on_commit(lambda: record_verified_shop(key))
    return key


def refresh_key(owner_id, key_id, expected_revision, credentials=None):
    old = _key(owner_id, key_id)
    if old.revision != expected_revision:
        raise AccessDenied("changed_key", 409)
    access = _inspect(owner_id, old.provider, _open(old) if credentials is None else credentials)
    with transaction.atomic():
        key = _key(owner_id, key_id, lock=True)
        if key.revision != expected_revision:
            raise AccessDenied("changed_key", 409)
        if access.identity != key.identity:
            raise AccessDenied("different_store", 409)
        if credentials is not None:
            key.sealed = _seal(key, credentials)
            key.revision += 1
        key.capabilities = access.as_dict()
        key.verified_at = timezone.now()
        key.save()
        _record(key, "key_changed" if credentials is not None else "connection_checked")
        transaction.on_commit(lambda: record_verified_shop(key))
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


def describe_key(key):
    from sellrum_core.gateway import ORIGINS
    return {"provider": key.provider, "label": key.label, "key_revision": key.revision,
            "authority": "marketplace_key", "services": sorted(ORIGINS.get(key.provider, {}))}


def effective_permissions(owner_id, key_id, connection_id):
    _connection(owner_id, connection_id)
    return describe_key(_key(owner_id, key_id))


def list_chat_permissions(owner_id, connection_id):
    _connection(owner_id, connection_id)
    keys = list(StoreKey.objects.filter(owner_id=owner_id).defer("sealed").order_by("provider", "label", "id")[:51])
    if len(keys) > 50:
        raise AccessDenied("too_many_keys", 409)
    return [describe_key(key) for key in keys]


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
        desired[key.pk] = StageStoreGrant(
            identity=identity, key=key, key_revision=key.revision, revision=revision,
        )

    prior = {grant.key_id: grant for grant in identity.store_grants.select_related("key").defer("key__sealed")}
    for key_id, grant in prior.items():
        if key_id not in desired:
            _record_stage_scope(grant.key, identity, "stage_scope_revoked")
    for key_id, grant in desired.items():
        old = prior.get(key_id)
        if not old or old.key_revision != grant.key_revision:
            _record_stage_scope(grant.key, identity, "stage_scope_granted")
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


def describe_grant(grant):
    return dict(describe_key(grant.key), key_id=str(grant.key_id),
                current=grant.key_revision == grant.key.revision)


def list_stage_permissions(owner_id, identity_id):
    grants = list(_stage_store_grants(owner_id, identity_id).defer("key__sealed").order_by("key__provider", "key__label", "key_id")[:51])
    if len(grants) > 50:
        raise AccessDenied("too_many_keys", 409)
    return [describe_grant(grant) for grant in grants]


def stage_effective_permissions(owner_id, identity_id, key_id):
    grant = _stage_store_grants(owner_id, identity_id).defer("key__sealed").filter(key_id=key_id).first()
    if grant is None:
        raise AccessDenied("key_not_found", 404)
    return describe_grant(grant)
