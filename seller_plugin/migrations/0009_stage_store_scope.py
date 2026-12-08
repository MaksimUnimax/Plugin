import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("seller_plugin", "0008_stage_connection_activity"),
    ]

    operations = [
        migrations.AddField(
            model_name="stageidentity",
            name="scope_revision",
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="permissionevent",
            name="stage_identity_id",
            field=models.PositiveBigIntegerField(blank=True, null=True),
        ),
        migrations.CreateModel(
            name="StageStoreGrant",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("key_revision", models.PositiveIntegerField()),
                ("revision", models.PositiveIntegerField()),
                ("actions", models.JSONField(default=list)),
                ("identity", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE,
                                                related_name="store_grants", to="seller_plugin.stageidentity")),
                ("key", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to="seller_plugin.storekey")),
            ],
            options={
                "constraints": [models.UniqueConstraint(fields=("identity", "key"), name="unique_stage_store_grant")],
            },
        ),
    ]
