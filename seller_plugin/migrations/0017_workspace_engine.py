"""An existing job can never enter the new queue by accident."""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("seller_plugin", "0016_merge_direct_manager")]
    operations = [
        migrations.AddField(model_name="scriptschedule", name="engine",
                            field=models.PositiveSmallIntegerField(default=1)),
        migrations.AddField(model_name="scripttick", name="operations", field=models.JSONField(default=list)),
    ]
