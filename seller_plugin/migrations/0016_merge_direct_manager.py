"""Both Direct and P57 databases can advance without rewriting their migration histories."""
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("seller_plugin", "0015_script_sources_and_result_history"),
        ("seller_plugin", "0012_merge_manager_direct_oauth"),
    ]
    operations = []
