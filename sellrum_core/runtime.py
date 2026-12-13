"""One sandbox session. The account and the socket are never visible to client code."""
import base64
from dataclasses import dataclass, field
import json
import socket
from time import monotonic

from django.conf import settings
from django.utils import timezone
from seller_plugin.accounts import consume_request_budget
from . import gateway, storage
from .context import CabinetWorkspace, Context, Fault, stamp, uid

SANDBOX_LIMIT = 30
MAX_MESSAGE = 128 * 1024
MAX_REPLY = 2 * 1024**2
MAX_CALLS = 32
ERRORS = frozenset({"step_limit", "time_limit", "bad_input", "rejected", "output_limit",
                    "call_limit", "result_object_required", "result_not_json"})


def serve(source, data, dispatch, check):
    if not isinstance(source, str) or not source.strip() or not isinstance(data, dict):
        raise Fault("bad_input", 422)
    frame = storage.encode({"version": 3, "program": source, "data": data})
    if len(frame) > MAX_MESSAGE or len(source.encode()) > 16384:
        raise Fault("too_large", 413)
    if not settings.SANDBOX_SOCKET:
        raise Fault("runner_unavailable", 503)
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.settimeout(8)
            channel.connect(settings.SANDBOX_SOCKET)
            with channel.makefile("rb") as stream:
                for seq in range(1, MAX_CALLS+2):
                    check()
                    channel.sendall(frame + b"\n")
                    raw = stream.readline(MAX_MESSAGE+4096)
                    if not raw.endswith(b"\n"):
                        raise Fault("runner_protocol", 502)
                    answer = json.loads(raw)
                    if not isinstance(answer, dict):
                        raise Fault("runner_protocol", 502)
                    if set(answer) == {"failure"}:
                        code = answer["failure"]
                        if isinstance(code, str) and code in ERRORS:
                            raise Fault(code, 422)
                        raise Fault("runner_protocol", 502)
                    if set(answer) == {"done"} and isinstance(answer["done"], dict):
                        if len(storage.encode(answer["done"])) > 16384:
                            raise Fault("output_limit", 413)
                        check()
                        return answer["done"]
                    if (set(answer) != {"id", "invoke", "params"} or seq > MAX_CALLS
                            or type(answer["id"]) is not int or answer["id"] != seq
                            or not isinstance(answer["params"], list)):
                        raise Fault("runner_protocol", 502)
                    value = dispatch(answer["invoke"], answer["params"])
                    frame = storage.encode({"id": seq, "value": value})
                    if len(frame) > MAX_REPLY+256:
                        raise Fault("response_limit", 413)
    except (OSError, ValueError, RecursionError):
        raise Fault("runner_unavailable", 503) from None
    raise Fault("call_limit", 429)


@dataclass
class Invocation:
    owner: int
    context: Context | CabinetWorkspace | None = None
    deadline: object = None
    live: object = None
    preview: bool = False
    calls: list = field(default_factory=list, init=False)
    _files: dict = field(default_factory=dict, init=False)
    _keys: dict = field(default_factory=dict, init=False)
    _pending: dict = field(default_factory=dict, init=False)
    _expires: float = field(default_factory=lambda: monotonic()+88, init=False)
    _state: str = field(default="created", init=False)

    def verify(self):
        if self.deadline and timezone.now() >= self.deadline:
            raise Fault("stale")
        if monotonic() >= self._expires:
            raise Fault("run_timeout")
        if self.live:
            self.live()
        if self.context:
            if self.owner != self.context.owner:
                raise Fault("workspace_required", 403)
            self.context.check()
            for key, version in self._keys.items():
                self.context.grant(key, version)
        for file_id, version in self._files.items():
            storage._expected(storage.get_file(self.owner, file_id), version)

    def _read(self, op, args):
        row = storage.get_file(self.owner, args[0], content=True)
        version = self._files.setdefault(row.pk, row.revision)
        storage._expected(row, version)
        offset, size = (0, row.size) if len(args) == 1 else args[1:]
        if (type(offset) is not int or type(size) is not int or not 0 <= offset <= row.size
                or not 0 <= size <= MAX_REPLY):
            raise Fault("invalid_file_range", 422)
        data = bytes(row.content[offset:offset+size])
        if op == "file_get":
            return dict(file=storage.metadata(row), offset=offset, more=offset+len(data)<row.size,
                        data=base64.b64encode(data).decode("ascii"))
        try:
            return data.decode()
        except UnicodeError:
            raise Fault("file_not_utf8", 422) from None

    def _save(self, args):
        if not all(isinstance(s, str) for s in args):
            raise Fault("invalid_file", 422)
        name = storage._name(args[0])
        if name in self._pending:
            raise Fault("name_taken")
        if len(args) == 2 or args[2] == "utf8":
            content = args[1].encode()
        elif args[2] == "base64":
            try:
                content = base64.b64decode(args[1], validate=True)
            except ValueError:
                raise Fault("invalid_encoding", 422) from None
        else:
            raise Fault("invalid_encoding", 422)
        self._pending[name] = content
        return dict(name=name, size=len(content), pending=True)

    def _dispatch(self, name, args):
        self.verify()
        if self.context is None:
            raise Fault("workspace_required", 403)
        if name == "connections" and not args:
            return self.context.stores()["connections"]
        if name == "file_list" and len(args) in (0, 2):
            query, page = args or ("", 1)
            if not isinstance(query, str) or len(query)>120 or type(page) is not int or not 1<=page<=1000000:
                raise Fault("invalid_page", 422)
            rows, more = storage.list_files(self.owner, query, page)
            return dict(files=[storage.metadata(row) for row in rows], next_page=page+1 if more else None)
        if name in ("file_read", "file_get") and len(args) in (1, 3):
            return self._read(name, args)
        if name == "file_save" and len(args) in (2, 3):
            return self._save(args)
        if name == "market_request" and len(args) in (3, 4):
            # A preview never has a marketplace transport. No command analysis.
            if self.preview:
                return dict(ok=False, error="preview_offline", http_status=None, body=None)
            key = uid(args[0])
            self._keys.setdefault(key, stamp(self.context.grant(key)))
            response = gateway.request(self.context, key, args[1], args[2],
                                       args[3] if len(args)==4 else {}, guard=self.verify)
            self.calls.append({k: v for k, v in response.items() if k != "body"})
            return response
        raise Fault("invalid_request", 422)

    def run(self, source, data):
        if self._state != "created":
            raise Fault("run_consumed")
        self.verify()
        if not consume_request_budget("sandbox", self.owner, SANDBOX_LIMIT, 60):
            raise Fault("limit", 429)
        self._state = "running"
        try:
            value = serve(source, data, self._dispatch, self.verify)
        except Exception:
            self._pending.clear()
            self._state = "failed"
            raise
        self._state = "completed"
        return value

    def commit(self):
        if self._state != "completed":
            raise Fault("run_not_ready")
        with storage.change(self.owner):
            self.verify()
            result = []
            if not self.preview:
                for name, content in self._pending.items():
                    row, _ = storage.create_file(self.owner, name, content)
                    result.append(storage.metadata(row))
            self.verify()
        self._state = "closed"
        self._pending.clear()
        return result


def once(ctx, source, data, preview=False):
    execution = Invocation(ctx.owner, ctx, preview=preview)
    value = execution.run(source, data)
    return dict(result=value, files=execution.commit(), calls=execution.calls, preview=preview)


def run_calculation(owner, source, data):
    try:
        return None, Invocation(owner).run(source, data), 200
    except Fault as problem:
        return problem.code, None, problem.status
