"""Real, read-only marketplace flows through an isolated Direct QA server and the Starlark worker."""

import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys
import time
from datetime import datetime
from uuid import uuid4


async def exercise_logic(session, tools, grants):
    checks = []

    def check(name, passed, **details):
        print(
            "CHECK",
            name,
            "PASS" if passed else "FAIL",
            json.dumps(details, ensure_ascii=False),
        )
        if not passed:
            checks.append(name)

    async def call(name, /, **kwargs):
        reply = await session.call_tool(name, kwargs)
        if reply.isError:
            raise AssertionError(name + " " + reply.content[0].text[:120])
        result = reply.structuredContent
        print("OK", name, result["request_id"])
        return result

    async def tick(job):
        deadline = datetime.fromisoformat(job["next_at"]).timestamp()
        await asyncio.sleep(max(0, deadline - time.time()) + 0.2)
        worker = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "django", "run_sellrum_jobs", "--once"
        )
        assert await worker.wait() == 0
        status = await call(
            "read_scheduled_calculation", schedule_id=job["schedule_id"]
        )
        print("TICK", status["runs"][0])
        return status

    keys = {g["provider"]: g["key_id"] for g in grants}
    missing = [
        t.name
        for t in tools
        if not all(
            type(getattr(t.annotations, attr, None)) is bool
            for attr in ("readOnlyHint", "destructiveHint", "openWorldHint")
        )
    ]
    check("PUBLISH-01.CATALOG", not missing, total=len(tools), missing=missing)
    quota = (await call("list_workspace_files"))["quota"]
    raw = Path("docs/TZ-PLUGIN-MVP-001.md").read_text().split("## 2. Границы")[0]
    label = "Песочница-" + uuid4().hex
    filename = label + ".md"
    record = await call("create_workspace_file", name=filename, content=raw)
    doc = record["file"]
    check(
        "DATA-02.BYTES",
        record["quota"]["used_bytes"] - quota["used_bytes"] == len(raw.encode())
        and doc["sha256"] == hashlib.sha256(raw.encode()).hexdigest(),
        bytes=len(raw.encode()),
    )
    search = await call("search_workspace_files", query=label.lower())
    search2 = await call(
        "search_workspace_files", query="ПРОГРАММИРУЕМОЕ РАБОЧЕЕ ПРОСТРАНСТВО"
    )
    kkfile = next(
        line
        for line in Path("seller_plugin/direct_oauth.py").read_text().splitlines()
        if "Дүкен" in line or "дүкен" in line
    )
    kk = await call("create_workspace_file", name=label + "-kk.txt", content=kkfile)
    search3 = await call("search_workspace_files", query="ДҮКЕН")
    hits = [
        any(row["id"] == target for row in result["files"])
        for target, result in [
            (doc["id"], search),
            (doc["id"], search2),
            (kk["file"]["id"], search3),
        ]
    ]
    check("DATA-01.SEARCH", all(hits), name_ru_text_ru_text_kk=hits)
    listing = (await call("list_plugin_scripts"))["scripts"]
    free = [s for s in (1, 2) if s not in {x["slot"] for x in listing}]
    assert free, "No free slot in QA snapshot"
    own = await call("create_custom_tool", label=label, slot=free[0])
    sid = own["id"]
    draft = await call(
        "update_user_tool_draft",
        script_id=sid,
        source='result = {"attempt": data["sequence"], "size": len(data["document"])}',
    )
    payload = json.dumps({g["provider"]: g["read"] for g in grants}, ensure_ascii=False)
    update = await call(
        "update_workspace_file",
        file_id=doc["id"],
        revision=doc["revision"],
        content=payload,
    )
    job = await call(
        "schedule_saved_calculation",
        script_id=sid,
        version=draft["version"],
        file_id=doc["id"],
        interval_seconds=10,
        max_runs=2,
    )
    restore = await call(
        "restore_workspace_file", file_id=doc["id"], revision=update["file"]["revision"]
    )
    assert restore["file"]["sha256"] == doc["sha256"]
    first = await tick(job)
    restored = await call(
        "restore_workspace_file",
        file_id=doc["id"],
        revision=restore["file"]["revision"],
    )
    assert restored["file"]["sha256"] == hashlib.sha256(payload.encode()).hexdigest()
    assert (await call("read_workspace_file", file_id=doc["id"]))["content"] == payload
    second = await tick(first)
    final = await call("read_user_tool", script_id=sid)
    check(
        "C.ATTEMPTS",
        first["attempts"] == 1
        and first["runs"][0]["status"] == "invalid_document"
        and second["attempts"] == 2
        and not second["active"]
        and len(second["runs"]) == 2
        and final["last_run_result"] == {"attempt": 2, "size": len(grants)},
        statuses=[r["status"] for r in second["runs"]],
        attempts=[first["attempts"], second["attempts"]],
        actual=final["last_run_result"],
        remaining=second["remaining"],
    )
    if os.getenv("SELLRUM_LOGIC_PROBE") == "attempts":
        assert not checks, checks
        return
    job = await call(
        "schedule_saved_calculation",
        script_id=sid,
        version=draft["version"],
        expected_revision=second["revision"],
        file_id=doc["id"],
        interval_seconds=3600,
    )
    market = 'result = {"size": len(data["market"]["campaigns"]), "complete": data["complete"]}'
    newer = await call("update_user_tool_draft", script_id=sid, source=market)
    before = await call("read_scheduled_calculation", schedule_id=job["schedule_id"])
    control = await call("list_wb_campaigns", key_id=keys["wb"], limit=50, cursor="")
    expected = {
        "size": len(control["campaigns"]),
        "complete": not bool(control.get("next_cursor")),
    }
    manual = await call(
        "run_plugin_saved_calculation",
        script_id=sid,
        version=newer["version"],
        data={
            "market": {"campaigns": control["campaigns"]},
            "complete": expected["complete"],
        },
    )
    after = await call("read_scheduled_calculation", schedule_id=job["schedule_id"])
    check(
        "C.VERSION",
        before["active"] and not after["active"] and manual["result"] == expected,
        before=before["active"],
        after=after["active"],
        old=after["version"],
        new=newer["version"],
    )
    try:
        wb = await call(
            "schedule_saved_calculation",
            script_id=sid,
            version=newer["version"],
            expected_revision=after["revision"],
            key_id=keys["wb"],
            interval_seconds=10,
            max_runs=1,
            inputs={"market_fields": ["status"]},
        )
    except AssertionError as error:
        check("API-01.WB", False, error=str(error))
    else:
        status = await tick(wb)
        observed = (await call("read_user_tool", script_id=sid))["last_run_result"]
        check(
            "API-01.WB",
            status["runs"][0]["status"] == "ok" and observed == expected,
            actual=observed,
            manual=expected,
        )
    if os.getenv("SELLRUM_LOGIC_PROBE") == "full":
        from probe_logic_extra import extra

        await extra(call, check, tick, sid, newer["version"], keys, doc["id"])
    if checks:
        raise AssertionError("failed checks: " + ", ".join(checks))
