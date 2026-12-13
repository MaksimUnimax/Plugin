"""Run with PYTHONPATH=. from candidate. Read only the QA donor, write only a temporary clone."""
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import json
import os
import secrets
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4

import django


def size_json(field):
    if field is None:
        return 0
    return len(json.dumps(json.loads(field), ensure_ascii=False, separators=(",",":")).encode())


def measure(path, owner):
    # Independent byte check against the two physical BLOB columns, not the size ledger.
    sums = dict(files=0, previous=0, code=0, preview=0, result=0, schedules=0, state=0)
    files = {}
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
        for pk, data, prev, rev, h, h_prev in db.execute(
            "select id,content,previous_content,revision,digest,previous_digest from seller_plugin_workspacefile where owner_id=?", (owner,)
        ):
            assert sha256(data).hexdigest() == h
            if prev is not None:
                assert sha256(prev).hexdigest() == h_prev
            sums["files"] += len(data)
            sums["previous"] += len(prev or b"")
            files[pk] = (rev, h, h_prev)
        for source, preview in db.execute(
            "select source,preview_result from seller_plugin_scriptversion v join seller_plugin_personalscript s on s.id=v.script_id where s.owner_id=?", (owner,)
        ):
            sums["code"] += len(source.encode())
            sums["preview"] += size_json(preview)
        for result, in db.execute("select last_run_result from seller_plugin_personalscript where owner_id=?", (owner,)):
            sums["result"] += size_json(result)
        for inputs, state in db.execute(
            "select j.inputs,j.state from seller_plugin_scriptschedule j join seller_plugin_personalscript s on s.id=j.script_id where s.owner_id=?", (owner,)
        ):
            sums["schedules"] += size_json(inputs)
            sums["state"] += size_json(state)
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    return sums, files


def check(temp):
    src = Path(os.environ["SELLRUM_SCOPE_TEST_DB"]).resolve(strict=True)
    target = temp / "qa.sqlite3"
    with sqlite3.connect(src.as_uri()+"?mode=ro",uri=True) as donor, sqlite3.connect(target) as copy:
        donor.backup(copy)
    os.environ.update(PLUGIN_DB_PATH=str(target), DJANGO_SETTINGS_MODULE="seller_plugin.settings",
                      PLUGIN_DJANGO_SECRET=secrets.token_urlsafe(48), PLUGIN_ALLOWED_HOSTS="localhost",
                      PLUGIN_LOOPBACK_STAGE="1", PLUGIN_CHATGPT_LINK_ENABLED="0")
    django.setup()
    from django.db import connection
    from django.core.management import call_command
    from sellrum_core import storage, versions
    from seller_plugin.models import CustomerAccount, ScriptSchedule
    assert target == Path(connection.settings_dict["NAME"]).resolve()
    print(datetime.now(timezone.utc).isoformat(), uuid4(), subprocess.check_output(
        ["git","rev-parse","HEAD"], text=True).strip(), flush=True)
    call_command("migrate", verbosity=0)
    task = ScriptSchedule.objects.get().script
    owner = task.owner_id
    other = CustomerAccount.objects.exclude(owner_id=owner).get().owner_id

    def audit(pk):
        sums, files = measure(target,pk)
        ledger = storage.quota(pk)
        assert ledger["limit_bytes"] == 200000000
        assert sum(sums.values()) == ledger["used_bytes"]
        assert ledger["remaining_bytes"] == 200000000 - ledger["used_bytes"]
        return sums, files

    orig = audit(owner)
    other_before = audit(other)
    old = task.versions.get(state="active")
    versions.save_draft(owner,task.pk,old.source,0)
    data = subprocess.check_output(["git","archive","HEAD"])
    row, created = storage.create_file(owner,"quota-"+uuid4().hex+".part",data[:4096])
    assert created
    row = storage.update_file(owner,row.pk,1,data[4096:12288])
    assert row.revision == 2
    mixed, hashes = audit(owner)
    assert mixed["code"] == orig[0]["code"] + len(old.source.encode())
    assert mixed["previous"] == orig[0]["previous"] + 4096
    assert mixed["files"] == orig[0]["files"] + 8192
    assert mixed["schedules"] and mixed["result"]
    print("mixed account sums match, populated fields", sorted(k for k,v in mixed.items() if v))
    left = 200000000 - sum(mixed.values())
    while left:
        block = data[:min(8000000, left)]
        assert storage.create_file(owner, uuid4().hex+".part",block)[1]
        left -= len(block)
    before = audit(owner)
    assert sum(before[0].values()) == 200000000
    try:
        storage.create_file(owner,uuid4().hex+".part",data[:1])
    except storage.WorkspaceProblem as e:
        assert e.code == "quota_exceeded" and e.status == 413
    else:
        raise AssertionError("overflow accepted")
    assert before == audit(owner) and other_before == audit(other)
    assert all(before[1][k] == v for k,v in hashes.items())
    print("mixed limit 200000000, extra byte refused 413, all digests, revisions and second account unchanged")


with TemporaryDirectory(prefix="mixed-quota-") as root:
    check(Path(root))
