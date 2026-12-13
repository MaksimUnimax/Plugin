import django.db.models.deletion
from django.db import migrations, models


def guard_downgrade(apps, schema_editor):
    rows = apps.get_model("seller_plugin", "MarketReadObservation")
    if rows.objects.using(schema_editor.connection.alias).exists():
        raise RuntimeError("Preserve new engine observations before downgrade.")
    from importlib import import_module
    import_module("seller_plugin.migrations.0018_version_engine").protect_new_data(apps, schema_editor)


class Migration(migrations.Migration):

    dependencies = [
        ('seller_plugin', '0018_version_engine'),
    ]

    operations = [
        migrations.CreateModel(
            name='MarketReadObservation',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('key_revision', models.PositiveIntegerField()),
                ('operation', models.CharField(max_length=400)),
                ('http_status', models.PositiveSmallIntegerField()),
                ('call_id', models.UUIDField()),
                ('observed_at', models.DateTimeField()),
                ('key', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to='seller_plugin.storekey')),
            ],
            options={
                'constraints': [models.UniqueConstraint(fields=('key', 'operation'), name='one_market_read_observation')],
            },
        ),
        migrations.RunPython(migrations.RunPython.noop, guard_downgrade),
    ]
