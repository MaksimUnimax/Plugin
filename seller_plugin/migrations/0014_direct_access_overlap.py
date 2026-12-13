from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("seller_plugin", "0013_script_receipts")]
    operations = [
        migrations.CreateModel(
            name="DirectAccessOverlap",
            fields=[
                ("checksum", models.CharField(max_length=64, primary_key=True, editable=False, serialize=False)),
                ("expires_at", models.DateTimeField(db_index=True)),
                ("identity", models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE, to="seller_plugin.stageidentity"
                )),
            ],
        )
    ]
