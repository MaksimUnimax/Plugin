from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("seller_plugin", "0010_scheduled_script_runs")]

    operations = [
        migrations.AlterField("scheduledscriptrun", "input_file_id", models.UUIDField(null=True)),
        migrations.AlterField("scheduledscriptrun", "input_revision", models.PositiveIntegerField(null=True)),
        migrations.AddField("scheduledscriptrun", "ozon_source", models.JSONField(null=True)),
        migrations.AddConstraint(
            "scheduledscriptrun",
            models.CheckConstraint(
                condition=(
                    models.Q(ozon_source__isnull=True, input_file_id__isnull=False, input_revision__isnull=False)
                    | models.Q(ozon_source__isnull=False, input_file_id__isnull=True, input_revision__isnull=True)
                ),
                name="one_script_schedule_input",
            ),
        ),
    ]
