#!/usr/bin/env python3
"""Check the completeness and integrity of the Sellrum Manager acceptance evidence."""

import argparse
import csv
import hashlib
import io
import json
import re
import subprocess
from collections import Counter
from pathlib import Path


BASELINE = Path(__file__).resolve().parents[1] / "docs/acceptance/manager-r6.tsv"
BASELINE_SHA256 = "a2802fb049c560d54e90b8e52ff49bb1c2e625a9d905cca9932e43de2dcdaf78"
LOCKED_FIELDS = ("source", "criterion", "gate", "test_input_and_action", "required_evidence")
STATUSES = {"PASS", "FAIL", "BLOCKED", "NOT_RUN"}
CASE_TYPES = {"positive", "negative", "boundary", "e2e", "regression", "mutation", "independent_review"}
CASE_FIELDS = ("test_id", "input", "expected", "observed", "run_id", "executed_at",
               "environment", "data_origin", "operation_receipt")


def matrix(data):
    rows = {}
    reader = csv.DictReader(io.StringIO(data.decode("utf-8")), delimiter="\t")
    for row in reader:
        criterion = row.get("id")
        if not criterion or criterion in rows or None in row or None in row.values():
            raise ValueError(f"invalid or duplicate matrix row: {criterion}")
        rows[criterion] = row
    return reader.fieldnames, rows


def read_evidence(root, reference):
    if not isinstance(reference, str):
        raise ValueError("evidence reference must be a string")
    checksum, _, relative = reference.partition(" ")
    if not re.fullmatch(r"[0-9a-f]{64}", checksum) or not relative or Path(relative).is_absolute():
        raise ValueError("expected evidence reference: <SHA-256> <relative path>")
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError(f"evidence missing or outside the evidence directory: {relative}")
    data = path.read_bytes()
    if not data or hashlib.sha256(data).hexdigest() != checksum:
        raise ValueError(f"evidence SHA-256 mismatch or empty artifact: {relative}")
    return data


def require_strings(case, fields):
    for field in fields:
        value = case.get(field)
        if not isinstance(value, str) or not value.strip() or value.strip().upper() in {"TBD", "SKIP", "XFAIL"}:
            raise ValueError(f"missing or invalid {field}")


def verify_result(criterion, row, candidate, evidence_root):
    if row["candidate_sha"] != candidate:
        raise ValueError("matrix row refers to another candidate")
    require_strings(row, ("implementation", "test_ids", "observed", "run_id", "evidence"))
    receipt = json.loads(read_evidence(evidence_root, row["evidence"]))
    if not isinstance(receipt, dict) or (receipt.get("criterion"), receipt.get("candidate_sha")) != (criterion, candidate):
        raise ValueError("receipt does not identify this criterion and candidate")

    cases = receipt.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError("evidence has no cases")
    test_ids = set()
    represented = set()
    for case in cases:
        if not isinstance(case, dict) or not isinstance(case.get("kind"), str) or case["kind"] not in CASE_TYPES:
            raise ValueError("invalid case or case kind")
        require_strings(case, ("test_id",))
        test_id = case["test_id"]
        if not test_id.startswith(criterion + "/") or test_id in test_ids:
            raise ValueError(f"incorrect or duplicate case ID: {test_id}")
        test_ids.add(test_id)
        represented.add(case["kind"])
        if case["kind"] == "mutation" and case.get("status") == "NOT_APPLICABLE":
            require_strings(case, ("reason", "decision", "candidate_sha"))
            if case["candidate_sha"] != candidate:
                raise ValueError(f"{test_id}: applicability decision belongs to another candidate")
        else:
            require_strings(case, CASE_FIELDS)
            if case.get("candidate_sha") != candidate or case.get("status") != "PASS" or case.get("execution") != "real":
                raise ValueError(f"{test_id}: case is incomplete, simulated or from another candidate")
            if case["kind"] == "independent_review":
                require_strings(case, ("reviewer", "implementation_author"))
                if case["reviewer"].strip().casefold() == case["implementation_author"].strip().casefold():
                    raise ValueError("independent reviewer is the implementation author")
        read_evidence(evidence_root, case.get("evidence"))

    expected = CASE_TYPES if criterion == "INT-08" else CASE_TYPES - {"independent_review"}
    if expected - represented:
        raise ValueError("missing required case kinds: " + ", ".join(sorted(expected - represented)))
    listed = [value.strip() for value in row["test_ids"].split(",")]
    if len(listed) != len(test_ids) or set(listed) != test_ids:
        raise ValueError("matrix and evidence list different case IDs")


def validate(results, candidate, evidence_root, stage):
    baseline_data = BASELINE.read_bytes()
    if hashlib.sha256(baseline_data).hexdigest() != BASELINE_SHA256:
        raise ValueError("committed baseline SHA-256 differs from the frozen source")
    fields, baseline = matrix(baseline_data)
    result_fields, actual = matrix(results.read_bytes())
    if fields != result_fields:
        raise ValueError("results must use the original TSV columns")
    if actual.keys() != baseline.keys():
        raise ValueError(f"criteria differ: missing {sorted(baseline.keys() - actual.keys())}, "
                         f"unexpected {sorted(actual.keys() - baseline.keys())}")

    blocked = []
    status_counts = Counter()
    for criterion, fixed in baseline.items():
        row = actual[criterion]
        if any(fixed[field] != row[field] for field in LOCKED_FIELDS):
            raise ValueError(f"{criterion}: frozen criterion fields were changed")
        if row["status"] not in STATUSES:
            raise ValueError(f"{criterion}: unsupported status {row['status']!r}")
        if stage == "tech" and fixed["gate"] == "RELEASE":
            continue
        if row["status"] != "PASS":
            status_counts[row["status"]] += 1
            blocked.append(f"{criterion}: {row['status']}")
            continue
        try:
            verify_result(criterion, row, candidate, evidence_root)
        except (OSError, ValueError) as exc:
            status_counts["FAIL"] += 1
            blocked.append(f"{criterion}: evidence rejected ({exc})")
        else:
            status_counts["PASS"] += 1
    return status_counts, blocked


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, default=BASELINE)
    parser.add_argument("--candidate", required=True, help="full 40-character candidate commit SHA")
    parser.add_argument("--evidence-dir", type=Path, required=True)
    parser.add_argument("--stage", choices=("tech", "full"), default="full")
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9a-f]{40}", args.candidate):
        parser.error("--candidate must be a full lowercase Git commit SHA")
    check = subprocess.run(
        ["git", "cat-file", "-t", args.candidate], cwd=BASELINE.parents[2], capture_output=True, text=True,
    )
    if check.returncode or check.stdout.strip() != "commit":
        parser.error("--candidate must identify an existing commit in this repository")
    try:
        counts, blocked = validate(args.results, args.candidate, args.evidence_dir.resolve(), args.stage)
    except (OSError, ValueError) as exc:
        print(f"INVALID: {exc}")
        return 2
    for problem in blocked:
        print(problem)
    print(f"{'NOT_ACCEPTED' if blocked else 'ACCEPTED'} {args.stage}: "
          + ", ".join(f"{key}={counts[key]}" for key in sorted(STATUSES)))
    return int(bool(blocked))


if __name__ == "__main__":
    raise SystemExit(main())
