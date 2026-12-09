"""Read-only official Codex metadata for the owner's isolated test connection."""
import asyncio
import math
import re
import time



def short(v, limit=160):
    return v[:limit] if isinstance(v, str) else ""


def model_rows(rows):
    result = []
    for m in rows:
        if not isinstance(m, dict) or m.get("hidden") is not False:
            continue
        mid = short(m.get("model"), 100)
        if not re.fullmatch(r"[A-Za-z0-9_.:-]+", mid):
            continue
        efforts = [short(x.get("reasoningEffort"), 32) for x in m.get("supportedReasoningEfforts", [])
                   if isinstance(x, dict) and isinstance(x.get("reasoningEffort"), str)]
        result.append({"id": mid, "name": short(m.get("displayName")) or mid,
                       "description": short(m.get("description"), 400),
                       "default": m.get("isDefault") is True,
                       "efforts": list(dict.fromkeys(efforts)),
                       "defaultEffort": short(m.get("defaultReasoningEffort"), 32),
                       "modalities": [x for x in m.get("inputModalities", []) if x in ("text", "image", "audio")],
                       "availabilityNotice": bool(m.get("availabilityNux"))})
    return result


def quota_rows(reply):
    rows = reply.get("rateLimitsByLimitId")
    if not isinstance(rows, dict) or not rows:
        rows = {"codex": reply.get("rateLimits")}
    result = []
    for key, snapshot in rows.items():
        if not isinstance(snapshot, dict):
            continue
        for field in ("primary", "secondary"):
            window = snapshot.get(field)
            if not isinstance(window, dict):
                continue
            used = window.get("usedPercent")
            if type(used) not in (int, float) or not math.isfinite(used) or used < 0:
                continue
            minutes = window.get("windowDurationMins")
            reset = window.get("resetsAt")
            result.append({"id": short(key, 80)+":"+field,
                           "name": short(snapshot.get("limitName")) or short(snapshot.get("limitId")) or short(key),
                           "model": short(snapshot.get("normalModelSlug")),
                           "usedPercent": used,
                           "minutes": minutes if type(minutes) is int and minutes > 0 else None,
                           "resetsAt": reset if type(reset) is int and reset > 0 else None})
    allowed = reply.get("ordinaryUsageAllowed")
    return result, allowed if type(allowed) is bool else None


def codex_quota_allows(reply, maximum=100, model=None):
    """Admission uses the authoritative limit ID, never a display label.

    A nonempty keyed response is authoritative. A legacy unkeyed snapshot
    is accepted only when it does not identify itself as another quota.
    Missing/malformed applicable windows are not zero usage.
    """
    if not isinstance(reply,dict) or reply.get("ordinaryUsageAllowed") is not True:
        return False
    if type(maximum) not in (int,float) or not math.isfinite(maximum) or not 0<maximum<=100:
        return False
    rows=reply.get("rateLimitsByLimitId")
    if rows is not None and not isinstance(rows,dict):
        return False
    if rows:
        base=rows.get("codex")
        if not isinstance(base,dict) or base.get("limitId") not in (None,"codex"):
            return False
        applicable=[base]
        if model:
            for key,value in rows.items():
                if key!="codex" and isinstance(value,dict) and value.get("normalModelSlug")==model:
                    if value.get("limitId") not in (None,key):return False
                    applicable.append(value)
    else:
        base=reply.get("rateLimits")
        if not isinstance(base,dict) or base.get("limitId") not in (None,"codex"):
            return False
        # For legacy snapshots reject a contradictory explicit limit name.
        if base.get("limitId") is None and base.get("limitName") not in (None,"","codex","Codex"):
            return False
        applicable=[base]
    for snapshot in applicable:
        reached=snapshot.get("spendControlReached")
        if reached is not None and reached is not False:return False
        found=False
        for field in ("primary","secondary"):
            window=snapshot.get(field)
            if window is None:continue
            if not isinstance(window,dict):return False
            used=window.get("usedPercent")
            if type(used) not in (int,float) or not math.isfinite(used) or not 0<=used<maximum:
                return False
            found=True
        if not found:return False
    return True


async def overview(broker):
    # Serialized with login/logout; no read of the underlying credential store.
    async with broker.lock:
        await broker.ready()
        if broker.phase == "verifying":
            await broker.check_account()
        if broker.phase != "connected":
            broker._metadata = None
            return {**broker.public_state(), "models": [], "limits": [],
                    "catalogStatus": "disconnected", "limitsStatus": "disconnected"}
        now = time.monotonic()
        cache = getattr(broker, "_metadata", None)
        if cache and now - cache[0] < 30:
            return {**broker.public_state(), **cache[1]}
        result = {"models": [], "limits": [], "providerCapabilities":{"webSearch":False,"imageGeneration":False}, "catalogStatus": "unavailable",
                  "limitsStatus": "unavailable", "ordinaryUsageAllowed": None,
                  "fetchedAt": int(time.time())}
        try:
            cursor = None
            models = []
            seen = set()
            for _ in range(10):
                params = {"includeHidden": False, "limit": 100}
                if cursor:
                    params["cursor"] = cursor
                reply = await broker.call("model/list", params, timeout=18)
                models.extend(model_rows(reply.get("data", [])))
                cursor = reply.get("nextCursor")
                if not cursor:
                    break
                if cursor in seen:
                    raise ValueError("repeated cursor")
                seen.add(cursor)
            else:
                raise ValueError("catalog too large")
            result["models"] = list({m["id"]: m for m in models}.values())
            for m in result["models"]:
                observed = getattr(broker,"model_context_windows",{}).get(m["id"])
                if type(observed) is int and observed>0:m["contextWindow"]=observed
            result["catalogStatus"] = "ok"
        except Exception:
            pass
        try:
            reply = await broker.call("account/rateLimits/read", {}, timeout=18)
            result["limits"], result["ordinaryUsageAllowed"] = quota_rows(reply)
            result["limitsStatus"] = "ok"
        except Exception:
            pass
        try:
            caps=await broker.call("modelProvider/capabilities/read",{},timeout=18)
            result["providerCapabilities"]={k:caps.get(k) is True for k in ("webSearch","imageGeneration")}
        except Exception:
            pass
        broker._metadata = (now, result)
        return {**broker.public_state(), **result}
