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
    owner = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    issuer = models.URLField(max_length=255)
    subject = models.CharField(max_length=255)
    linked_at = models.DateTimeField(auto_now_add=True)
    last_mcp_call_at = models.DateTimeField(null=True, blank=True)
    scope_revision = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("issuer", "subject"), name="unique_stage_oidc_identity"),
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


class WorkspaceQuota(models.Model):
    owner = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    limit_bytes = models.PositiveBigIntegerField()


class WorkspaceFile(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    name = models.CharField(max_length=255)
    content = models.BinaryField()
    size = models.PositiveBigIntegerField()
    digest = models.CharField(max_length=64)
    text_indexed = models.BooleanField(default=False)
    previous_content = models.BinaryField(null=True)
    previous_size = models.PositiveBigIntegerField(default=0)
    previous_digest = models.CharField(max_length=64, blank=True)
    revision = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("owner", "name"), name="unique_workspace_filename"),
        ]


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



class DailyOzonSchedule(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    script = models.ForeignKey(PersonalScript, on_delete=models.CASCADE, related_name="daily_ozon_schedules")
    version = models.PositiveIntegerField()
    ozon_source = models.JSONField()
    first_at = models.DateTimeField()
    next_at = models.DateTimeField()
    window = models.DurationField()
    skipped = models.PositiveIntegerField(default=0)
    stopped_at = models.DateTimeField(null=True)
    error_code = models.CharField(max_length=64, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("script", "first_at"), name="unique_daily_ozon_start"),
        ]
        indexes = [models.Index(fields=("stopped_at", "next_at"), name="daily_ozon_due_idx")]


class ScheduledScriptRun(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        RUNNING = "running", "Running"
        SUCCEEDED = "succeeded", "Succeeded"
        FAILED = "failed", "Failed"
        CANCELLED = "cancelled", "Cancelled"

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    script = models.ForeignKey(PersonalScript, on_delete=models.CASCADE, related_name="scheduled_runs")
    daily_schedule = models.ForeignKey(DailyOzonSchedule, on_delete=models.SET_NULL, null=True, related_name="runs")
    version = models.PositiveIntegerField()
    input_file_id = models.UUIDField(null=True)
    input_revision = models.PositiveIntegerField(null=True)
    ozon_source = models.JSONField(null=True)
    scheduled_at = models.DateTimeField()
    latest_start = models.DateTimeField()
    status = models.CharField(max_length=9, choices=Status.choices, default=Status.PENDING)
    started_at = models.DateTimeField(null=True)
    finished_at = models.DateTimeField(null=True)
    error_code = models.CharField(max_length=40, blank=True)
    result_file_id = models.UUIDField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("script", "scheduled_at"), name="unique_script_schedule_time"),
            models.CheckConstraint(
                condition=(
                    Q(ozon_source__isnull=True, input_file_id__isnull=False, input_revision__isnull=False)
                    | Q(ozon_source__isnull=False, input_file_id__isnull=True, input_revision__isnull=True)
                ),
                name="one_script_schedule_input",
            ),
            models.CheckConstraint(
                condition=Q(latest_start__gt=models.F("scheduled_at")), name="valid_script_schedule_window",
            ),
        ]
        indexes = [models.Index(fields=("status", "scheduled_at"), name="script_run_due_idx")]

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
