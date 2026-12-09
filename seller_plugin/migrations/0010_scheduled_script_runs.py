import uuid

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("seller_plugin", "0009_stage_store_scope")]

    operations = [
        migrations.CreateModel(
            name="ScheduledScriptRun",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("version", models.PositiveIntegerField()),
                ("input_file_id", models.UUIDField()),
                ("input_revision", models.PositiveIntegerField()),
                ("scheduled_at", models.DateTimeField()),
                ("latest_start", models.DateTimeField()),
                ("status", models.CharField(choices=[
                    ("pending", "Pending"), ("running", "Running"), ("succeeded", "Succeeded"),
                    ("failed", "Failed"), ("cancelled", "Cancelled"),
                ], default="pending", max_length=9)),
                ("started_at", models.DateTimeField(null=True)),
                ("finished_at", models.DateTimeField(null=True)),
                ("error_code", models.CharField(blank=True, max_length=40)),
                ("result_file_id", models.UUIDField(null=True)),
                ("script", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE,
                                             related_name="scheduled_runs", to="seller_plugin.personalscript")),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(fields=("script", "scheduled_at"), name="unique_script_schedule_time"),
                    models.CheckConstraint(condition=models.Q(latest_start__gt=models.F("scheduled_at")),
                                           name="valid_script_schedule_window"),
                ],
                "indexes": [models.Index(fields=("status", "scheduled_at"), name="script_run_due_idx")],
            },
        ),
    ]
