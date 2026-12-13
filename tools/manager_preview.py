"""Launch the isolated Django instance used by both manager browser suites."""
from pathlib import Path
import subprocess
import time


def start_preview(python, root, env, port, log_path, timeout=20):
    """Wait for *our* Django on_bind message before sending any HTTP request."""
    address = f"127.0.0.1:{port}"
    ready = f"Starting development server at http://{address}/"
    path = Path(log_path)
    # Each launch has its own new log. A stale message cannot mark it ready.
    with path.open("x", encoding="utf-8") as log:
        proc = subprocess.Popen(
            [python, "-u", "-m", "django", "runserver", address, "--noreload", "--no-color"],
            cwd=root, env=env, stdout=log, stderr=subprocess.STDOUT,
        )
    try:
        until = time.monotonic() + timeout
        with path.open(encoding="utf-8", errors="replace") as stream:
            partial = ""
            while time.monotonic() < until:
                if proc.poll() is not None:
                    raise RuntimeError(f"Preview exited before binding {address}. See {path.name}")
                lines = (partial + stream.read()).split("\n")
                partial = lines.pop()
                if ready in lines and proc.poll() is None:
                    return proc
                time.sleep(0.1)
        raise TimeoutError(f"Preview did not bind {address}. See {path.name}")
    except BaseException:
        stop_preview(proc)
        raise


def stop_preview(proc):
    if proc.poll() is None:
        proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
