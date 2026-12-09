"""Isolated Codex token-source adapter for Sellrum.
No generic RPC, tools, web, image, audio or marketplace access.
"""
import asyncio
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path

from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from .codex_auth_lab import Broker, RpcError, HEADERS
from .codex_lab_metadata import overview, codex_quota_allows
from .codex_native_transport import step, StepError
from .codex_token_usage import normalize

HOME = os.environ.get("SELLRUM_CODEX_STATE", "/var/lib/sellrum-manager-codex")
if HOME not in ("/var/lib/sellrum-manager-codex", "/var/lib/sellrum-manager-codex-qa"):
    raise RuntimeError("Invalid Sellrum Codex state directory")
METHODS = frozenset({
    "initialize", "initialized", "account/read", "account/login/start",
    "account/login/cancel", "account/logout", "model/list", "account/rateLimits/read",
    "modelProvider/capabilities/read", "thread/start", "turn/start",
    "turn/interrupt", "thread/unsubscribe", "thread/inject_items",
})


class GuestBroker(Broker):
    def __init__(self, command=None, home=HOME):
        super().__init__(command=command, home=home)
        self.preview_percent = None
        self.preview_model = None

    async def send(self, msg):
        method = msg.get("method")
        if method not in METHODS:
            raise RpcError("Guest agent RPC denied")
        p = msg.get("params") or {}
        if method == "thread/start":
            if (p.get("ephemeral") is not True or p.get("sandbox") != "read-only"
                    or p.get("approvalPolicy") != "never" or p.get("environments") != []
                    or p.get("allowProviderModelFallback") is not False
                    or p.get("dynamicTools") != []
                    or p.get("config") != {"web_search":"disabled","features.image_generation":False}):
                raise RpcError("Guest agent capability denied")
        if method == "thread/inject_items":
            rows=p.get("items")
            if not isinstance(rows,list) or len(rows)>24:
                raise RpcError("Guest history denied")
            for row in rows:
                if (not isinstance(row,dict) or set(row)!={"type","role","content"}
                    or row["type"]!="message" or row["role"] not in ("user","assistant")
                    or not isinstance(row["content"],list) or len(row["content"])!=1):
                    raise RpcError("Guest history denied")
                content=row["content"][0]
                if (not isinstance(content,dict) or set(content)!={"type","text"}
                    or content["type"]!=("input_text" if row["role"]=="user" else "output_text")
                    or not isinstance(content["text"],str)):
                    raise RpcError("Guest history denied")
        if method == "turn/start":
            if (p.get("approvalPolicy") != "never" or p.get("environments") != []
                    or p.get("sandboxPolicy") != {"type":"readOnly","networkAccess":False}
                    or p.get("serviceTierForTurn") != "default"
                    or p.get("outputSchema") is not None
                    or any(x.get("type")!="text" for x in p.get("input",[]))):
                raise RpcError("Guest agent turn denied")
        return await super().send(msg)

    async def call(self, method, params=None, timeout=20):
        value = await super().call(method, params, timeout)
        if method == "account/rateLimits/read" and self.preview_percent is not None:
            # The same authoritative quota admission as the personal route.
            if not codex_quota_allows(value,maximum=self.preview_percent,model=self.preview_model):
                raise StepError("external_limit_unavailable")
        return value


async def connected_step(request,broker,body):
    """Cancel the official turn when the private HTTP client disconnects."""
    task=asyncio.create_task(step(broker,body))
    async def watch():
        while not await request.is_disconnected():
            await asyncio.sleep(.2)
    watcher=asyncio.create_task(watch())
    try:
        done,_=await asyncio.wait((task,watcher),return_when=asyncio.FIRST_COMPLETED)
        if task in done:return task.result()
        task.cancel()
        await asyncio.gather(task,return_exceptions=True)
        raise StepError("guest_cancelled")
    finally:
        if not task.done():task.cancel()
        watcher.cancel()
        await asyncio.gather(task,watcher,return_exceptions=True)

def create_app(broker=None):
    b = broker or GuestBroker()
    control = asyncio.Lock()

    @asynccontextmanager
    async def lifespan(app):
        yield
        await b.close()

    def reply(value, status=200):
        return JSONResponse(value, status_code=status, headers=HEADERS)

    async def handle(req):
        if req.headers.get("x-sellrum-internal") != "sellrum-manager-control-v1":
            return reply({"error":"forbidden"},403)
        action = req.path_params["action"]
        if req.method == "GET":
            if action not in ("status","overview"):
                return reply({"error":"method_not_allowed"},405)
        elif action not in ("start","cancel","logout","complete"):
            return reply({"error":"method_not_allowed"},405)
        async with control:
            try:
                if action != "complete":
                    if req.method == "POST" and await req.body() not in (b"", b"{}"):
                        return reply({"error":"invalid_request"},400)
                    data = await overview(b) if action=="overview" else await getattr(b,action)()
                    # Only this private endpoint returns the device code to the admin proxy.
                    return reply(data)
                if os.environ.get("SELLRUM_CODEX_GENERATION_ALLOWED") != "1":
                    return reply({"error":"subscription_generation_not_authorized"},403)
                raw = bytearray()
                async for chunk in req.stream():
                    raw.extend(chunk)
                    if len(raw)>160000:
                        return reply({"error":"invalid_request"},413)
                p=json.loads(raw)
                if isinstance(p,dict):p.setdefault("purpose","diagnostic")
                if (not isinstance(p,dict) or set(p)!={"model","effort","system","history","text","maxProviderPercent","purpose"}
                    or p["purpose"] not in ("diagnostic","sales-draft")
                    or not isinstance(p["model"],str) or not isinstance(p["effort"],str)
                    or not isinstance(p["system"],str) or not 0<len(p["system"].encode())<=48000
                    or not isinstance(p["text"],str) or not 0<len(p["text"].encode())<=(8192 if p["purpose"]=="diagnostic" else 36000)
                    or not isinstance(p["history"],list) or len(p["history"])>24
                    or type(p["maxProviderPercent"]) is not int or not 1<=p["maxProviderPercent"]<=100):
                    return reply({"error":"invalid_request"},400)
                items=[]
                total=0
                for row in p["history"]:
                    if (not isinstance(row,dict) or set(row)!={"role","text"} or row["role"] not in ("user","assistant")
                        or not isinstance(row["text"],str)):
                        return reply({"error":"invalid_request"},400)
                    total+=len(row["text"].encode())
                    if total>16000:return reply({"error":"invalid_request"},400)
                    items.append({"type":"message","role":row["role"],
                                  "content":[{"type":"input_text" if row["role"]=="user" else "output_text","text":row["text"]}]})
                b.preview_percent=p["maxProviderPercent"]
                b.preview_model=p["model"]
                try:
                    body={"mode":"model","model":p["model"],"effort":p["effort"],
                          "system":p["system"],"items":items,"tools":[],
                          "input":[{"type":"text","text":p["text"]}]}
                    result=await connected_step(req,b,body)
                    usage=normalize(result.get("usage"))
                    text=result.get("text")
                    if result.get("finish")!="stop" or result.get("calls") or not isinstance(text,str) or not text.strip() or len(text.encode())>16000:
                        return reply({"error":"external_response_unconfirmed","usage":usage},409)
                    return reply({"answer":text,"model":p["model"],"effort":p["effort"],
                                  "usage":usage,"providerReceipt":result.get("providerReceipt")})
                finally:
                    b.preview_percent=None
                    b.preview_model=None
            except StepError as e:
                error=str(e)
                allowed={"external_limit_unavailable","external_account_required","external_model_unavailable",
                         "external_response_unconfirmed","external_response_failed","external_unapproved_tool","guest_cancelled"}
                return reply({"error":error if error in allowed else "external_response_unconfirmed","usage":normalize(getattr(e,"usage",None)),"providerReceipt":getattr(e,"provider_receipt",None)},409)
            except (ValueError,TypeError,AttributeError,UnicodeError):
                return reply({"error":"invalid_request"},400)
            except (RpcError,OSError,asyncio.TimeoutError):
                return reply({"state":"unavailable","error":"broker_unavailable"},503)
            except Exception:
                return reply({"state":"unavailable","error":"external_response_unconfirmed"},502)

    return Starlette(lifespan=lifespan,routes=[Route("/private/manager/{action}",handle,methods=["GET","POST"])])


app=create_app()
