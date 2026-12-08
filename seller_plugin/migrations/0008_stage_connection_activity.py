from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("seller_plugin", "0007_workspace"),
    ]

    operations = [
        migrations.AddField(
            model_name="stageidentity",
            name="last_mcp_call_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
