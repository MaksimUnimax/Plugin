"""An invocation owns its capability checks and deferred account writes."""
from dataclasses import dataclass, field
import json
import socket
from time import monotonic

from django.conf import settings
from django.utils import timezone
from seller_plugin.accounts import consume_request_budget
from . import gateway, storage
from .context import Context, Fault, stamp, uid

SANDBOX_LIMIT = 30
MAX_INPUT = 128 * 1024
MAX_REPLY = 2 * 1024**2


@dataclass
class Invocation:
    owner: int
    context: Context | None = None
    deadline: object = None
    live: object = None
    preview: bool = False
    keys: dict = field(default_factory=dict)
    files: dict = field(default_factory=dict)
    outputs: dict = field(default_factory=dict)
    calls: list = field(default_factory=list)
    started: float = field(default_factory=monotonic)

    def verify(self):
        if self.deadline and timezone.now() >= self.deadline:
            raise Fault("stale")
        if monotonic()-self.started > 88:
            raise Fault("run_timeout")
        if self.live:
            self.live()
        if self.context:
            self.context.check()
            for key, revision in self.keys.items():
                self.context.grant(key, revision)
        for file_id, revision in self.files.items():
            storage._expected(storage.get_file(self.owner, file_id), revision)

    def call(self, name, args):
        self.verify()
        if not self.context or not isinstance(args, list):
            raise Fault("workspace_required", 403)
        if name == "market" and len(args)==3 and isinstance(args[1], str):
            key, path, params = args
            key = str(uid(key))
            self.keys.setdefault(key, stamp(self.context.grant(key)))
            result = gateway.read(self.context, key, path, params, guard=self.verify)
            self.calls.append({k: v for k, v in result.items() if k != "body"})
            return result["body"]
        if name == "file_read" and len(args) in (1, 3):
            row = storage.get_file(self.owner, args[0], content=True)
            self.files.setdefault(str(row.pk), row.revision)
            storage._expected(row, self.files[str(row.pk)])
            start, size = (0, row.size) if len(args)==1 else args[1:]
            if any(type(n) is not int or n < 0 for n in (start, size)) or size > MAX_REPLY:
                raise Fault("invalid_file_range", 422)
            try:
                return bytes(row.content[start:start+size]).decode()
            except UnicodeError:
                raise Fault("file_not_utf8", 422) from None
        if name == "file_save" and len(args)==2 and all(isinstance(s,str) for s in args):
            filename = storage._name(args[0])
            if filename in self.outputs:
                raise Fault("name_taken")
            data = args[1].encode()
            self.outputs[filename] = data
            return {"name":filename, "size":len(data), "pending":True}
        raise Fault("invalid_request", 422)

    def commit(self):
        self.verify()
        if self.preview:
            return []
        return [storage.metadata(storage.create_file(self.owner, name, blob)[0])
                for name, blob in self.outputs.items()]

    def run(self, source, data):
        if not isinstance(source, str) or not source or not isinstance(data, dict):
            raise Fault("bad_input", 422)
        if not consume_request_budget("sandbox", self.owner, SANDBOX_LIMIT, 60):
            raise Fault("limit", 429)
        self.verify()
        try:
            frame = storage.encode(dict(protocol=2, source=source, input=data))
            if len(frame)>MAX_INPUT or len(source.encode())>16384:
                raise Fault("too_large", 422)
            with socket.socket(socket.AF_UNIX) as sock:
                sock.settimeout(7)
                sock.connect(settings.SANDBOX_SOCKET)
                with sock.makefile("rb") as stream:
                    for _ in range(33):
                        sock.sendall(frame+b"\n")
                        line = stream.readline(MAX_INPUT+2048)
                        if not line.endswith(b"\n"):
                            raise Fault("runner_unavailable", 503)
                        msg = json.loads(line)
                        if not isinstance(msg, dict):
                            raise Fault("runner_protocol", 503)
                        if "call" in msg:
                            frame = storage.encode(self.call(msg["call"], msg.get("args")))
                            if len(frame)>MAX_REPLY:
                                raise Fault("response_limit", 413)
                        elif set(msg)=={"result"} and isinstance(msg["result"], dict):
                            self.verify()
                            return msg["result"]
                        else:
                            error = msg.get("error")
                            raise Fault(error if error in {"step_limit","output_limit","result_object_required",
                                                           "result_not_json","bad_input"} else "rejected",422)
        except (ValueError, RecursionError, OSError):
            raise Fault("unavailable", 503) from None
        raise Fault("call_limit", 429)


def run_calculation(owner, source, data):
    try:
        return None, Invocation(owner).run(source, data), 200
    except Fault as problem:
        return problem.code, None, problem.status


def once(ctx, source, data):
    run = Invocation(ctx.owner, ctx)
    result = run.run(source, data)
    with storage.change(ctx.owner):
        files = run.commit()
    return dict(result=result, files=files, calls=run.calls)
