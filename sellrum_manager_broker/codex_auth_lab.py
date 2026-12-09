"""Adapted Octoport device authorization broker, Sellrum-only state."""
import asyncio
import contextlib
import json
import os
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path

from .codex_lab_metadata import overview
from . import codex_native_transport

VERIFY_URL = "https://auth.openai.com/codex/device"
ALLOWED = {"initialize", "initialized", "account/read", "account/login/start",
           "account/login/cancel", "account/logout", "model/list", "account/rateLimits/read",
           "thread/start", "turn/start", "turn/interrupt", "thread/unsubscribe", "thread/inject_items",
           "modelProvider/capabilities/read"}
HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
           "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY",
           "Content-Security-Policy": "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"}


class RpcError(Exception):
    pass


class Broker:
    def __init__(self, command=None, home=None):
        self.command = command or [
            "/opt/octoport-test/runtime/codex-official/bin/codex", "app-server", "--listen", "stdio://",
            "--disable", "shell_tool", "--disable", "apps", "--disable", "multi_agent",
            "--disable", "image_generation",
            "--disable", "remote_plugin", "--disable", "view_image", "--disable", "shell_snapshot",
            "--disable", "hooks", "--disable", "skill_mcp_dependency_install",
            "-c", 'web_search="disabled"', "-c", 'approval_policy="never"',
            "-c", 'sandbox_mode="read-only"', "-c", 'mcp_servers={}'
        ]
        self.home = home or "/var/lib/sellrum-manager-codex"
        self.proc = None
        self.reader = None
        self.seq = 0
        self.waiters = {}
        self.lock = asyncio.Lock()
        self.pending = None
        self.early = {}
        self.phase = "disconnected"
        self.plan = None
        self.last_start = 0.0
        self.model_context_windows = {}

    async def send(self, msg):
        if msg.get("method") not in ALLOWED:
            raise RpcError("Method not allowed")
        self.proc.stdin.write((json.dumps(msg, separators=(",", ":")) + "\n").encode())
        await self.proc.stdin.drain()

    async def call(self, method, params=None, timeout=20):
        self.seq += 1
        i = self.seq
        future = asyncio.get_running_loop().create_future()
        self.waiters[i] = future
        try:
            await self.send({"id": i, "method": method, "params": params or {}})
            return await asyncio.wait_for(future, timeout)
        finally:
            self.waiters.pop(i, None)

    def complete(self, params):
        login_id = params.get("loginId")
        if not self.pending or self.pending["loginId"] != login_id:
            if self.phase == "starting" and isinstance(login_id, str) and len(self.early) < 4:
                self.early[login_id] = params.get("success") is True
            return
        self.pending = None
        self.phase = "verifying" if params.get("success") is True else "failed"

    async def read(self):
        try:
            async for line in self.proc.stdout:
                try:
                    msg = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if not isinstance(msg, dict):
                    continue
                if codex_native_transport.notify(self, msg):
                    continue
                if "method" in msg and "id" in msg:
                    # The text-only bridge never approves commands, permissions or tools.
                    self.proc.stdin.write((json.dumps({"id": msg["id"],
                        "error": {"code": -32601, "message": "Interactive tool requests are not supported"}}) + "\n").encode())
                    await self.proc.stdin.drain()
                    continue
                if "method" not in msg and "id" in msg:
                    f = self.waiters.get(msg["id"])
                    if f and not f.done():
                        if "error" in msg:
                            # The provider's free-form error may contain private data.
                            error = msg.get("error") or {}
                            detail = error.get("message", "") if isinstance(error, dict) else ""
                            if isinstance(detail, str):
                                categories = ("dynamic tool name is reserved", "dynamic tool input schema is not supported", "duplicate dynamic tool name", "dynamic tool namespace is reserved", "dynamic tools must use either canonical or legacy format consistently", "dynamic tool name must not be empty", "invalid params", "invalid type", "unknown field", "missing field")
                                category = next((v for v in categories if v.lower() in detail.lower()), "other")
                                logging = __import__("logging")
                                logging.getLogger(__name__).warning("Codex RPC rejection category: %s", category)
                            f.set_exception(RpcError("Codex rejected the request"))
                        else:
                            f.set_result(msg.get("result", {}))
                elif msg.get("method") == "account/login/completed" and "id" not in msg:
                    self.complete(msg.get("params") or {})
        finally:
            for attr in ("_text_events","_native_step_events"):
                q = getattr(self, attr, None)
                if q is not None:
                    with contextlib.suppress(asyncio.QueueFull):
                        q.put_nowait(None)
            for f in list(self.waiters.values()):
                if not f.done():
                    f.set_exception(RpcError("Codex process stopped"))
            self.pending = None
            self.phase = "unavailable"
            self.plan = None

    def process_env(self):
        os.makedirs(self.home, mode=0o700, exist_ok=True)
        codex_home = str(Path(self.home) / "codex")
        os.makedirs(codex_home, mode=0o700, exist_ok=True)
        return {"HOME": self.home, "CODEX_HOME": codex_home, "PATH": "/usr/local/bin:/usr/bin:/bin",
                "LANG": "C.UTF-8", "SSL_CERT_FILE": "/etc/ssl/certs/ca-certificates.crt"}

    async def ready(self):
        if self.proc is not None and self.proc.returncode is None and self.reader and not self.reader.done():
            return
        self.proc = await asyncio.create_subprocess_exec(
            *self.command, cwd=self.home, env=self.process_env(), stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            limit=12*1024*1024)
        self.reader = asyncio.create_task(self.read())
        try:
            await self.call("initialize", {"clientInfo": {"name": "sellrum_manager",
                                  "title": "Sellrum Manager isolated source", "version": "0.2.0"},
                                  "capabilities": {"experimentalApi": True}})
            await self.send({"method": "initialized", "params": {}})
            await self.check_account()
        except BaseException:
            await self.close()
            raise

    async def check_account(self):
        r = await self.call("account/read", {"refreshToken": False})
        a = r.get("account")
        self.plan = None
        if isinstance(a, dict) and a.get("type") == "chatgpt":
            plan = a.get("planType")
            self.plan = plan if isinstance(plan, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,32}", plan) else None
            self.phase = "connected"
        elif a is not None:
            self.phase = "unsupported"
        elif self.phase not in ("failed", "expired", "cancelled"):
            self.phase = "disconnected"

    async def cancel_pending(self, phase):
        login = self.pending
        self.pending = None
        self.early.clear()
        self.phase = phase
        if login:
            try:
                await self.call("account/login/cancel", {"loginId": login["loginId"]})
            except (RpcError, OSError, asyncio.TimeoutError):
                await self.close()
                self.phase = phase

    def public_state(self):
        state = {"state": self.phase, "plan": self.plan}
        if self.phase == "pending" and self.pending:
            state.update({"verificationUrl": self.pending["verificationUrl"], "userCode": self.pending["userCode"],
                          "secondsRemaining": max(0, int(self.pending["deadline"] - time.monotonic()))})
        return state

    async def status(self):
        async with self.lock:
            await self.ready()
            if self.pending and time.monotonic() >= self.pending["deadline"]:
                await self.cancel_pending("expired")
            if self.phase == "verifying":
                await self.check_account()
                if self.phase != "connected":
                    self.phase = "failed"
            return self.public_state()

    async def start(self):
        async with self.lock:
            await self.ready()
            if self.pending and time.monotonic() < self.pending["deadline"]:
                return self.public_state()
            if self.pending:
                await self.cancel_pending("expired")
                await self.ready()
            if self.phase in ("connected", "verifying", "unsupported"):
                return self.public_state()
            if time.monotonic() - self.last_start < 8:
                return self.public_state()
            self.last_start = time.monotonic()
            self.phase = "starting"
            self.early.clear()
            try:
                r = await self.call("account/login/start", {"type": "chatgptDeviceCode"}, timeout=25)
                if (r.get("type") != "chatgptDeviceCode" or r.get("verificationUrl") != VERIFY_URL
                    or not isinstance(r.get("loginId"), str) or not r["loginId"]
                    or not isinstance(r.get("userCode"), str)
                    or not re.fullmatch(r"[A-Z0-9-]{4,24}", r["userCode"])):
                    raise RpcError("Unexpected device flow response")
                self.pending = {"loginId": r["loginId"], "verificationUrl": VERIFY_URL,
                                "userCode": r["userCode"], "deadline": time.monotonic() + 900}
                self.phase = "pending"
                if r["loginId"] in self.early:
                    self.complete({"loginId": r["loginId"], "success": self.early[r["loginId"]]})
                self.early.clear()
                if self.phase == "verifying":
                    await self.check_account()
                return self.public_state()
            except (RpcError, OSError, asyncio.TimeoutError):
                await self.close()
                self.phase = "failed"
                return self.public_state()

    async def cancel(self):
        async with self.lock:
            if self.pending:
                await self.cancel_pending("cancelled")
            return self.public_state()

    async def logout(self):
        async with self.lock:
            await self.ready()
            if self.pending:
                await self.cancel_pending("cancelled")
                await self.ready()
            await self.call("account/logout")
            self.plan = None
            self.phase = "disconnected"
            await self.check_account()
            return self.public_state()

    async def close(self):
        p = self.proc
        reader = self.reader
        self.proc = None
        self.reader = None
        if p is not None and p.returncode is None:
            p.terminate()
            try:
                await asyncio.wait_for(p.wait(), 5)
            except asyncio.TimeoutError:
                p.kill()
                await p.wait()
        if reader is not None:
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await reader
        self.pending = None
        self.early.clear()
