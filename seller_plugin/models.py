"""Persistent account, credential version and consent records."""

from uuid import uuid4

from django.conf import settings
from django.db import models


class Provider(models.TextChoices):
    OZON_SELLER = "ozon_seller", "Ozon Seller"
    OZON_PERFORMANCE = "ozon_performance", "Ozon Performance"
    WB = "wb", "Wildberries"


class StoreKey(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    provider = models.CharField(max_length=20, choices=Provider.choices)
    label = models.CharField(max_length=90)
    identity = models.CharField(max_length=128, blank=True)
    sealed = models.BinaryField(editable=False)
    revision = models.PositiveIntegerField(default=1)
    capabilities = models.JSONField(default=dict)
    verified_at = models.DateTimeField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)


class ChatConnection(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    label = models.CharField(max_length=90)
    bearer_digest = models.CharField(max_length=64, unique=True, editable=False)
    expires_at = models.DateTimeField()
    active = models.BooleanField(default=True)


class Consent(models.Model):
    key = models.ForeignKey(StoreKey, on_delete=models.CASCADE)
    connection = models.ForeignKey(ChatConnection, on_delete=models.CASCADE)
    key_revision = models.PositiveIntegerField()
    revision = models.PositiveIntegerField(default=1)
    actions = models.JSONField(default=list)
    granted_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("key", "connection"), name="one_consent_per_key_and_chat"),
        ]


class PermissionEvent(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    key_id = models.UUIDField()
    connection_id = models.UUIDField(null=True)
    key_revision = models.PositiveIntegerField()
    action = models.CharField(max_length=32)
    operations = models.JSONField(default=list)
    at = models.DateTimeField(auto_now_add=True)
