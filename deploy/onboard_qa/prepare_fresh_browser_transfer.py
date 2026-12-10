#!/usr/bin/env python3
"""Stage a fresh unchanged QA link and return only the short browser handoff."""
from pathlib import Path
import re
import subprocess
import sys

PRIVATE = Path("/opt/sellrum-onboard-qa/private")
TRANSFER = PRIVATE.parent / "fresh_browser_transfer.py"


def main():
    subprocess.run(["systemctl", "start", "sellrum-qa-fresh-transfer.service"], check=True)
    completed = subprocess.run(
        [sys.executable, "-B", str(PRIVATE / "prepare_fresh_reconnect.py")],
        check=True, capture_output=True, text=True,
    )
    fields = dict(line.split("=", 1) for line in completed.stdout.splitlines())
    source = Path(fields["private_path"]).resolve(strict=True)
    if source.parent != PRIVATE or not re.fullmatch(r"[a-f0-9]{64}", fields["url_sha256"]):
        raise RuntimeError("Unexpected private file metadata")
    handoff = subprocess.run(
        [sys.executable, "-B", str(TRANSFER), "issue", "--file", str(source),
         "--sha256", fields["url_sha256"]],
        check=True, capture_output=True, text=True,
    )
    print(handoff.stdout.rstrip("\n"))


if __name__ == "__main__":
    main()
