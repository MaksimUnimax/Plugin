# Sellrum Starlark. Detect a low count of running Ozon campaigns.
# The host supplies a verified, complete snapshot for one store and revision.
# It owns the clock, permissions, storage, deduplication and all delivery.
def watch(d):
    skip = {"decision": "skip", "signal": False}
    if d.get("complete") != True or d.get("fresh") != True:
        return skip
    stream = d.get("stream")
    seq = d.get("sequence")
    floor = d.get("minimum")
    states = d.get("states")
    total = d.get("campaigns")
    if type(stream) != "string" or not stream or type(seq) != "int" or seq < 1:
        return skip
    if type(floor) != "int" or floor < 1 or type(total) != "int" or total < 0:
        return skip
    if type(states) != "dict" or "CAMPAIGN_STATE_RUNNING" not in states:
        return skip
    count = 0
    for value in states.values():
        if type(value) != "int" or value < 0:
            return skip
        count += value
    if count != total:
        return skip
    running = states["CAMPAIGN_STATE_RUNNING"]
    below = running < floor
    prev = d.get("previous")
    if prev == None:
        notify = below and d.get("notify_initial") == True
        decision = "initial_alert" if notify else "baseline"
    else:
        if type(prev) != "dict" or prev.get("stream") != stream or prev.get("minimum") != floor:
            return skip
        if type(prev.get("sequence")) != "int" or seq <= prev["sequence"]:
            return skip
        if type(prev.get("running")) != "int" or prev["running"] < 0:
            return skip
        notify = below and prev["running"] >= floor
        decision = "crossed_below" if notify else "quiet"
    return {
        "decision": decision,
        "signal": notify,
        "next": {"stream": stream, "sequence": seq, "running": running, "minimum": floor},
    }

result = watch(data)
