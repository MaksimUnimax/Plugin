"""SR15-210. Inspect the panel served over local OAuth MCP. No browser claims.

Run --baseline on 208 and --check on 210 in two isolated KZ trees.
Supply a temporary path for the normalized tools/list comparison.
"""

import asyncio
import json
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path

import probe_workspace_quota as p

OPEN = "open_workspace_transfer"
URI = "ui://sellrum/original-v{}.html"


class Form(HTMLParser):
    def __init__(self):
        super().__init__()
        self.fields = []
        self.buttons = []

    def handle_starttag(self, tag, attrs):
        if tag == "input":
            self.fields.append(dict(attrs))
        if tag == "button":
            self.buttons.append(dict(attrs))


def inspect_panel(html):
    form = Form()
    form.feed(html)
    (field,) = form.fields
    assert (field["type"], field["id"]) == ("file", "picker")
    assert not {"disabled", "hidden", "accept", "style", "multiple"} & field.keys(), (
        "native chooser unavailable"
    )
    (confirm,) = form.buttons
    assert (
        confirm["id"] == "go" and "disabled" in confirm and confirm["type"] == "button"
    )
    assert "#picker{display:block" in html and "control.replaceWith(picker)" in html
    script = html.split("<script>")[1].split("</script>")[0]
    assert all(x not in script for x in (".click(", ".showPicker(", ".preventDefault("))
    assert 'picker.addEventListener("change", selectionChanged)' in script
    assert 'picker.addEventListener("cancel", selectionChanged)' in script
    selected = script.split("function selectionChanged()")[1].split(
        "async function hash"
    )[0]
    assert "go.disabled = !selected" in selected
    assert not any(x in selected for x in ("send(", "ask(", "fetch(", "transfer("))
    assert "await send(selected)" in script.split("go.onclick =")[1]
    subprocess.run(["node", "--check"], input=script, text=True, check=True)


async def inspect_server(api, baseline, save):
    methods = (await p.rpc(api, "tools/list", {}))["tools"]
    commands = {v["name"]: v for v in methods}
    assert len(commands) == len(methods)
    meta = commands[OPEN]["_meta"]
    expected = URI.format(1 if save else 2)
    assert (
        meta["ui"].pop("resourceUri") == meta.pop("openai/outputTemplate") == expected
    )
    if save:
        baseline.write_text(json.dumps(commands))
        return
    assert commands == json.loads(baseline.read_text())
    pages = []
    for uri in (expected, URI.format(1)):
        (page,) = (await p.rpc(api, "resources/read", {"uri": uri}))["contents"]
        assert page["uri"] == uri and page["mimeType"] == "text/html;profile=mcp-app"
        assert page["_meta"]["ui"]["csp"]["connectDomains"] == [p.origin]
        assert "__SELLRUM_ORIGIN__" not in page["text"] and p.origin in page["text"]
        inspect_panel(page["text"])
        pages.append(page["text"])
    assert pages[0] == pages[1]
    print("210-A:", len(commands), "tool definitions retained, native control, v2 + v1")
    assert await p.WorkspaceFile.objects.acount() == 0
    opened = await p.rpc(api, "tools/call", {"name": OPEN, "arguments": {}})
    assert not opened.get("isError")
    data = opened["structuredContent"]
    assert data["mode"] == "upload" and opened["_meta"]["sellrumProof"]
    assert await p.WorkspaceFile.objects.acount() == 0
    print("210-B:", data["request_id"], "panel opened, files 0 -> 0, JS syntax OK")


async def main():
    life = p.ApplicationCommunicator(p.application, {"type": "lifespan"})
    await life.send_input({"type": "lifespan.startup"})
    assert (await life.receive_output())["type"] == "lifespan.startup.complete"
    try:
        async with p.client() as c, p.client() as api:
            await p.login(c, 1)
            await p.mcp_auth(c, api)
            await inspect_server(api, Path(sys.argv[2]), sys.argv[1] == "--baseline")
    finally:
        await life.send_input({"type": "lifespan.shutdown"})
        assert (await life.receive_output())["type"] == "lifespan.shutdown.complete"


if __name__ == "__main__":
    assert len(sys.argv) == 3 and sys.argv[1] in ("--baseline", "--check")
    p.setup()
    asyncio.run(main())
