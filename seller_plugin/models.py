"""Persistent account, credential version and consent records."""

from uuid import uuid4

from django.conf import settings
from django.db import models
from django.db.models import F, Q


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
    stage_identity_id = models.PositiveBigIntegerField(null=True, blank=True)
    key_revision = models.PositiveIntegerField()
    action = models.CharField(max_length=32)
    operations = models.JSONField(default=list)
    at = models.DateTimeField(auto_now_add=True)


class CustomerAccount(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    email = models.EmailField(max_length=150, unique=True)
    owner = models.OneToOneField(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.CASCADE,
        related_name="customer_account",
    )
    created_at = models.DateTimeField(auto_now_add=True)


class StageIdentity(models.Model):
    workspace_enabled = models.BooleanField(default=False)

    class Channel(models.TextChoices):
        STAGE = "stage"
        DIRECT = "direct"

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="mcp_identities")
    channel = models.CharField(max_length=6, choices=Channel.choices, default=Channel.STAGE)
    issuer = models.URLField(max_length=255)
    subject = models.CharField(max_length=255)
    linked_at = models.DateTimeField(auto_now_add=True)
    last_mcp_call_at = models.DateTimeField(null=True, blank=True)
    scope_revision = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("issuer", "subject"), name="unique_stage_oidc_identity"),
            models.UniqueConstraint(fields=("owner",), condition=Q(channel="stage"), name="one_stage_identity_per_owner"),
        ]


class StageStoreGrant(models.Model):
    identity = models.ForeignKey(StageIdentity, on_delete=models.CASCADE, related_name="store_grants")
    key = models.ForeignKey(StoreKey, on_delete=models.CASCADE)
    key_revision = models.PositiveIntegerField()
    revision = models.PositiveIntegerField()
    actions = models.JSONField(default=list)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("identity", "key"), name="unique_stage_store_grant"),
        ]


class DirectOAuthSelection(models.Model):
    workspace_enabled = models.BooleanField(default=False)
    code_digest = models.CharField(max_length=64, primary_key=True)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    client_id = models.CharField(max_length=100)
    resource = models.CharField(max_length=512)
    expires_at = models.DateTimeField(db_index=True)
    stores = models.JSONField(default=dict)


class DirectMCPReceipt(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    client_id = models.CharField(max_length=100)
    resource = models.CharField(max_length=512)
    token_family = models.UUIDField()
    request_id = models.UUIDField()
    called_at = models.DateTimeField()

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=("owner", "resource", "token_family"), name="unique_direct_mcp_receipt",
        )]


class WorkspaceQuota(models.Model):
    owner = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    limit_bytes = models.PositiveBigIntegerField()


class WorkspaceFile(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    name = models.CharField(max_length=255)
    size = models.PositiveBigIntegerField()
    digest = models.CharField(max_length=64)
    text_indexed = models.BooleanField(default=False)
    previous_text_indexed = models.BooleanField(default=False)
    previous_size = models.PositiveBigIntegerField(default=0)
    previous_digest = models.CharField(max_length=64, blank=True)
    revision = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("owner", "name"), name="unique_workspace_filename"),
        ]


class WorkspaceBlock(models.Model):
    """Bytes of one version, addressed only through its owner-scoped file."""
    file = models.ForeignKey(WorkspaceFile, on_delete=models.CASCADE)
    digest = models.CharField(max_length=64)
    offset = models.PositiveBigIntegerField()
    data = models.BinaryField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("file", "digest", "offset"), name="unique_workspace_block"),
        ]


class WorkspaceExport(models.Model):
    """Short-lived server-side selection. No file contents or bearer credentials."""
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    identity = models.ForeignKey(StageIdentity, on_delete=models.CASCADE)
    revisions = models.JSONField()
    expires = models.DateTimeField(db_index=True)


class PersonalScript(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    slot = models.PositiveSmallIntegerField()
    label = models.CharField(max_length=80)
    version_counter = models.PositiveIntegerField(default=0)
    last_run_version = models.PositiveIntegerField(null=True)
    last_run_result = models.JSONField(null=True)
    last_run_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("owner", "slot"), name="unique_personal_script_slot"),
            models.CheckConstraint(condition=Q(slot__in=(1, 2)), name="personal_script_slot_range"),
        ]


class ScriptVersion(models.Model):
    class State(models.TextChoices):
        DRAFT = "draft", "Draft"
        ACTIVE = "active", "Active"
        BACKUP = "backup", "Backup"

    script = models.ForeignKey(PersonalScript, on_delete=models.CASCADE, related_name="versions")
    number = models.PositiveIntegerField()
    state = models.CharField(max_length=6, choices=State.choices)
    source = models.TextField()
    preview_result = models.JSONField(null=True)
    checked_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("script", "number"), name="unique_script_version_number"),
            models.UniqueConstraint(fields=("script", "state"), name="unique_script_version_state"),
        ]


class AccountRequestLimit(models.Model):
    bucket = models.CharField(primary_key=True, max_length=64)
    expires_at = models.DateTimeField(db_index=True)
    count = models.PositiveIntegerField(default=1)


class Plan(models.Model):
    code = models.SlugField(max_length=40, unique=True)
    name_ru = models.CharField(max_length=90)
    name_kk = models.CharField(max_length=90)
    price_kzt = models.DecimalField(max_digits=12, decimal_places=2)
    period_days = models.PositiveSmallIntegerField()
    listed = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(price_kzt__gte=0), name="plan_price_nonnegative"),
            models.CheckConstraint(condition=Q(period_days__gte=1), name="plan_period_positive"),
        ]


class Subscription(models.Model):
    owner = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    plan = models.ForeignKey(Plan, on_delete=models.PROTECT)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(ends_at__gt=F("starts_at")), name="subscription_ordered"),
        ]


class Checkout(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    plan = models.ForeignKey(Plan, on_delete=models.PROTECT)
    invoice_number = models.CharField(max_length=6, unique=True)
    amount_kzt = models.DecimalField(max_digits=12, decimal_places=2)
    period_days = models.PositiveSmallIntegerField()
    checkout_url = models.URLField(max_length=1024, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    declined_at = models.DateTimeField(null=True, blank=True)
    transaction_id = models.CharField(max_length=80, unique=True, null=True, blank=True)


# Retain the schema of installed databases (migration 0012). These records
# do not register or execute any additional tools in the disk service.
class ScriptSchedule(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    identity = models.ForeignKey(StageIdentity, on_delete=models.CASCADE)
    script = models.OneToOneField(PersonalScript, on_delete=models.CASCADE)
    version = models.PositiveIntegerField()
    seconds = models.PositiveIntegerField()
    remaining = models.PositiveIntegerField(null=True)
    next_at = models.DateTimeField(db_index=True)
    inputs = models.JSONField()
    revision = models.PositiveIntegerField(default=1)
    enabled = models.BooleanField(default=True)
    notify = models.BooleanField(default=False)
    file = models.ForeignKey(WorkspaceFile, null=True, on_delete=models.CASCADE)
    store = models.ForeignKey(StoreKey, null=True, on_delete=models.CASCADE)
    store_revision = models.PositiveIntegerField(null=True)
    state = models.JSONField(null=True)
    attempts = models.PositiveIntegerField(default=0)


class ScriptTick(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    schedule = models.ForeignKey(ScriptSchedule, on_delete=models.CASCADE)
    revision = models.PositiveIntegerField()
    planned_at = models.DateTimeField()
    started_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True)
    version = models.PositiveIntegerField()
    status = models.CharField(max_length=64, default="running")
    delivery = models.CharField(max_length=32, default="none")
    result_hash = models.CharField(max_length=64, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("schedule","revision","planned_at"),
                                               name="one_tick_per_schedule_period")]


class EventSubscription(models.Model):
    id = models.CharField(primary_key=True, max_length=64)
    identity = models.ForeignKey(StageIdentity, on_delete=models.CASCADE)
    arguments = models.JSONField()
    encrypted = models.BinaryField()
    expires = models.DateTimeField()
    verified_at = models.DateTimeField()


class EventDelivery(models.Model):
    subscription = models.ForeignKey(EventSubscription, on_delete=models.CASCADE)
    tick = models.ForeignKey(ScriptTick, on_delete=models.CASCADE)
    attempts = models.PositiveSmallIntegerField(default=0)
    due_at = models.DateTimeField(null=True, db_index=True)
    status = models.CharField(max_length=30, default="pending")

    class Meta:
        constraints = [models.UniqueConstraint(fields=("subscription","tick"), name="one_webhook_per_tick")]


class TelegramBinding(models.Model):
    owner = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    digest = models.CharField(max_length=64, blank=True)
    expires = models.DateTimeField(null=True)
    destination = models.BigIntegerField(null=True, unique=True)
    generation = models.UUIDField(default=uuid4)


class TelegramNotice(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    identity = models.ForeignKey(StageIdentity, on_delete=models.CASCADE)
    generation = models.UUIDField()
    request_key = models.UUIDField()
    digest = models.CharField(max_length=64)
    status = models.CharField(max_length=32)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("identity","request_key"),name="one_notice_per_request")]
