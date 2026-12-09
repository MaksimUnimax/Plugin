"""Codex model-step transport. The Octoport native loop is the sole tool executor.

App-server is turn-oriented, so each native model step uses an ephemeral thread.
Dynamic tool requests are stopped at the protocol boundary, never executed here.
The next model step is built from the canonical native transcript (including
typed tool results). No token extraction or private inference API.
"""
import asyncio
import base64
import contextlib
import hashlib
import json
import re
from pathlib import Path
from starlette.responses import JSONResponse
from .codex_lab_metadata import overview, codex_quota_allows
from .codex_token_usage import from_event

LIMIT = 12 * 1024 * 1024
TEXT_LIMIT = 4 * 1024 * 1024
MODES = {"model"}
SAFE_ITEMS = {"userMessage", "agentMessage", "reasoning", "plan",
              "hookPrompt", "dynamicToolCall", "functionCallOutput"}
NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
MODEL = re.compile(r"[A-Za-z0-9_.:-]{1,100}")


class StepError(Exception):
    pass


def notify(broker, msg):
    queue = getattr(broker, "_native_step_events", None)
    if queue is None:
        return False
    method = msg.get("method")
    request = "id" in msg and method == "item/tool/call"
    if request or ("id" not in msg and method in {
        "item/started", "item/completed", "item/agentMessage/delta",
        "turn/completed", "thread/tokenUsage/updated", "error"
    }):
        try:
            queue.put_nowait(msg)
        except asyncio.QueueFull:
            broker._native_step_overflow = True
        return request
    return False


def check(body):
    required={"model","effort","system","items","input","tools"}
    if not isinstance(body,dict) or set(body)-required-{"mode"} or not required<=set(body):
        raise StepError("invalid_request")
    mode=body.get("mode","model")
    if mode not in MODES:raise StepError("invalid_request")
    model, effort, system, items, inputs, tools = (body[k] for k in ("model","effort","system","items","input","tools"))
    if (not isinstance(model,str) or not MODEL.fullmatch(model) or
        not isinstance(effort,str) or len(effort)>32 or
        not isinstance(system,str) or not isinstance(items,list) or
        not isinstance(inputs,list) or not inputs or len(inputs)>32 or
        not isinstance(tools,list) or len(tools)>256):
        raise StepError("invalid_request")
    if len(items)>4096:raise StepError("external_context_too_large")
    names=set()
    for tool in tools:
        if (not isinstance(tool,dict) or set(tool)!={"type","name","description","inputSchema"}
            or tool["type"]!="function" or not isinstance(tool["name"],str) or not NAME.fullmatch(tool["name"])
            or tool["name"] in names or not isinstance(tool["description"],str)
            or not isinstance(tool["inputSchema"],dict)):
            raise StepError("invalid_request")
        names.add(tool["name"])
    for item in items:
        if not isinstance(item,dict) or item.get("type") not in ("message","function_call","function_call_output"):
            raise StepError("invalid_request")
        if item["type"]=="message":
            if item.get("role") not in ("system","developer","user","assistant") or not isinstance(item.get("content"),list):
                raise StepError("invalid_request")
            if any(not isinstance(c,dict) or c.get("type") not in ("input_text","output_text") or not isinstance(c.get("text"),str) for c in item["content"]):
                raise StepError("external_content_unavailable")
        elif item["type"]=="function_call":
            if not isinstance(item.get("name"),str) or not NAME.fullmatch(item["name"]) or not isinstance(item.get("arguments"),str) or not isinstance(item.get("call_id"),str):
                raise StepError("invalid_request")
        elif not isinstance(item.get("call_id"),str) or not isinstance(item.get("output"),str):
            raise StepError("invalid_request")
    total_image_bytes=0
    for inp in inputs:
        if isinstance(inp,dict) and set(inp)=={"type","text"} and inp["type"]=="text" and isinstance(inp["text"],str):
            continue
        if mode=="model" and isinstance(inp,dict) and set(inp)=={"type","url"} and inp["type"]=="image":
            u=inp["url"]
            if not isinstance(u,str) or not re.match(r"^data:image/(png|jpeg);base64,",u):
                raise StepError("external_content_unavailable")
            try:raw=base64.b64decode(u.split(",",1)[1],validate=True)
            except (ValueError,TypeError):raise StepError("external_content_unavailable") from None
            if not raw or len(raw)>2*1024*1024:raise StepError("external_content_unavailable")
            if not (raw.startswith(b"\x89PNG\r\n\x1a\n") if u.startswith("data:image/png;") else raw.startswith(b"\xff\xd8\xff")):
                raise StepError("external_content_unavailable")
            total_image_bytes+=len(raw)
            continue
        raise StepError("external_content_unavailable")
    if total_image_bytes>6*1024*1024:raise StepError("external_content_unavailable")
    if mode=="compaction" and tools:raise StepError("invalid_request")
    text_body={**body,"input":[x for x in inputs if x["type"]=="text"]}
    if len(json.dumps(text_body,ensure_ascii=False).encode())>TEXT_LIMIT:
        raise StepError("external_context_too_large")
    return names


async def step(broker, body):
    names = check(body)
    if body.get("mode","model") != "model" or body["tools"] or any(x.get("type") != "text" for x in body["input"]):
        raise StepError("invalid_request")
    meta = await overview(broker)
    chosen = next((m for m in meta.get("models",[]) if m["id"]==body["model"]),None)
    if meta.get("state")!="connected":
        raise StepError("external_account_required")
    if not chosen or meta.get("catalogStatus")!="ok" or body["effort"] not in chosen.get("efforts",[]):
        raise StepError("external_model_unavailable")
    mode=body.get("mode","model")
    caps=meta.get("providerCapabilities") or {}
    if mode.startswith("web-") and caps.get("webSearch") is not True:
        raise StepError("external_capability_unavailable")
    if mode=="image" and caps.get("imageGeneration") is not True:
        raise StepError("external_capability_unavailable")
    if any(x.get("type")=="image" for x in body["input"]) and "image" not in chosen.get("modalities",[]):
        raise StepError("external_content_unavailable")
    async with broker.lock:
        await broker.ready()
        await broker.check_account()
        if broker.phase!="connected":
            raise StepError("external_account_required")
        quotas=await broker.call("account/rateLimits/read", {}, timeout=20)
        if not codex_quota_allows(quotas,model=body["model"]):
            raise StepError("external_limit_unavailable")
        thread_id = turn_id = None
        completed = False
        queue = asyncio.Queue(maxsize=8192)
        broker._native_step_events = queue
        broker._native_step_overflow = False
        usage=None
        try:
            directory=Path(broker.home)/"native-model-workspace"
            directory.mkdir(mode=0o700,exist_ok=True)
            web=mode.startswith("web-")
            image=mode=="image"
            instructions=body["system"]
            inputs=body["input"]
            allowed_items=SAFE_ITEMS | ({"webSearch"} if web else {"imageGeneration"} if image else set())
            start=await broker.call("thread/start",{
                "model":body["model"],"modelProvider":"openai",
                "ephemeral":True,"cwd":str(directory),"sandbox":"read-only",
                "approvalPolicy":"never","allowProviderModelFallback":False,
                "environments":[],
                "baseInstructions":instructions,
                "developerInstructions":("Используй только указанную встроенную возможность провайдера." if web or image else
                    "Используй только предоставленные типизированные инструменты. У тебя нет инструментов исполнения. Полномочия проверяет Sellrum."),
                "config":{"web_search":"live" if web else "disabled","features.image_generation":image},
                "dynamicTools":body["tools"]
            },timeout=25)
            thread_id=start.get("thread",{}).get("id")
            if not isinstance(thread_id,str) or not thread_id or start.get("model")!=body["model"] or start.get("modelProvider")!="openai":
                raise StepError("external_model_unavailable")
            if body["items"]:
                await broker.call("thread/inject_items",{"threadId":thread_id,"items":body["items"]},timeout=25)
            async def submit():
                nonlocal turn_id
                started=await broker.call("turn/start",{
                    "threadId":thread_id,"model":body["model"],"effort":body["effort"],
                    "approvalPolicy":"never","environments":[],
                    "sandboxPolicy":{"type":"readOnly","networkAccess":False},
                    "serviceTierForTurn":"default","input":inputs
                },timeout=25)
                turn_id=started.get("turn",{}).get("id")

            admission=asyncio.create_task(submit())
            try:
                await asyncio.shield(admission)
            except asyncio.CancelledError:
                # The start RPC may already have reached the provider. Keep its
                # receipt so finally can interrupt that precise turn.
                with contextlib.suppress(Exception):
                    await admission
                raise
            if not isinstance(turn_id,str) or not turn_id:
                raise StepError("external_response_unconfirmed")
            answers={}
            calls={}
            completed_items={}
            interrupted=False
            def observe(event):
                nonlocal usage
                usage=from_event(event,thread_id,turn_id,usage)
                if event.get("method")=="thread/tokenUsage/updated":
                    p=event.get("params") or {}
                    if p.get("threadId")==thread_id and p.get("turnId")==turn_id:
                        value=(p.get("tokenUsage") or {}).get("modelContextWindow")
                        if type(value) is int and 8192<=value<=100_000_000:
                            broker.model_context_windows[body["model"]]=value
            def item_seen(item,finished):
                if item.get("type") not in allowed_items:raise StepError("external_unapproved_tool")
                if finished:
                    if item.get("type")=="agentMessage" and isinstance(item.get("text"),str):
                        answers[item.get("id")]=(item.get("phase"),item["text"])
                    if item.get("type") in ("webSearch","imageGeneration"):
                        completed_items[item.get("id")]=item
            async with asyncio.timeout(105):
                while True:
                    event=await queue.get()
                    if broker._native_step_overflow or event is None:
                        raise StepError("external_response_unconfirmed")
                    p=event.get("params") or {}
                    if p.get("threadId")!=thread_id or p.get("turnId",turn_id)!=turn_id:
                        continue
                    method=event.get("method")
                    observe(event)
                    if method=="item/tool/call" and "id" in event:
                        name, cid, args = p.get("tool"),p.get("callId"),p.get("arguments")
                        if name not in names or p.get("namespace") is not None or not isinstance(cid,str) or not cid or not isinstance(args,dict):
                            raise StepError("external_unapproved_tool")
                        call={"id":cid,"name":name,"arguments":json.dumps(args,ensure_ascii=False,allow_nan=False)}
                        if cid in calls and calls[cid]!=call:
                            raise StepError("external_response_unconfirmed")
                        calls[cid]=call
                        if len(calls)>16:
                            raise StepError("external_response_unconfirmed")
                        if not interrupted:
                            # No tool result is fabricated. Codex is stopped, then
                            # the canonical native executor receives the real call.
                            await broker.call("turn/interrupt",{"threadId":thread_id,"turnId":turn_id},timeout=12)
                            interrupted=True
                    elif method in ("item/started","item/completed"):
                        item=p.get("item") or {}
                        item_seen(item,method=="item/completed")
                    elif method=="turn/completed":
                        turn=p.get("turn") or {}
                        if turn.get("id")!=turn_id:
                            continue
                        completed=True
                        for item in turn.get("items",[]):
                            item_seen(item,True)
                        if calls:
                            if not interrupted or turn.get("status")!="interrupted":
                                raise StepError("external_response_unconfirmed")
                            finish="tool-calls"
                        else:
                            if turn.get("status")!="completed":
                                raise StepError("external_response_failed")
                            finish="stop"
                        final=[v for phase,v in answers.values() if phase=="final_answer"]
                        text="\n\n".join(final or [v for _,v in answers.values()]).strip()
                        if finish=="stop" and not text and not image:
                            raise StepError("external_response_failed")
                        extra={}
                        # Late usage events may follow terminal notification.
                        deadline=asyncio.get_running_loop().time()+0.35
                        while not broker._native_step_overflow:
                            left=deadline-asyncio.get_running_loop().time()
                            if left<=0:break
                            try:late=await asyncio.wait_for(queue.get(),left)
                            except asyncio.TimeoutError:break
                            if late is None:break
                            observe(late)
                        return {"text":text,"calls":list(calls.values()),"finish":finish,"usage":usage,
                                "contextWindow":broker.model_context_windows.get(body["model"]),
                                "providerReceipt":hashlib.sha256((thread_id+":"+turn_id).encode()).hexdigest(),**extra}
        except StepError as exc:
            exc.usage = usage
            if thread_id and turn_id:
                exc.provider_receipt = hashlib.sha256((thread_id+":"+turn_id).encode()).hexdigest()
            raise
        finally:
            broker._native_step_events=None
            broker._metadata=None
            if thread_id and turn_id and not completed:
                with contextlib.suppress(Exception):
                    await broker.call("turn/interrupt",{"threadId":thread_id,"turnId":turn_id},timeout=8)
            if thread_id:
                with contextlib.suppress(Exception):
                    await broker.call("thread/unsubscribe",{"threadId":thread_id},timeout=8)
