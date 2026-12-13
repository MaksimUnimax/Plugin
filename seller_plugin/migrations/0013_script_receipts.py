from django.db import migrations, models
import django.db.models.deletion


def attach_existing(apps, schema_editor):
    tick = apps.get_model("seller_plugin", "ScriptTick")
    schedule = apps.get_model("seller_plugin", "ScriptSchedule")
    db = schema_editor.connection.alias
    ids = schedule.objects.using(db).filter(pk=models.OuterRef("schedule_id")).values("script_id")[:1]
    tick.objects.using(db).update(script_id=models.Subquery(ids))


def ensure_reversible(apps, schema_editor):
    tick = apps.get_model("seller_plugin", "ScriptTick")
    if tick.objects.using(schema_editor.connection.alias).filter(schedule__isnull=True).exists():
        raise RuntimeError("Detached receipts exist. Preserve them before reverting the schema.")


class Migration(migrations.Migration):
    dependencies = [("seller_plugin", "0012_unified_workspace")]
    operations = [
        migrations.AddField(
            model_name="scripttick",
            name="script",
            field=models.ForeignKey(
                to="seller_plugin.personalscript",
                related_name="ticks",
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
            ),
        ),
        migrations.RunPython(attach_existing, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="scripttick",
            name="script",
            field=models.ForeignKey(
                to="seller_plugin.personalscript",
                related_name="ticks",
                on_delete=django.db.models.deletion.CASCADE,
            ),
        ),
        migrations.AlterField(
            model_name="scripttick",
            name="schedule",
            field=models.ForeignKey(
                to="seller_plugin.scriptschedule", null=True, on_delete=django.db.models.deletion.SET_NULL
            ),
        ),
        migrations.RunPython(migrations.RunPython.noop, ensure_reversible),
    ]
