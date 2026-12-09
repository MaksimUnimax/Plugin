"""Validated provider-reported usage; never used as a billing amount."""
import json

FIELDS = ("inputTokens", "cachedInputTokens", "outputTokens",
          "reasoningOutputTokens", "totalTokens")

def normalize(value):
    if not isinstance(value, dict):
        return None
    if any(type(value.get(k)) is not int or not 0 <= value[k] <= 2**53-1 for k in FIELDS):
        return None
    result = {k: value[k] for k in FIELDS}
    if result["cachedInputTokens"] > result["inputTokens"] or result["reasoningOutputTokens"] > result["outputTokens"]:
        return None
    if result["totalTokens"] != result["inputTokens"] + result["outputTokens"]:
        return None
    if type(value.get("cacheWriteInputTokens")) is int and 0 <= value["cacheWriteInputTokens"] <= result["inputTokens"]:
        result["cacheWriteInputTokens"] = value["cacheWriteInputTokens"]
    return result

def parse(value):
    try:
        return normalize(json.loads(value))
    except (TypeError, ValueError):
        return None

def from_event(event, thread_id, turn_id, previous=None):
    if not isinstance(event, dict) or event.get("method") != "thread/tokenUsage/updated":
        return previous
    params = event.get("params")
    if not isinstance(params,dict) or params.get("threadId") != thread_id or params.get("turnId") != turn_id:
        return previous
    usage = params.get("tokenUsage")
    current = normalize(usage.get("total")) if isinstance(usage,dict) else None
    if current is not None and (previous is None or current["totalTokens"] >= previous["totalTokens"]):
        return current
    return previous
