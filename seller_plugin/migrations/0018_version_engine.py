"""Preserve old sources without reinterpreting their inputs as protocol 2."""
from django.db import migrations, models


def protect_new_data(apps, schema_editor):
    alias = schema_editor.connection.alias
    for model in ("ScriptVersion", "ScriptSchedule"):
        records = apps.get_model("seller_plugin", model).objects.using(alias)
        if records.exclude(engine=1).exists():
            raise RuntimeError("Preserve and reconcile new engine data before downgrade.")
    ticks = apps.get_model("seller_plugin", "ScriptTick").objects.using(alias)
    if ticks.exclude(operations=[]).exists():
        raise RuntimeError("Preserve new engine receipts before downgrade.")


class Migration(migrations.Migration):
    dependencies = [("seller_plugin", "0017_workspace_engine")]
    operations = [
        migrations.AddField(model_name="scriptversion", name="engine",
                            field=models.PositiveSmallIntegerField(default=1)),
        migrations.RunPython(migrations.RunPython.noop, protect_new_data),
    ]
