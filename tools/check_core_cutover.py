"""Rehearse the transition on a disposable snapshot of authorized Direct QA data."""
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import os
import secrets
import sqlite3
import tempfile
import uuid

import django


def snapshot(conn):
    # Django adds date and bool converters. Compare raw SQLite values everywhere.
    from django.db import connection
    if conn is connection.connection:
        name = conn.execute("PRAGMA database_list").fetchone()[2]
        with sqlite3.connect(Path(name).resolve().as_uri() + "?mode=ro", uri=True) as raw:
            return snapshot(raw)
    snapshots = {}
    for table in ("customeraccount", "stageidentity", "storekey", "stagestoregrant",
                  "personalscript", "scriptversion", "workspacefile", "workspacequota",
                  "scriptschedule", "scripttick"):
        table = "seller_plugin_" + table
        fields = [r[1] for r in conn.execute(f"pragma table_info({table})")
                  if r[1] not in ("engine", "operations")]
        assert fields
        rows = list(conn.execute(f"SELECT {','.join(fields)} FROM {table} ORDER BY id"))
        snapshots[table] = (len(rows), sha256(repr(rows).encode()).hexdigest())
    assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    assert not conn.execute("PRAGMA foreign_key_check").fetchall()
    return snapshots


def run(root):
    source = Path(os.environ["SELLRUM_SCOPE_TEST_DB"]).resolve(strict=True)
    target = root / "copy.sqlite3"
    with sqlite3.connect(source.as_uri() + "?mode=ro", uri=True) as db, sqlite3.connect(target) as copy:
        db.backup(copy)
    os.environ.update(PLUGIN_DB_PATH=str(target), DJANGO_SETTINGS_MODULE="seller_plugin.settings",
                      PLUGIN_DJANGO_SECRET=secrets.token_urlsafe(48), PLUGIN_ALLOWED_HOSTS="localhost",
                      PLUGIN_LOOPBACK_STAGE="1", PLUGIN_CHATGPT_LINK_ENABLED="0")
    django.setup()
    from django.core.management import call_command
    from django.db import connection
    from seller_plugin.models import ScriptSchedule, ScriptVersion, WorkspaceFile, CustomerAccount
    from sellrum_core import jobs, storage, versions
    from sellrum_core.context import Fault

    assert Path(connection.settings_dict["NAME"]).resolve() == target
    print(datetime.now(timezone.utc).isoformat(), uuid.uuid4(), flush=True)
    assert not connection.cursor().execute(
        "SELECT 1 FROM django_migrations WHERE app='seller_plugin' AND name LIKE '0017%'").fetchone()
    call_command("migrate", "seller_plugin", "0016", verbosity=0)
    before = snapshot(connection.connection)
    print("counts", {t.split('_')[-1]: x[0] for t,x in before.items()})
    assert before['seller_plugin_scriptschedule'][0] and before['seller_plugin_scriptversion'][0]
    call_command("migrate", verbosity=0)
    assert before == snapshot(connection.connection)
    assert not ScriptSchedule.objects.exclude(engine=1).exists()
    assert jobs.claim() is None
    for row in WorkspaceFile.objects.all():
        assert row.digest == sha256(bytes(row.content)).hexdigest() and row.size == len(row.content)
        if row.previous_digest:
            assert row.previous_digest == sha256(bytes(row.previous_content)).hexdigest()
    quotas = [storage.quota(x.owner_id) for x in CustomerAccount.objects.order_by("pk")]
    assert all(q["used_bytes"] <= q["limit_bytes"] for q in quotas)
    print("same fields, empty queue, checksums and quotas verified", len(quotas))
    reports = [jobs.describe(s, history=True) for s in ScriptSchedule.objects.all()]
    marked = sum(r.get("migration_required") is True and not r["active"] and not r["next_at"]
                 and r.get("engine") == 1 for r in reports)
    blocked = 0
    for code in ScriptVersion.objects.all():
        try:
            versions.require(code.script, code.number, [code.state])
        except Fault as e:
            assert e.code == "legacy_version"
            blocked += 1
    print("marked schedules", marked, "/", len(reports), "ineligible versions", blocked, "/", ScriptVersion.objects.count())
    call_command("migrate", "seller_plugin", "0016", verbosity=0)
    assert before == snapshot(connection.connection)
    call_command("migrate", verbosity=0)
    assert before == snapshot(connection.connection)
    assert quotas == [storage.quota(x.owner_id) for x in CustomerAccount.objects.order_by("pk")]
    print("round trip verified", len(before), "tables")
    assert marked == len(reports) and blocked == ScriptVersion.objects.count(), "legacy records not distinguished"
    old = ScriptVersion.objects.select_related("script").first()
    draft = old.script.versions.filter(state="draft").first()
    new = versions.save_draft(old.script.owner_id, old.script_id, old.source, draft.number if draft else 0)
    assert not new.checked_at and new.engine == 2
    with sqlite3.connect(root/"backup.sqlite3") as backup:
        connection.connection.backup(backup)
        post = snapshot(backup)
    try:
        call_command("migrate", "seller_plugin", "0016", verbosity=0)
    except RuntimeError as err:
        assert "new engine" in str(err)
    else:
        raise AssertionError("unsafe downgrade")
    assert post == snapshot(connection.connection)
    assert ScriptVersion.objects.get(pk=new.pk).engine == 2
    with sqlite3.connect(root/"backup.sqlite3") as backup, sqlite3.connect(root/"restored.sqlite3") as restored:
        backup.backup(restored)
        assert snapshot(restored) == post
        assert restored.execute("SELECT engine FROM seller_plugin_scriptversion WHERE id=?", (new.pk,)).fetchone() == (2,)
    print("rejected downgrade after new draft, verified restored copy")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="core-transfer-") as name:
        run(Path(name))
