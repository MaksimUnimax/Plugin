"""Audit the production read index against the separately reviewed manifest, offline."""
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
import json
import os
import secrets
from uuid import uuid4

import django


def main():
    os.environ.update(DJANGO_SETTINGS_MODULE="seller_plugin.settings", PLUGIN_DB_PATH=":memory:",
                      PLUGIN_DJANGO_SECRET=secrets.token_urlsafe(48), PLUGIN_ALLOWED_HOSTS="localhost",
                      PLUGIN_LOOPBACK_STAGE="1", PLUGIN_CUSTOMER_SIGNUP_ENABLED="0")
    django.setup()
    from sellrum_core.gateway import CATALOG, READS, WB, SELLER, ADS

    review = json.loads(Path(__file__).with_name("wb_read_review.json").read_text())
    print(datetime.now(timezone.utc).isoformat(), uuid4())
    expected = set(review["reads"])
    assert len(review["reads"]) == len(expected)
    entries = CATALOG[WB]
    assert len(entries) == 307
    counts = Counter(op["path"] for op in entries if op["operation"] in expected)
    actual = {name for (provider, name) in READS if provider == WB and not name.startswith("/")}
    assert actual == expected
    assert {route for (provider, route) in READS if provider == WB and route.startswith("/")} == {
        path for path, count in counts.items() if count == 1}
    for op in entries:
        name = op["method"] + " " + op["path"]
        if name in expected:
            assert READS[WB, name] == op
            assert op["input"]["additionalProperties"] is False
            assert (op["method"] == "POST") == ("body" in op["input"]["properties"])
            if counts[op["path"]] == 1:
                assert READS[WB, op["path"]] == op
        else:
            assert (WB, name) not in READS
    for path in ("/adv/v0/start", "/adv/v0/stop", "/adv/v0/pause", "/adv/v0/delete",
                 "/api/v1/warehouse_remains", "/api/v1/acceptance_report", "/api/v1/paid_storage"):
        assert (WB, path) not in READS and (WB, "GET " + path) not in READS, path
    assert (WB, "/api/v2/list/goods/filter") not in READS
    for verb in ("GET", "POST"):
        assert READS[WB, verb + " /api/v2/list/goods/filter"]["method"] == verb
    for provider in (WB, SELLER, ADS):
        methods = CATALOG[provider]
        distinct = {id(op) for (category, _),op in READS.items() if category == provider}
        assert distinct == {id(op) for op in methods if op.get("effect") == "read"}
        print(provider, len(methods), "operations", len(distinct), "reads", len(methods)-len(distinct), "unavailable")
    print("WB review matched, seven state-changing GETs excluded, multi-verb path requires verb")


if __name__ == "__main__":
    main()
