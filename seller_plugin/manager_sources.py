"""Sellrum-specific implementation of the Octoport TokenSource contract.

Only registered adapters; no URL, process, account or secret from a visitor.
Provider calls are explicit, with no automatic retries or cross-source fallback.
"""
import asyncio
import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import socket
import stat
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Protocol

import requests
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.conf import settings

from .models import ManagerSourceCredential

TOKEN_FIELDS = ("inputTokens", "cachedInputTokens", "outputTokens", "reasoningOutputTokens", "totalTokens")
MODEL_RE = re.compile(r"[A-Za-z0-9_.:/-]{1,160}\Z")


@dataclass(frozen=True)
class SourceInfo:
    id: str
    label: str
    kind: str
    auth: str

    def public(self):
        return dict(id=self.id, label=self.label, kind=self.kind, auth=self.auth)


class TokenSource(Protocol):
    info: SourceInfo
    async def overview(self) -> dict: ...
    async def authorize(self, action: str, values: dict | None = None) -> dict: ...
    async def complete(self, request: dict) -> dict: ...


def usage(value):
    if not isinstance(value, dict):
        return None
    result = {}
    for k in TOKEN_FIELDS:
        n = value.get(k)
        if n is None and k in ("cachedInputTokens", "reasoningOutputTokens"):
            result[k] = None
        elif type(n) is int and 0 <= n <= 2**53-1:
            result[k] = n
        else:
            return None
    if result["totalTokens"] != result["inputTokens"] + result["outputTokens"]:
        return None
    for part, total in (("cachedInputTokens", "inputTokens"), ("reasoningOutputTokens", "outputTokens")):
        if result[part] is not None and result[part] > result[total]:
            return None
    return result


def money(value):
    """Decimal accounting, no inference of cost from token count."""
    if type(value) is bool or value is None:
        return None
    try:
        n = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if not n.is_finite() or not 0 <= n < Decimal("1000000") or n.as_tuple().exponent < -12:
        return None
    return n


def cipher():
    key = base64.b64decode(os.environ["PLUGIN_MANAGER_CREDENTIAL_KEY"], validate=True)
    if len(key) != 32:
        raise ValueError("manager credential key must be 32 bytes")
    return AESGCM(key)


def save_credential(source, value):
    if source not in API_ENDPOINTS or not isinstance(value, str) or not 8 <= len(value) <= 512 or not value.isascii() or not value.isprintable() or any(c.isspace() for c in value):
        raise ValueError("invalid_credential")
    nonce = os.urandom(12)
    sealed = nonce + cipher().encrypt(nonce, value.encode(), ("sellrum-manager:"+source).encode())
    ManagerSourceCredential.objects.update_or_create(source=source, defaults={"sealed": sealed})


def load_credential(source):
    row = ManagerSourceCredential.objects.filter(source=source).first()
    if not row:
        return None
    raw = bytes(row.sealed)
    return cipher().decrypt(raw[:12], raw[12:], ("sellrum-manager:"+source).encode()).decode()


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__("localhost", timeout=timeout)
        self.path = path
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


class CodexSource:
    info = SourceInfo("codex-subscription", "Codex — подписка ChatGPT", "subscription", "device-code")
    def _rpc(self, action, payload=None):
        if action not in {"status", "overview", "start", "cancel", "logout", "complete"}:
            raise ValueError("Unknown Codex action")
        path = Path(settings.MANAGER_CODEX_SOCKET)
        # Only a dedicated Unix endpoint, not a public URL or Octoport socket.
        if path.parent not in (Path("/run/sellrum-manager-codex"), Path("/run/sellrum-manager-codex-qa")) or path.name != "provider.sock":
            return {"state": "unavailable", "error": "invalid_broker_path"}
        c = None
        try:
            if not stat.S_ISSOCK(path.stat().st_mode) or path.is_symlink():
                return {"state": "unavailable", "error": "broker_unavailable"}
            c = UnixConnection(str(path), 200 if action == "complete" else 70)
            c.request("GET" if action in {"status","overview"} else "POST",
                      "/private/manager/"+action,
                      body=json.dumps(payload).encode() if payload is not None else None,
                      headers={"X-Sellrum-Internal":"sellrum-manager-control-v1","Content-Type":"application/json"})
            r = c.getresponse()
            raw = r.read(1024*1024+1)
            if len(raw)>1024*1024:
                raise ValueError("response too large")
            data = json.loads(raw)
            return data if isinstance(data,dict) else {"error":"broker_unavailable"}
        except (OSError, ValueError, http.client.HTTPException):
            return {"state":"unavailable","error":"broker_unavailable"}
        finally:
            if c: c.close()
    async def overview(self):
        return await asyncio.to_thread(self._rpc, "overview")
    async def authorize(self, action, values=None):
        if values or action not in {"start","cancel","logout"}:
            raise ValueError("Unknown authorization action")
        return await asyncio.to_thread(self._rpc, action)
    async def complete(self, request):
        if not settings.MANAGER_CLI_ALLOWED:
            return {"error":"subscription_generation_not_authorized"}
        return await asyncio.to_thread(self._rpc, "complete", {
            "model":request["model"],"effort":request["effort"],"system":request["system"],
            "history":request["history"],"text":request["text"],"purpose":"sales-draft",
            "maxProviderPercent":request["limits"]["maxProviderPercent"]})


API_ENDPOINTS = {
    "deepseek-api": ("DeepSeek API", "https://api.deepseek.com"),
    "openrouter-api": ("OpenRouter API", "https://openrouter.ai/api/v1"),
}


class ApiSource:
    def __init__(self, source, credential):
        label,self.base=API_ENDPOINTS[source]
        self.info=SourceInfo(source,label,"api","api-key")
        self.credential=credential

    def _call(self, method, suffix, body=None):
        if not self.credential:
            return {"error":"source_not_connected"}
        if suffix not in ("/models","/chat/completions"):
            raise ValueError("unregistered endpoint")
        try:
            with requests.Session() as s:
                s.trust_env=False
                with s.request(method,self.base+suffix,headers={"Authorization":"Bearer "+self.credential},
                               json=body,timeout=(10,90),allow_redirects=False,stream=True) as r:
                    if r.status_code!=200:
                        return {"error":"provider_rate_limit" if r.status_code==429 else
                                "provider_unauthorized" if r.status_code in (401,403) else "provider_unconfirmed"}
                    raw=bytearray()
                    for chunk in r.iter_content(65536):
                        raw.extend(chunk)
                        if len(raw)>4*1024*1024:
                            return {"error":"provider_response_too_large"}
                    data=json.loads(raw,parse_float=Decimal)
                    return data if isinstance(data,dict) else {"error":"provider_unconfirmed"}
        except (requests.RequestException, ValueError):
            # Ambiguous provider outcomes are never silently retried.
            return {"error":"provider_unconfirmed"}

    async def overview(self):
        if not self.credential:return {"state":"disconnected","models":[],"catalogStatus":"disconnected"}
        data=await asyncio.to_thread(self._call,"GET","/models")
        if "error" in data:return {"state":"unavailable","error":data["error"],"models":[],"catalogStatus":"unavailable"}
        models=[]
        for m in data.get("data",[]):
            if not isinstance(m,dict):continue
            mid=m.get("id")
            if not isinstance(mid,str) or not MODEL_RE.fullmatch(mid):continue
            arch=m.get("architecture")
            if isinstance(arch,dict) and "text" not in arch.get("output_modalities",["text"]):continue
            models.append({"id":mid,"name":mid,"modalities":["text"],
                           "efforts":["","none","low","high","max"] if self.info.id=="deepseek-api" else [""]})
        return {"state":"connected","models":models,"catalogStatus":"ok","limitsStatus":"unavailable"}

    async def authorize(self, action, values=None):
        # Secret enrollment/removal is handled by the audited Django admin transaction.
        raise ValueError("use protected administrator credential form")

    async def complete(self, request):
        if not settings.MANAGER_API_ALLOWED:
            return {"error":"api_generation_not_authorized"}
        structured_reply = self.info.id == "deepseek-api" and request.get("responseFormat") == "json_object"
        messages = [{"role": "system", "content": request["system"]}]
        for entry in request["history"]:
            role, content = entry["role"], entry["text"]
            if structured_reply and role == "assistant":
                # Preserve the reply format across turns without carrying forward analytics labels.
                previous_reply = {"reply": content}
                if not request.get("memberResponse"):
                    previous_reply.update(interest=None, objection=None)
                content = json.dumps(previous_reply, ensure_ascii=False)
            messages.append({"role": role, "content": content})
        messages.append({"role": "user", "content": request["text"]})
        body={"model":request["model"],"messages":messages,"stream":False,
              "max_tokens":request["limits"]["maxOutputTokens"]}
        if self.info.id=="openrouter-api":
            body.update(provider={"allow_fallbacks":False},usage={"include":True})
        elif request["effort"]:
            body["reasoning_effort"]=request["effort"]
        if structured_reply:
            body["response_format"] = {"type": "json_object"}
            if request["effort"] == "none":
                body["temperature"] = 0.2
        data=await asyncio.to_thread(self._call,"POST","/chat/completions",body)
        if "error" in data:return {"error":data["error"]}
        raw=data.get("usage")
        normalized=None
        cost=None
        if isinstance(raw,dict):
            pd=raw.get("prompt_tokens_details"); cd=raw.get("completion_tokens_details")
            normalized=usage({"inputTokens":raw.get("prompt_tokens"),"outputTokens":raw.get("completion_tokens"),
                              "totalTokens":raw.get("total_tokens"),
                              "cachedInputTokens":pd.get("cached_tokens") if isinstance(pd,dict) else raw.get("prompt_cache_hit_tokens"),
                              "reasoningOutputTokens":cd.get("reasoning_tokens") if isinstance(cd,dict) else None})
            if self.info.id=="openrouter-api":
                cost=money(raw.get("cost"))
        rid=data.get("id")
        receipt=hashlib.sha256(rid.encode()).hexdigest() if isinstance(rid,str) and rid else None
        result={"usage":normalized,"providerReceipt":receipt,"costUsd":str(cost) if cost is not None else None}
        choices=data.get("choices")
        choice=choices[0] if isinstance(choices,list) and len(choices)==1 and isinstance(choices[0],dict) else {}
        msg=choice.get("message")
        if data.get("model")!=request["model"] or not receipt or choice.get("finish_reason")!="stop" or not isinstance(msg,dict) or msg.get("tool_calls") or msg.get("server_tool_calls") or not isinstance(msg.get("content"),str):
            return {**result,"error":"provider_response_unconfirmed"}
        if structured_reply and not msg["content"].strip():
            return {**result, "error": "provider_empty_answer"}
        return {**result,"answer":msg["content"],"model":data["model"],"effort":request["effort"]}


def registered():
    return [CodexSource.info.public()]+[SourceInfo(k,v[0],"api","api-key").public() for k,v in API_ENDPOINTS.items()]


def source_for(source_id):
    if source_id=="codex-subscription":return CodexSource()
    if source_id in API_ENDPOINTS:return ApiSource(source_id,load_credential(source_id))
    raise ValueError("Unregistered token source")


def model_allowed(meta,selection):
    if meta.get("state")!="connected" or meta.get("catalogStatus")!="ok":return False
    row=next((m for m in meta.get("models",[]) if m.get("id")==selection.model),None)
    return bool(row and "text" in row.get("modalities",[]) and selection.effort in row.get("efforts",[]))
