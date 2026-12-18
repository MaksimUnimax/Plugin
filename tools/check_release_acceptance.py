#!/usr/bin/env python3
"""Fail closed unless an exact Plugin candidate has complete, live release evidence."""

import argparse
import csv
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
FROZEN_REGISTERS = {
    # Original baseline (654e933) and owner revision 1.5 of the release criteria.
    "baseline.tsv": "c3d8fbeb8952326fbefc833195fa3ed79eff9880ed771512b4f482df7f6cf8c9",
    "release.tsv": "c1a43c7b0c2d0f3f298a76bbc3d876c124cab369fff8f389c3aa4082796860cf",
}
WORKSPACE_CHECKS_SHA256 = "49aa917a99d9eb79c16adf39ce4f99bd067868a1d5c1b87de72a22194b8fc6be"
CORE_CHECKS_SHA256 = "b66fea944fd4aaac38332e3980582f74b939e9f01130cb58b18cd69cb556c909"
KEY_ACCESS_SHA256 = "208c2563e541f4ed463679b94c7451e5d38e7797723f4de1d6cefe87ab85c7d8"
CHAT_FILES_SHA256 = "b9fcd450bbaca634040a63e6e6def4a8bf70a40fca15f8e50b793da0deac32ff"
CHAT_FILE_IDS = frozenset(f"FILE-{n:02}" for n in range(1, 8))
COMMIT = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
STATUSES = {"PASS", "FAIL", "BLOCKED", "NOT_RUN"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def file_digest(path):
    digest = sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def key_access_criteria():
    """Owner amendment of 2026-12-13. Retain the original gates, IDs and frozen sources."""
    path = ROOT / "docs" / "acceptance" / "key-access.tsv"
    require(file_digest(path) == KEY_ACCESS_SHA256, "Key access amendment changed")
    with path.open(encoding="utf-8", newline="") as stream:
        return {row["id"]: row["criterion"] for row in csv.DictReader(stream, delimiter="\t")}


def read_registry():
    directory = ROOT / "docs" / "acceptance"
    for name, expected in FROZEN_REGISTERS.items():
        require(file_digest(directory / name) == expected, f"Frozen register changed: {name}")
    with (directory / "release.tsv").open(encoding="utf-8", newline="") as stream:
        rows = {row["id"]: row for row in csv.DictReader(stream, delimiter="\t")}
    for key, criterion in key_access_criteria().items():
        if "." not in key:
            rows[key]["criterion"] = criterion
    # Owner amendment, 18 December 2026. Preserve stages, statuses and frozen IDs.
    path = directory / "chat-files.tsv"
    require(file_digest(path) == CHAT_FILES_SHA256, "Chat file amendment changed")
    with path.open(encoding="utf-8", newline="") as stream:
        updated = list(csv.DictReader(stream, delimiter="\t"))
    require(len(updated) == len(CHAT_FILE_IDS) and {r["id"] for r in updated} == CHAT_FILE_IDS,
            "Incomplete chat file amendment")
    for item in updated:
        for field in ("criterion", "applicability"):
            rows[item["id"]][field] = item[field]
    return rows


def workspace_checks(rows, gates):
    """The TECH supplement adds cases without changing the owner-approved baseline."""
    if "TECH" not in gates:
        return {}
    by_parent = {}
    amendments = key_access_criteria()
    for filename, digest in (("workspace-checks.tsv", WORKSPACE_CHECKS_SHA256),
                             ("core-rewrite.tsv", CORE_CHECKS_SHA256)):
        path = ROOT / "docs" / "acceptance" / filename
        require(file_digest(path) == digest, f"Frozen checks changed: {filename}")
        with path.open(encoding="utf-8", newline="") as stream:
            for row in csv.DictReader(stream, delimiter="\t"):
                case = row["id"]
                parent, _, name = case.partition(".")
                require(name and parent in rows and "TECH" in rows[parent]["gate"].split(","),
                        f"Invalid TECH workspace check: {case}")
                checks = by_parent.setdefault(parent, {})
                require(case not in checks, f"Duplicate workspace check: {case}")
                checks[case] = amendments.get(case, row["criterion"])
    require(by_parent, "Empty workspace checks")
    return by_parent


def minimum_plan(candidate, required, workspace):
    """A starting point only. Keep the parent checks and add all candidate-specific cases."""
    return {
        "candidate": candidate,
        "register_sha256": FROZEN_REGISTERS["release.tsv"],
        **({"chat_files_sha256": CHAT_FILES_SHA256} if CHAT_FILE_IDS.intersection(required) else {}),
        "cases": {key: [key + ".BASE", *workspace.get(key, {})] for key in required},
    }


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"Duplicate JSON field: {key}")
        result[key] = value
    return result


def read_json(path):
    with path.open(encoding="utf-8") as stream:
        return json.load(stream, object_pairs_hook=unique_object)


def require_candidate(candidate):
    require(COMMIT.fullmatch(candidate), "A full 40-character candidate SHA is required")
    check = subprocess.run(["git", "cat-file", "-t", candidate], cwd=ROOT, capture_output=True, text=True)
    require(check.returncode == 0 and check.stdout.strip() == "commit", f"Unknown candidate: {candidate}")


def read_plan(path, expected_digest, candidate, required_ids, workspace):
    require(expected_digest and DIGEST.fullmatch(expected_digest), "Provide the independently frozen plan SHA-256")
    require(file_digest(path) == expected_digest, "Plan differs from the frozen SHA-256")
    document = read_json(path)
    require(document["candidate"] == candidate, "Plan belongs to another candidate")
    require(document["register_sha256"] == FROZEN_REGISTERS["release.tsv"], "Plan uses another release register")
    if CHAT_FILE_IDS.intersection(required_ids):
        require(document.get("chat_files_sha256") == CHAT_FILES_SHA256,
                "Plan does not cover the current chat file amendment")
    cases = document["cases"]
    require(set(cases) == required_ids, "Plan does not cover exactly the selected mandatory requirements")
    seen = set()
    for requirement, checks in cases.items():
        require(isinstance(checks, list) and checks, f"{requirement}: no mandatory checks")
        for check in checks:
            require(isinstance(check, str) and check.startswith(requirement + "."), f"{requirement}: invalid check ID")
            require(check not in seen, f"Duplicate planned check: {check}")
            seen.add(check)
        extra = set(workspace.get(requirement, {}))
        missing = extra.difference(checks)
        require(not missing, f"{requirement}: missing workspace checks: {', '.join(sorted(missing))}")
        require(set(checks) - extra, f"{requirement}: workspace checks cannot replace the original criterion")
    return cases


def check_pass(result, case, candidate, evidence_directory):
    require(result["candidate"] == candidate, f"{case}: evidence belongs to another candidate")
    require(result["kind"] == "live", f"{case}: live evidence required")
    require(type(result["exit_code"]) is int and result["exit_code"] == 0, f"{case}: check did not exit successfully")
    for field in ("environment", "run_id", "inputs", "expected", "observed"):
        require(isinstance(result[field], str) and result[field].strip(), f"{case}: missing {field}")
    stamp = datetime.fromisoformat(result["observed_at"])
    require(stamp.utcoffset() is not None, f"{case}: missing time zone")
    item = result["evidence"]
    digest = item["sha256"]
    require(DIGEST.fullmatch(digest), f"{case}: invalid evidence digest")
    relative_path = Path(item["path"])
    require(not relative_path.is_absolute(), f"{case}: evidence path must be relative to the bundle")
    path = (evidence_directory / relative_path).resolve()
    require(path.is_relative_to(evidence_directory) and path.is_file(), f"{case}: missing bundled evidence file")
    require(path.stat().st_size > 0 and file_digest(path) == digest, f"{case}: empty or altered evidence")


def read_results(path, candidate, plan_digest, cases):
    document = read_json(path)
    require(document["candidate"] == candidate, "Results belong to another candidate")
    require(document["plan_sha256"] == plan_digest, "Results use another frozen plan")
    known = {case for children in cases.values() for case in children}
    records = document["results"]
    require(set(records) <= known, "Results contain an unplanned check ID")
    for case, result in records.items():
        status = result["status"]
        require(status in STATUSES, f"{case}: invalid status {status}")
        if status == "PASS":
            check_pass(result, case, candidate, path.resolve().parent)
        elif status != "NOT_RUN":
            require(isinstance(result.get("reason"), str) and result["reason"].strip(), f"{case}: missing reason")
    return records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", required=True, help="Exact local Git commit with the implementation")
    parser.add_argument("--gate", action="append", required=True, help="Stage from release.tsv, such as TECH or RELEASE-1")
    parser.add_argument("--plan", type=Path, help="Frozen candidate plan of required check IDs")
    parser.add_argument("--plan-sha256", help="Plan digest captured before implementation")
    parser.add_argument("--results", type=Path, help="Candidate evidence manifest in its evidence directory")
    parser.add_argument("--print-plan", action="store_true",
                        help="Print a starting plan with base requirements and mandatory cases, without accepting it")
    args = parser.parse_args()
    try:
        require_candidate(args.candidate)
        rows = read_registry()
        available = {gate for row in rows.values() for gate in row["gate"].split(",")}
        gates = set(args.gate)
        require(gates <= available, f"Unknown release stages: {', '.join(sorted(gates - available))}")
        required = {key: row for key, row in rows.items() if gates.intersection(row["gate"].split(","))}
        require(required, "No mandatory requirements selected")
        require(bool(args.plan) == bool(args.plan_sha256), "A frozen plan needs both its path and SHA-256")
        require(not args.results or args.plan, "Results require a frozen plan")
        workspace = workspace_checks(rows, gates)
        if args.print_plan:
            require(not (args.plan or args.results), "Generate a plan separately from validation")
            print(json.dumps(minimum_plan(args.candidate, required, workspace), ensure_ascii=False, indent=2))
            return 0
        cases = (read_plan(args.plan, args.plan_sha256, args.candidate, set(required), workspace)
                 if args.plan else {})
        results = read_results(args.results, args.candidate, args.plan_sha256, cases) if args.results else {}
        passed = 0
        for requirement, row in required.items():
            extra = workspace.get(requirement, {})
            checks = cases.get(requirement, [requirement, *extra])
            pending = {case: results.get(case, {"status": "NOT_RUN"}) for case in checks}
            pending = {case: result for case, result in pending.items() if result["status"] != "PASS"}
            if not pending:
                passed += 1
                continue
            for case, result in pending.items():
                detail = result.get("reason", extra.get(case, row["criterion"]))
                print(f'{result["status"]} {case} {detail}')
        accepted = passed == len(required)
        print(f'{("ACCEPTED" if accepted else "NOT_ACCEPTED")} {args.candidate} '
              f'{",".join(sorted(gates))} {passed}/{len(required)}')
        return 0 if accepted else 1
    except (KeyError, OSError, TypeError, ValueError) as error:
        print(f"INVALID ACCEPTANCE DATA {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
