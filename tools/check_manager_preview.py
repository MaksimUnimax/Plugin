"""Integration check for both browser suites, with actual occupied and free ports."""
import json
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile


def verify(suite, taken, output):
    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        port = reserve.getsockname()[1]
        if taken:
            reserve.listen()
        else:
            reserve.close()
        folder = output / (suite + ("-occupied" if taken else "-free"))
        runner = Path(__file__).with_name(f"test_manager_{suite}.py")
        process = subprocess.run(
            [sys.executable, "-Bu", str(runner), "--django-python", sys.executable,
             "--evidence", str(folder), "--port", str(port)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=180,
        )
        (output / (folder.name + ".log")).write_text(process.stdout)
        receipt = json.loads((folder / "receipt.json").read_text())
        steps = receipt["observations"]
        logs = [x.read_text() for x in sorted(folder.glob("server*.log"))]
        assert logs
        if taken:
            # Nothing sends an HTTP response on this socket. Even a queued connection fails the test.
            assert not select.select([reserve], [], [], 0)[0]
            assert process.returncode == 1 and "exited before binding" in receipt["failure"]
            assert len(logs) == 1 and "port is already in use" in logs[0]
        else:
            assert process.returncode == 0 and not receipt["failure"]
            assert len(steps) == {"shell": 36, "core": 58}[suite]
            assert all(s["status"] == "PASS" for s in steps)
            assert len(logs) == (2 if suite == "shell" else 1)
            assert all(f"Starting development server at http://127.0.0.1:{port}/" in log
                       and '"GET /' in log for log in logs)
        print(json.dumps(dict(suite=suite, occupied=taken, port=port, utc=receipt["utc"],
            base=receipt["baseline"], result="PASS", exit_code=process.returncode,
            checks=len(steps), launches=len(logs), connections_to_reserved_port=0 if taken else None,
            startup_failure=receipt["failure"])), flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        dest = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(temp)
        if len(sys.argv) > 1:
            dest.mkdir(mode=0o700, exist_ok=False)
        for suite in ("shell", "core"):
            for occupied in (True, False):
                verify(suite, occupied, dest)
