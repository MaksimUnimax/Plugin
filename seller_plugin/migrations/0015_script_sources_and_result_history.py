import django.db.models.deletion
from django.db import migrations, models


def count_retained_attempts(apps, schema_editor):
    schedule = apps.get_model("seller_plugin", "ScriptSchedule")
    tick = apps.get_model("seller_plugin", "ScriptTick")
    db = schema_editor.connection.alias
    for job in schedule.objects.using(db).iterator():
        retained = (
            tick.objects.using(db)
            .filter(schedule_id=job.pk, revision=job.revision)
            .count()
        )
        if retained > job.attempts:
            schedule.objects.using(db).filter(pk=job.pk).update(attempts=retained)


class Migration(migrations.Migration):
    dependencies = [
        ("seller_plugin", "0014_direct_access_overlap"),
    ]

    operations = [
        migrations.AddField(
            model_name="scriptschedule",
            name="archive_result",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="scriptschedule",
            name="max_pages",
            field=models.PositiveSmallIntegerField(default=1),
        ),
        migrations.AddField(
            model_name="scriptschedule",
            name="previous_day_zone",
            field=models.CharField(blank=True, default="", max_length=64),
        ),
        migrations.AddField(
            model_name="scripttick",
            name="result_file",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to="seller_plugin.workspacefile",
            ),
        ),
        migrations.AddField(
            model_name="scripttick",
            name="result_file_sha256",
            field=models.CharField(blank=True, max_length=64),
        ),
        migrations.RunPython(count_retained_attempts, migrations.RunPython.noop),
    ]
