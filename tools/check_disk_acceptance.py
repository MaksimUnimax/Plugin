"""Verify the disk-only evidence using the project's release evidence contract."""

from collections import Counter
import csv
import json
from pathlib import Path
import re
import sys

from check_release_acceptance import file_digest, read_results, require, require_candidate, unique_object


PLAN_SHA = "82c1f38215d6c2d09034c210d1ceaa2a57d10887bc3bf64ba3ca1aa6150a3810"
ROOT = Path(__file__).resolve().parents[1] / "docs" / "acceptance"
NATIVE_PLAN_SHA = "616268ce7d374d0154333f8ad9a007a70d40178d4e7d70f4a7bc0991b12f8827"


def events(path, candidate):
    rows = [json.loads(line, object_pairs_hook=unique_object) for line in path.read_text().splitlines()]
    require(rows and rows[0]["candidate"] == candidate, "Wrong run or candidate")
    require(len({row["run"] for row in rows}) == 1, "Mixed runs")
    return rows


def verify(candidate, result_dir):
    require_candidate(candidate)
    old = ROOT / "disk-direct" / "plan.tsv"
    require(file_digest(old) == PLAN_SHA, "Original disk plan changed")
    plan = ROOT / "disk-native" / "plan.tsv"
    require(file_digest(plan) == NATIVE_PLAN_SHA, "Disk amendment changed")
    with old.open() as stream:
        original = list(csv.DictReader(stream, delimiter="\t"))
    with plan.open() as stream:
        index = list(csv.DictReader(stream, delimiter="\t"))
    require([r["id"] for r in original] == [r["id"] for r in index], "Original disk cases changed")
    for prior, amended in zip(original, index):
        if prior["id"] not in {"DATA-01.files", "DATA-01.chat"}:
            require(prior == amended, "Unrelated change to disk plan")
    groups = {"DATA-01": [], "DATA-02": []}
    for row in index:
        groups[row["id"].split(".")[0]].append(row["id"])
    results = read_results(result_dir / "results.json", candidate, NATIVE_PLAN_SHA, groups)
    require(len(results) == len(index), "Missing rows")
    run = events(result_dir / "disk.jsonl", candidate)
    journal = (result_dir / "receipts.log").read_text()
    receipts = [row["receipt"] for row in run if "receipt" in row]
    require(len(receipts) == len(set(receipts)) and len(receipts) > 0, "Missing or duplicate receipt")
    require(Counter(re.findall(r"request_id=([0-9a-f]{32})", journal)) == Counter(receipts),
            "Server and client receipts differ")
    require(all(row.get("status") != "FAIL" for row in run), "Unexpected failure")
    schema, = [e for e in run if e["step"] == "delete_schema"]
    require(schema["fields"] == ["file_id", "revision"] and schema["destructive"], "Bad delete schema")
    require(any(e["step"] == "delete_without_code" and e.get("status") == "PASS" and
                e.get("released") == 998 for e in run), "Code-free delete missing")
    removed = [i for i, e in enumerate(run) if e["step"] == "delete_workspace_file" and
               e.get("status") == "ok" and e.get("quota", {}).get("used_bytes") == 313]
    require(len(removed) == 1, "Missing two-copy delete receipt")
    pos = removed[0]
    require(run[pos+1]["step"] == "search_workspace_files" and run[pos+1]["count"] == 0 and
            run[pos+2]["step"] == "get_storage_usage" and run[pos+2]["used_bytes"] == 313 and
            run[pos+2]["remaining_bytes"] == 199999687, "Delete postcondition missing")
    require({e["status"] for e in run if e["step"] == "delete_workspace_file"} >=
            {"changed_file", "file_missing", "ok"}, "Missing stale, foreign or successful delete")
    require(any(e["step"] == "delete_workspace_file" and e.get("client") == "B" and
                e.get("status") == "file_missing" for e in run), "Foreign account delete not exercised")
    completed = {row["step"] for row in run if row.get("status") == "PASS"}
    require({"retained_file", "cabinet_roundtrip", "DATA-01.files", "DATA-01.ownership", "DATA-01.restart", "DATA-02.limit",
             "DATA-02.admin", "DATA-02.parallel"} <= completed, "Incomplete live disk run")
    require(any(row.get("overlap_ns", 0) > 0 for row in run), "Concurrent requests did not overlap")
    require(any(row["step"] == "DATA-01.files" and row["final_bytes"] == 0 for row in run), "Incomplete cleanup")
    require(len([row for row in run if row["step"] == "shutdown"]) == 3, "Missing worker shutdown")
    require(any(row["step"] == "literal_search" and row["query"] == "требования sellrum.md"
                and row["hits"] == 1 for row in run), "Cyrillic regression")
    for label in ("disk", "oauth", "cabinet"):
        require((result_dir / (label + ".rc")).read_text().strip() == "0", f"{label} exited unsuccessfully")
    require((result_dir / "mutation.rc").read_text().strip() == "1", "Expected boundary failure missing")
    oauth = (result_dir / "oauth.log").read_text()
    require("get_storage_usage" in oauth and "sellrum_onboarding_check" in oauth and
            "create_workspace_file" in oauth and "revoked MCP 401" in oauth and
            "one-time cabinet confirmation displayed in ru and kk" in oauth, "Incomplete OAuth run")
    mutant = events(result_dir / "mutation.jsonl", candidate)
    mutant = [row for row in mutant if row["step"] != "shutdown"]
    require(mutant[-2]["step"] == "DATA-02.admin" and mutant[-1]["step"] == "create_workspace_file"
            and mutant[-1]["status"] == "quota_exceeded", "Mutant missed the exact limit")
    require(any(row.get("quota", {}).get("used_bytes") == 479 and
                row["quota"]["limit_bytes"] == 479 for row in run), "No exact-fill receipt")
    for row in index:
        key = row["id"]
        record = results[key]
        if record["status"] == "PASS":
            require(record["expected"] == row["expected"] and record["inputs"] == row["input"],
                    f"Input or expected result changed in {key}")
            if key.endswith(".chat"):
                require(record["environment"] == "ChatGPT" and record["evidence"]["path"].startswith("chat/"),
                        "Chat needs its own ChatGPT receipts")
        print(key, record["status"], record.get("reason", ""))
    counts = Counter(item["status"] for item in results.values())
    print("verified receipts", len(receipts), "cases", dict(counts))
    for group, children in groups.items():
        ready = all(results[child]["status"] == "PASS" for child in children)
        print(group, "PASS" if ready else "OPEN")
    return 0 if counts["PASS"] == len(index) else 1


if __name__ == "__main__":
    sys.exit(verify(sys.argv[1], Path(sys.argv[2]).resolve()))
