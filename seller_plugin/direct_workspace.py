"""Direct OAuth tools for the same files and Starlark runtime used by the cabinet."""

import logging
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from asgiref.sync import sync_to_async
from django.db import transaction
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from . import automation as jobs, native_attachment, permissions, work_scripts as scripts
from . import workspace, workspace_views as files, telegram
from .sandbox import run_calculation
from .market_limits import MAX_SCRIPT_PAGES
from .script_views import _summary
from .workspace_contract import EXPORT_NAME, EXPORT_LINK_SECONDS
from .workspace_mcp import register_file_tools

LOG = logging.getLogger("seller_plugin.direct_mcp")
READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)
CHANGE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False)
EXTERNAL = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True)


def file_action(owner, identity, action, fields, receipt):
    if action == "export":
        rows = workspace.export_selection(owner, fields["file_ids"])
        return {
            "download_url": files._export_link(owner, identity, rows),
            "filename": EXPORT_NAME,
            "mime_type": "application/zip",
            "expires_in_seconds": EXPORT_LINK_SECONDS,
            "files": [workspace.metadata(row) for row in rows],
        }
    if action.startswith("import_"):
        batch = action == "import_attachment_batch"
        if batch:
            docs = native_attachment.read_attachment_batch(fields["files"], receipt)
        else:
            required = {"import_png": "image/png", "import_pdf": "application/pdf"}.get(action)
            docs = [native_attachment.read_attachment(fields["file"], required, receipt)]
        with transaction.atomic():
            jobs.check_link(owner, identity)
            saved, quota = workspace.create_attachments(owner, docs)
        return {"files": saved, "quota": quota} if batch else {**saved[0], "quota": quota}
    with transaction.atomic():
        jobs.check_link(owner, identity)
        return files._dispatch(owner, action, fields)


def detail(script, full=False):
    versions = {v.state: v for v in (script.versions.all() if full else script.version_rows)}
    info = _summary(script, versions)
    info["version_counter"] = script.version_counter
    if full:
        info.update(
            versions={
                k: {"number": v.number, "source": v.source, "checked": bool(v.checked_at)}
                for k, v in versions.items()
            },
            scheduled_runs=jobs.receipts(script.ticks),
            last_run_version=script.last_run_version,
            last_run_result=script.last_run_result,
            last_run_at=script.last_run_at.isoformat() if script.last_run_at else None,
        )
    return info


def install(mcp, token_type, receipt):
    async def call(name, fn, *args):
        auth = get_access_token()
        if not isinstance(auth, token_type) or auth.subject is None:
            raise ToolError("authorization_required")
        run_id = uuid4()

        def perform():
            owner, identity = int(auth.subject), auth.identity_id
            jobs.check_link(owner, identity)
            result = fn(owner, identity, *args)
            jobs.check_link(owner, identity)
            return result

        try:
            result = await sync_to_async(perform)()
        except (
            workspace.WorkspaceProblem,
            scripts.ScriptProblem,
            permissions.AccessDenied,
            jobs.Invalid,
        ) as exc:
            code = exc.code
        except Exception as exc:
            code = "operation_failed"
            LOG.warning("request_id=%s operation=%s error=%s", run_id.hex, name, type(exc).__name__)
        else:
            await receipt(auth, run_id)
            LOG.info("request_id=%s operation=%s status=ok", run_id.hex, name)
            return {**result, "request_id": run_id.hex}
        LOG.info("request_id=%s operation=%s code=%s", run_id.hex, name, code)
        raise ToolError(f"{code}. Request ID {run_id.hex}.")

    async def file_request(action, **fields):
        return await call(action, file_action, action, fields, uuid4().hex)

    register_file_tools(mcp, file_request, READ)

    @mcp.tool(annotations=READ)
    async def list_plugin_scripts() -> dict[str, Any]:
        """List my saved scripts, slots and version numbers."""
        return await call("scripts", lambda o, i: {"scripts": [detail(s) for s in scripts.list_scripts(o)]})

    @mcp.tool(annotations=WRITE)
    async def create_custom_tool(label: str, slot: int = Field(ge=1, le=2)) -> dict[str, Any]:
        """Create my named personal script in a free slot, before saving a draft."""
        return await call("create_script", lambda o, i: detail(scripts.create_script(o, slot, label), True))

    @mcp.tool(annotations=READ)
    async def read_user_tool(script_id: UUID) -> dict[str, Any]:
        """Read the source, versions, latest result and last 20 scheduled run receipts of my script."""
        return await call("script", lambda o, i: detail(scripts.get_script(o, script_id), True))

    @mcp.tool(annotations=CHANGE)
    async def delete_user_tool(script_id: UUID, expected_version: int, confirm_label: str) -> dict[str, Any]:
        """On explicit deletion, stop and remove my script and its history. Match version_counter and exact label."""

        def remove(owner, identity):
            with transaction.atomic():
                jobs.check_link(owner, identity)
                return scripts.delete_script(owner, script_id, expected_version, confirm_label)

        return await call("delete_script", remove)

    @mcp.tool(annotations=CHANGE)
    async def update_user_tool_draft(script_id: UUID, source: str, expected_draft: int = 0) -> dict[str, Any]:
        """Save Starlark code. Use data as input and assign a dict to result. Use 0 for no draft."""
        return await call(
            "draft", lambda o, i: {"version": scripts.save_draft(o, script_id, source, expected_draft).number}
        )

    @mcp.tool(annotations=WRITE)
    async def preview_user_tool(script_id: UUID, version: int, data: dict[str, Any]) -> dict[str, Any]:
        """Check a draft on given inputs. No notifications or marketplace writes."""
        return await call(
            "preview", lambda o, i: {"result": scripts.preview_draft(o, script_id, version, data)}
        )

    @mcp.tool(annotations=CHANGE)
    async def restore_user_tool_version(
        script_id: UUID, backup_version: int, expected_draft: int = 0
    ) -> dict[str, Any]:
        """Restore backup as a draft. This does not undo past marketplace changes."""
        return await call(
            "restore",
            lambda o, i: {
                "version": scripts.restore_draft(o, script_id, backup_version, expected_draft).number
            },
        )

    @mcp.tool(annotations=READ)
    async def run_plugin_calculation(source: str, data: dict[str, Any]) -> dict[str, Any]:
        """Run Starlark once on data. Assign a dictionary to result. No external effects."""

        def calc(o, i):
            problem, result, _ = run_calculation(o, source, data)
            if problem:
                raise jobs.Invalid(problem)
            return {"result": result}

        return await call("calculation", calc)

    @mcp.tool(annotations=EXTERNAL)
    async def run_plugin_saved_calculation(
        script_id: UUID, version: int, data: dict[str, Any],
        file_id: UUID | None = None, key_id: UUID | None = None,
        max_pages: int = Field(default=1, ge=1, le=MAX_SCRIPT_PAGES, strict=True),
        previous_day_zone: str = Field(default="", max_length=64),
    ) -> dict[str, Any]:
        """Run once and save the result. A valid draft becomes current and stops the old version's schedule.
        Optional file_id loads live JSON as data.document. Optional key_id reads data.market and data.complete
        as for scheduled runs. Use data.market_fields for projection. For FBS pass since and to in data or
        specify previous_day_zone as an IANA zone. No deliveries or marketplace writes."""
        return await call(
            "run", jobs.run_saved, script_id, version, data, file_id, key_id, max_pages, previous_day_zone,
        )

    @mcp.tool(annotations=EXTERNAL)
    async def schedule_saved_calculation(
        script_id: UUID,
        version: int,
        interval_seconds: int = Field(ge=10, le=31622400),
        inputs: dict[str, Any] = Field(default_factory=dict),
        start_at: datetime | None = None,
        expected_revision: int = 0,
        notify_telegram: bool = False,
        file_id: UUID | None = None,
        key_id: UUID | None = None,
        max_runs: int | None = Field(default=None, ge=1, le=1000000),
        max_pages: int = Field(default=1, ge=1, le=MAX_SCRIPT_PAGES, strict=True),
        previous_day_zone: str = Field(default="", max_length=64),
        archive_result: bool = Field(default=False, strict=True),
    ) -> dict[str, Any]:
        """Start or replace recurring runs. Use current schedule revision to replace, 0 to create.
        First run after interval or start_at with timezone. Inputs include sequence, previous (result.next),
        scheduled_at, optional live JSON document, optional market (Ozon campaigns, WB or FBS page).
        Set inputs.market_fields to select required columns within the input limit. For FBS include since and to. Check complete. To notify linked Telegram, opt in and set result.telegram.
        Reads up to max_pages per preview or attempt. complete=false means more pages exist.
        For FBS use previous_day_zone (e.g. Asia/Almaty) instead of fixed dates for the previous calendar day.
        archive_result=true saves each successful result as a separate JSON file against the shared quota.
        Runs continue without the chat. No marketplace writes.
        Optional max_runs limits attempted runs, including errors. Use 1 for a one-time scheduled run.
        """
        return await call(
            "schedule",
            jobs.schedule,
            script_id,
            version,
            interval_seconds,
            inputs,
            start_at,
            expected_revision,
            notify_telegram,
            file_id,
            key_id,
            max_runs, max_pages, previous_day_zone, archive_result,
        )

    @mcp.tool(annotations=READ)
    async def list_scheduled_calculations() -> dict[str, Any]:
        """List this connection's schedules and their revisions."""
        return await call(
            "schedules", lambda o, i: {"schedules": [jobs.describe(j) for j in jobs.scoped(o, i)]}
        )

    @mcp.tool(annotations=READ)
    async def read_scheduled_calculation(schedule_id: UUID) -> dict[str, Any]:
        """Read recorded timestamps, result hashes and delivery status for the last 20 runs."""
        return await call("history", lambda o, i: jobs.describe(jobs.lookup(o, i, schedule_id), True))

    @mcp.tool(annotations=CHANGE)
    async def stop_scheduled_calculation(schedule_id: UUID, revision: int) -> dict[str, Any]:
        """Stop future ticks of this exact schedule revision."""
        return await call("stop", jobs.stop, schedule_id, revision)

    @mcp.tool(annotations=READ)
    async def get_cloud_event_status() -> dict[str, Any]:
        """List this connection's live subscriptions and last 20 deliveries. Received means webhook receipt only."""
        return await call("cloud_status", jobs.cloud_status)

    @mcp.tool(annotations=READ)
    async def get_telegram_connection_status() -> dict[str, Any]:
        """Check if Telegram is linked. Never request account codes in chat."""
        return await call("telegram_status", lambda o, i: telegram.status(o))

    @mcp.tool(annotations=EXTERNAL)
    async def send_telegram_notification(
        request_key: UUID, text: str = Field(min_length=1, max_length=4096), file_id: UUID | None = None
    ) -> dict[str, Any]:
        """Deliver a message or a workspace file to my linked Telegram. Reuse request_key on retries."""
        return await call("telegram", telegram.send, request_key, text, file_id)

    # FastMCP normally drops unknown fields. Reject them before resolving a recipient.
    for name in (
        "send_telegram_notification",
        "run_plugin_saved_calculation",
        "schedule_saved_calculation",
        "stop_scheduled_calculation",
        "delete_user_tool",
    ):
        tool = mcp._tool_manager.get_tool(name)
        args = tool.fn_metadata.arg_model
        args.model_config.update(extra="forbid", hide_input_in_errors=True)
        args.model_rebuild(force=True)
        tool.parameters["additionalProperties"] = False
