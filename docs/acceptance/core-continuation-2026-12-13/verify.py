"""Verify the accompanying sanitized QA receipts. No provider or database access."""
from collections import defaultdict
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
from statistics import median

ROOT = Path(__file__).parent
CANDIDATE = "58fc9dc94b31d08b87c07ed385793a5d1a2c4155"
PLAN_HASH = "beb16f2a2f7e477f85a2b5fbdce1e4d600ec1a909b8a5b85492dbde42494023c"


def read(name):
    return (ROOT / name).read_text()


def trace(name, server):
    log, backend = read(name), read(server)
    assert "receipt verified " in log
    hashes = set(re.findall(r"^wire (\w+)$", log, re.M))
    assert hashes == {"6b1b53bc6e3b278fc61cbf756c574045cd7085deb5b021a780835b3ff51274f9"}
    calls = re.findall(r"^request=(\w+) action=\w+ status=ok$", backend, re.M)
    assert len(set(calls)) == len(calls)
    seen = re.findall(r"^(?:receipt verified |MCP store permissions \d+ request )(\w+)$", log, re.M)
    values, widths = defaultdict(list), {}
    for line in log.splitlines():
        if line.startswith("RETURN "):
            _, tool, receipt, data = line.split(" ", 3)
            assert receipt in calls
            seen.append(receipt)
            values[tool].append(json.loads(data))
        if line.startswith("BATCH "):
            _, size, data = line.split(" ", 2)
            batch = json.loads(data)
            assert len(batch) == len({row["id"] for row in batch}) == int(size)
            assert all(row["id"] in calls for row in batch)
            seen.extend(row["id"] for row in batch)
            widths[int(size)] = [row["ms"] for row in batch]
    assert len(set(seen)) == len(seen) and set(seen) <= set(calls)
    implicit = set(calls) - set(seen)
    assert len(implicit) == 2 * log.count("MCP schema check 38")
    assert all(f"request={i} action=list status=ok" in backend for i in implicit)
    print(name, "successful calls", len(calls), "matched by ID", len(seen), "implicit lists", len(implicit))
    return values, widths


def check():
    assert __debug__
    assert hashlib.sha256((ROOT/"plan.json").read_bytes()).hexdigest() == PLAN_HASH
    plan = json.loads(read("plan.json"))
    assert plan["candidate"] == CANDIDATE and len(plan["cases"]) == 59
    assert sum(map(len, plan["cases"].values())) == 98
    results = json.loads(read("results.json"))
    assert results["candidate"] == CANDIDATE and results["plan_sha256"] == PLAN_HASH
    assert set(results["results"]) == {i for cases in plan["cases"].values() for i in cases}
    for row in results["results"].values():
        assert row["candidate"] == CANDIDATE
        if row["status"] == "PASS":
            path = row["evidence"]["path"]
            assert row["run_id"] in read(path)
            assert row["observed_at"] == read(path).split()[0]
            assert hashlib.sha256((ROOT/path).read_bytes()).hexdigest() == row["evidence"]["sha256"]
        else:
            assert row["reason"].strip()
        for item in row.get("additional_evidence",[]):
            assert hashlib.sha256((ROOT/item["path"]).read_bytes()).hexdigest() == item["sha256"]
    for name in ("quota.log","quota-repeat.log"):
        assert CANDIDATE in read(name)
        for word in ("RACE 1 committed 7 refused", "OVER quota_exceeded 413", "VERIFIED 26 200000000"):
            assert word in read(name)
    assert "RACE 8 committed 0 refused" in read("mutation.log") and "AssertionError" in read("mutation.log")
    assert "round trip verified 10 tables" in read("cutover.log")
    assert "rejected downgrade after new draft, verified restored copy" in read("cutover.log")
    assert "marked schedules 1 / 1 ineligible versions 2 / 2" in read("cutover.log")
    assert "seven state-changing GETs excluded" in read("catalog.log")
    values, widths = trace("live.log", "transport.log")
    assert values["get_workspace_overview"][0]["storage"] == values["get_storage_usage"][0]
    assert values["get_storage_usage"][0]["limit_bytes"] == 200000000
    assert [row["sandbox.used"] for row in values["get_usage_summary"]] == [0,1]
    assert sorted(widths) == [1,2,4,8]
    for width, durations in widths.items():
        print(width, "requests, median and maximum ms", round(median(durations),2), max(durations))
    status = values["get_store_capabilities"][-1]
    assert (status["count"],status["matching_reads"],status["observed_successes"],status["observed_denials"]) == (307,167,4,1)
    run = values["run_plugin_calculation"][0]
    assert run["result"] == {"count":2,"matches":True}
    checks = values["get_marketplace_api_reference"]
    assert checks[0]["methods.0.last_check"]["http_status"] == 403
    assert checks[1]["methods.0.last_check"]["call_id"] == run["calls.1.call_id"]
    assert "GET /api/advert/v3/adverts call=" + run["calls.0.call_id"] in read("transport.log")
    assert "POST /api/advert/v2/budget call=" + run["calls.1.call_id"] in read("transport.log")
    assert "market=wb call=" + checks[0]["methods.0.last_check"]["call_id"] + " status=403" in read("transport.log")
    assert read("live.log").count("invalid_parameters.") == 2 and "method_not_supported." in read("live.log")
    assert all(f"cabinet {lang} observations matched 7" in read("live.log") for lang in ("ru", "kk"))
    a,b = values["read_scheduled_calculation"]
    assert [a["attempts"], b["attempts"]] == [1,2] and not b["active"] and b["remaining"] == 0
    assert b["runs.1.run_id"] == a["runs.0.run_id"] != b["runs.0.run_id"]
    assert read("live.log").count("WORKERS_STOPPED 2") == 2
    assert len({a["runs.0.calls.0.call_id"],b["runs.0.calls.0.call_id"],
                values["schedule_saved_calculation"][0]["preview_calls.0.call_id"]}) == 3
    for job,doc in zip([b,a], values["read_workspace_file"]):
        assert job["runs.0.status"] == "ok" and doc["next_offset"] is None
        assert job["runs.0.result_file_sha256"] == doc["file.sha256"]
        assert job["runs.0.calls.0.call_id"] in read("transport.log")
        assert datetime.fromisoformat(job["runs.0.started_at"]) >= datetime.fromisoformat(job["runs.0.planned_at"])
    last = values["read_user_tool"][0]["last_run_result"]
    assert last["next"] == 2 and last["last"] == 1
    revoked, _ = trace("revoked.log","revoke-transport.log")
    assert "key_not_found operations 0 enabled False" in read("revoked.log")
    assert read("revoke-transport.log").count("provider=wb ") == 1
    assert revoked["read_marketplace"][0]["http_status"] == 200
    change, _ = trace("change.log", "change-transport.log")
    assert [v["files"] for v in change["get_workspace_overview"]] == [1,1,2]
    preview = change["preview_user_tool"][0]
    assert preview["files"] == []
    once = change["run_plugin_calculation"][0]
    saved = change["run_plugin_saved_calculation"][0]
    executed, restored = change["read_user_tool"]
    assert preview["result"] == once["result"] == saved["result"] == executed["last_run_result"]
    assert once["result"]["previous_version"] == 1
    assert once["files.0.sha256"] == saved["files.0.sha256"]
    old, interim, new = change["read_scheduled_calculation"]
    assert [v["revision"] for v in (old, interim, new)] == [1,2,3]
    assert [v["runs.0.version"] for v in (old, new)] == [1,2]
    assert all(v["runs.0.status"] == "ok" and v["attempts"] == 1 for v in (old, new))
    assert executed["active_version"] == executed["last_run_version"] == 2
    assert executed["backup_version"] == 1
    assert restored["draft_version"] == change["restore_user_tool_version"][0]["version"] == 3
    assert restored["active_version"] == restored["last_run_version"] == 2
    attempts = [preview["calls.0.call_id"], once["calls.0.call_id"],
                saved["calls.0.call_id"], new["runs.0.calls.0.call_id"]]
    assert len(set(attempts)) == 4
    assert all("provider=ozon_seller op=/v1/roles call="+i in read("change-transport.log") for i in attempts)
    assert "provider=wb op=GET /api/advert/v1/config call="+old["runs.0.calls.0.call_id"] in read("change-transport.log")
    assert "marked schedules 0 / 1 ineligible versions 0 / 2" in read("before.log")
    assert CANDIDATE in read("mixed.log") and "mixed account sums match" in read("mixed.log")
    assert "extra byte refused 413, all digests, revisions and second account unchanged" in read("mixed.log")
    slots, _ = trace("slots.log", "slots-transport.log")
    assert "slot_taken." in read("slots.log") and "less than or equal to 2" in read("slots.log")
    assert "changed_file." in read("slots.log") and "preview_user_tool: rejected." in read("slots.log")
    assert [v["occupied_slots"] for v in slots["get_workspace_overview"]] == [[1,2],[1,2]]
    for v in slots["read_user_tool"]:
        assert v["active_version"] == v["last_run_version"] == 1 and v["draft_version"] == 2
    for tool, ref, rev in (("create","initial-tech.json",1),("update","plan.json",2),
                           ("read","plan.json",2),("restore","initial-tech.json",3)):
        file = slots[tool+"_workspace_file"][0]
        raw = (ROOT/ref).read_bytes()
        assert file["file.revision"] == rev and file["file.size"] == len(raw)
        assert file["file.sha256"] == hashlib.sha256(raw).hexdigest()
    assert slots["search_workspace_files"][0]["files.0.sha256"] == PLAN_HASH
    assert slots["export_workspace_data"][0]["files.0.sha256"] == PLAN_HASH
    runs = slots["run_plugin_saved_calculation"]
    assert slots["run_plugin_calculation"][0] == runs[0]
    for run, ref in zip(runs, ["plan.json","initial-tech.json"]):
        groups = json.loads(read(ref))["cases"]
        assert run == {"result":{"groups":len(groups), "checks":sum(map(len, groups.values()))},
                       "calls":[], "files":[]}
    first, _ = trace("dep.log","dep-transport.log")
    parts, _ = trace("parts.log","parts-transport.log")
    a, match, b, empty = first["run_plugin_calculation"]
    assert "too_large." in read("dep.log")
    assert match["result"] == {"chosen":True,"complete":True,"prices":True}
    repeat, check, chunks, *matches = parts["run_plugin_calculation"]
    for row in (a, b, repeat, empty):
        assert row["result.pages"] == 7 and row["result.proper"]
        assert row["result.nonempty"] == (row is not empty)
    assert check["result"] == {"chosen":True,"complete":True}
    assert chunks["result.chunks"] == len(matches) == 5
    for i, row in enumerate(matches,1):
        assert row["result"] == {"prices":True,"complete":True,"part":i}
    for source, trace_data, expected in (
        ("dep-transport.log",first,"s"+"ssssssspp"*2+"sssssss"),
        ("parts-transport.log",parts,"s"+"sssssssp"+"ppppp"),
    ):
        backend = read(source)
        sequence = re.findall(r"^provider=ozon_seller op=/v[45]/product/info/(stocks|prices) call=(\w+)$",backend,re.M)
        assert "".join(item[0] for item,_ in sequence) == expected
        assert len({item[1] for item in sequence}) == len(sequence)
        for row in trace_data["read_marketplace"]:
            assert row["http_status"] == 200 and row["call_id"] in backend
        for row in trace_data["run_plugin_calculation"]:
            if "calls.0.call_id" in row:
                assert "stocks call=" + row["calls.0.call_id"] in backend
    logs = "\n".join(p.read_text() for p in ROOT.glob("*transport.log"))
    requests = re.findall(r"^request=(\w+) action=\w+ status=ok$", logs, re.M)
    assert len(set(requests)) == len(requests) == 136
    assert len(re.findall(r"^provider=",logs,re.M)) == 59
    print("verified")


if __name__ == "__main__":
    check()
