"""Private QA transport. Requests arrive from the test client on stdin only."""
import asyncio
import json
import sys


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
        response = await session.call_tool(name, resolve(command.get("args", {}), state))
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
    assert not ScriptSchedule.objects.filter(enabled=True).exclude(engine=2).exists()
    print("SESSION_CLOSED", seconds, flush=True)
    worker = subprocess.Popen([sys.executable, "-m", "django", "run_sellrum_jobs"], stdin=subprocess.DEVNULL)
    try:
        time.sleep(seconds)
        if worker.poll() is not None:
            raise RuntimeError("scheduler exited")
    finally:
        worker.terminate()
        worker.wait(timeout=10)
    print("WORKER_STOPPED",flush=True)
