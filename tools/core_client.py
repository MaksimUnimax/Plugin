"""Private QA transport. Requests arrive from the test client on stdin only."""
import asyncio
import json
import sys
from time import perf_counter


def resolve(value, state):
    if isinstance(value, dict):
        return {key:resolve(item, state) for key,item in value.items()}
    if isinstance(value, list):
        return [resolve(item, state) for item in value]
    if not isinstance(value, str) or not value.startswith("$"):
        return value
    obj = state
    for part in value[1:].split("."):
        obj = obj[int(part)] if isinstance(obj, list) else obj[part]
    return obj


async def serve(session, connections, state):
    for grant in connections:
        state[grant["provider"]] = grant["key_id"]
    print("READY", flush=True)
    while True:
        line = await asyncio.to_thread(sys.stdin.readline)
        if not line:
            return False
        command = json.loads(line)
        if command.get("disconnect"):
            state["wait"] = int(command["disconnect"])
            return True
        if command.get("finish"):
            return False
        name = command["tool"]
        args = resolve(command.get("args", {}), state)
        if "parallel" in command:
            width = command["parallel"]
            assert name == "run_plugin_calculation" and width in {1, 2, 4, 8}
            async def measure():
                start = perf_counter()
                response = await session.call_tool(name, args)
                elapsed = round(1000*(perf_counter() - start), 2)
                if response.isError:
                    return {"ms": elapsed, "error": response.content[0].text[:140]}
                data = response.structuredContent
                assert data["result"] == args["data"] and not data["files"] and not data["calls"]
                return {"ms": elapsed, "id": data["request_id"]}
            results = await asyncio.gather(*(measure() for _ in range(width)))
            print("BATCH", width, json.dumps(results), flush=True)
            assert len({v.get("id") for v in results if "id" in v}) == width
            continue
        response = await session.call_tool(name, args)
        if response.isError:
            print("REFUSED", name, response.content[0].text[:160], flush=True)
            continue
        data = response.structuredContent
        state[command.get("as", "last")] = data
        shown = {path:resolve("$item."+path, {"item":data}) for path in command.get("show", [])}
        print("RETURN", name, data.get("request_id"), json.dumps(shown,ensure_ascii=False), flush=True)


def offline(seconds):
    import os
    from pathlib import Path
    import subprocess
    import time
    from django.conf import settings
    from seller_plugin.models import ScriptSchedule
    assert 1 <= seconds <= 90
    assert Path(settings.DATABASES["default"]["NAME"]).resolve() == Path(os.environ["PLUGIN_DB_PATH"]).resolve()
    assert not ScriptSchedule.objects.filter(enabled=True).exclude(remaining=0).exclude(engine=2).exists()
    assert not os.getenv("SELLRUM_TELEGRAM_TOKEN")
    from seller_plugin.models import EventSubscription
    assert not EventSubscription.objects.exists()
    print("SESSION_CLOSED", seconds, flush=True)
    workers = []
    try:
        worker_count = int(os.environ.get("SELLRUM_TEST_WORKERS", "1"))
        assert worker_count in (1, 2)
        for _ in range(worker_count):
            workers.append(subprocess.Popen(
                [sys.executable, "-m", "django", "run_sellrum_jobs"], stdin=subprocess.DEVNULL))
        time.sleep(seconds)
        if any(worker.poll() is not None for worker in workers):
            raise RuntimeError("scheduler exited")
    finally:
        for worker in workers:
            worker.terminate()
        for worker in workers:
            worker.wait(timeout=10)
    print("WORKERS_STOPPED", len(workers), flush=True)
