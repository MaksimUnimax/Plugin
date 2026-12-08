"""Prepare a private Hub release copy that accepts a tool registrar."""

from pathlib import Path
import sys


def extend(path: Path) -> None:
    original = path.read_text()
    signature = "def build_app(registry, auth, *, http=None, oauth_http=None, monitor=True, probe=None):"
    start_app = "    app = mcp.streamable_http_app()"
    if original.count(signature) != 1 or original.count(start_app) != 1:
        raise ValueError("The Hub router source differs from the supported release")
    updated = original.replace(
        signature, "def build_app(registry, auth, *, http=None, oauth_http=None, monitor=True, probe=None, register_tools=None):",
    ).replace(start_app, "    if register_tools is not None:\n        register_tools(mcp, operations)\n\n" + start_app)
    path.write_text(updated)


if __name__ == "__main__":
    extend(Path(sys.argv[1]))
