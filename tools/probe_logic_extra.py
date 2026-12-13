"""Cross-check live script source bindings against independent Direct tool requests."""

from datetime import datetime, timedelta, time
from hashlib import sha256
import json
from zoneinfo import ZoneInfo
from asgiref.sync import sync_to_async


@sync_to_async
def change_private_quota(script_id, limit):
    from django.core.management import call_command
    from django.conf import settings
    from pathlib import Path
    from seller_plugin.models import PersonalScript

    assert Path(settings.DATABASES["default"]["NAME"]).parent.name.startswith(
        "sellrum-direct-mcp-"
    )
    owner = PersonalScript.objects.get(pk=script_id).owner_id
    call_command("set_workspace_quota", owner, limit)


async def extra(call, check, tick, sid, version, keys, file_id):
    async def once(key, **params):
        return (
            await call(
                "run_plugin_saved_calculation",
                script_id=sid,
                version=version,
                key_id=key,
                file_id=file_id,
                **params,
            )
        )["result"]

    async def refuse(operation, reason, **params):
        try:
            await call(operation, **params)
        except AssertionError as error:
            print("REFUSED", str(error))
            assert reason in str(error)
        else:
            raise AssertionError(operation + " expected " + reason)

    log = (await call("list_scheduled_calculations"))["schedules"]
    current = next(j for j in log if j["script_id"] == sid)
    direct, cursor = [], ""
    for _ in range(2):
        chunk = await call(
            "list_wb_campaigns", key_id=keys["wb"], limit=50, cursor=cursor
        )
        direct.extend(chunk["campaigns"])
        cursor = chunk["next_cursor"]
        if not cursor:
            break
    assert len({r["id"] for r in direct}) == len(direct)
    new = await call(
        "update_user_tool_draft",
        script_id=sid,
        source='result = {"stores":len(data["document"]), "rows":len(data["market"]["campaigns"]), "complete":data["complete"], "statuses":[r["status"] for r in data["market"]["campaigns"]]}',
    )
    version = new["version"]
    expected = {
        "rows": len(direct),
        "complete": not bool(cursor),
        "stores": len(keys),
        "statuses": [r["status"] for r in direct],
    }
    source = {"market_fields": ["status"]}
    result = await once(keys["wb"], data=source, max_pages=2)
    check(
        "API-02.PAGES",
        result == expected,
        rows=len(direct),
        complete=not bool(cursor),
        ordered_statuses_match=result["statuses"] == expected["statuses"],
    )
    current = await call(
        "read_scheduled_calculation", schedule_id=current["schedule_id"]
    )
    config = dict(
        script_id=sid,
        version=version,
        key_id=keys["wb"],
        file_id=file_id,
        interval_seconds=10,
        max_runs=1,
        inputs=source,
        max_pages=2,
        archive_result=True,
    )
    job = await call(
        "schedule_saved_calculation", expected_revision=current["revision"], **config
    )
    after = await tick(job)
    tick1 = after["runs"][0]
    assert tick1["status"] == "ok", tick1["status"]
    archive = await call("read_workspace_file", file_id=tick1["result_file_id"])
    original = json.loads(archive["content"])
    check(
        "CAP-03.ARCHIVE",
        original["result"] == expected
        and original["run_id"] == tick1["run_id"]
        and sha256(archive["content"].encode()).hexdigest()
        == tick1["result_file_sha256"]
        == archive["file"]["sha256"]
        and original["complete"] == expected["complete"]
        and original["file_id"] == file_id,
        bytes=archive["file"]["size"],
        checksum=tick1["result_file_sha256"],
        rows=original["result"]["rows"],
    )
    zone = "Asia/Almaty"
    yesterday = datetime.now(ZoneInfo(zone)).date() - timedelta(days=1)
    since = datetime.combine(yesterday, time.min, tzinfo=ZoneInfo(zone)).isoformat()
    to = datetime.combine(
        yesterday, time(23, 59, 59), tzinfo=ZoneInfo(zone)
    ).isoformat()
    fbs = await call(
        "read_ozon_fbs_postings",
        key_id=keys["ozon_seller"],
        since=since,
        to=to,
        limit=100,
        cursor="",
    )
    version = (
        await call(
            "update_user_tool_draft",
            script_id=sid,
            source='result = {"since":data["since"],"to":data["to"],"rows":len(data["market"]["postings"]),"complete":data["complete"]}',
        )
    )["version"]
    result = await once(keys["ozon_seller"], data={}, previous_day_zone=zone)
    check(
        "API-01.FBS",
        result
        == {
            "since": since,
            "to": to,
            "rows": len(fbs["postings"]),
            "complete": not bool(fbs["next_cursor"]),
        },
        same_period=(result["since"], result["to"]) == (since, to),
        rows=result["rows"],
    )
    await refuse(
        "run_plugin_saved_calculation",
        "conflicting_dates",
        script_id=sid,
        version=version,
        key_id=keys["ozon_seller"],
        data={"since": since, "to": to},
        previous_day_zone=zone,
    )
    await refuse(
        "run_plugin_saved_calculation",
        "invalid_timezone",
        script_id=sid,
        version=version,
        key_id=keys["ozon_seller"],
        data={},
        previous_day_zone="+05:00",
    )
    info = await call(
        "list_ozon_performance_campaigns", key_id=keys["ozon_performance"]
    )
    version = (
        await call(
            "update_user_tool_draft",
            script_id=sid,
            source='result = {"size":len(data["market"]["campaigns"]), "complete":data["complete"]}',
        )
    )["version"]
    calc = await once(keys["ozon_performance"], data={"market_fields": ["state"]})
    check(
        "API-03.PERFORMANCE",
        calc == {"size": len(info["campaigns"]), "complete": True},
        rows=calc["size"],
    )
    persisted = await call("read_user_tool", script_id=sid)
    version = (
        await call(
            "update_user_tool_draft",
            script_id=sid,
            source='result = {"source": data["document"], "attempt": data["sequence"]}',
        )
    )["version"]
    state = await call("read_scheduled_calculation", schedule_id=current["schedule_id"])
    job = await call(
        "schedule_saved_calculation",
        script_id=sid,
        version=version,
        file_id=file_id,
        expected_revision=state["revision"],
        interval_seconds=10,
        max_runs=1,
        archive_result=True,
    )
    quota = (await call("list_workspace_files"))["quota"]
    await change_private_quota(sid, quota["used_bytes"])
    try:
        held = await tick(job)
        snapshot = await call("read_user_tool", script_id=sid)
        listing = await call("list_workspace_files")
        history = await call("read_workspace_file", file_id=tick1["result_file_id"])
        check(
            "DATA-02.ATOMIC",
            held["runs"][0]["status"] == "quota_exceeded"
            and not held["runs"][0]["result_file_id"]
            and snapshot["last_run_at"] == persisted["last_run_at"]
            and snapshot["last_run_result"] == persisted["last_run_result"]
            and history["content"] == archive["content"]
            and listing["quota"]["used_bytes"] == quota["used_bytes"],
            status=held["runs"][0]["status"],
            prior_hash=history["file"]["sha256"],
        )
    finally:
        await change_private_quota(sid, quota["limit_bytes"])
    check(
        "C.NO-DUPLICATES",
        len({row["run_id"] for row in held["runs"]}) == len(held["runs"]) == 5,
        receipts=len(held["runs"]),
    )
