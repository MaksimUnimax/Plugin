"""Authenticated HTTP transport for the isolated Stage hub."""

import httpx
from mcp.server.fastmcp.exceptions import ToolError

from .disk.tools import publish
from .workspace_contract import MAX_EXPORT_FILES, MAX_NATIVE_ATTACHMENTS


def register_workspace(mcp, cabinet_port, service_token, issuer):
    from infra.mcp_hub.server import LOG, REQUEST_ID, principal

    endpoint = f"http://127.0.0.1:{cabinet_port}/internal/stage/workspace/"
    errors = {
        "stage_link_required": "Connect ChatGPT in your Plugin cabinet.",
        "file_in_use": "This file is referenced by saved work.",
        "file_missing": "File unavailable for this account.",
        "quota_exceeded": "Workspace quota exceeded.",
        "file_too_large": "File exceeds the size limit for this tool.",
        "changed_file": "File revision changed. Read the current revision.",
        "name_taken": "This workspace already has a file with that name.",
        "bad_name": "Use a filename without a directory or control characters.",
        "attachment_batch_size": f"Attach between 2 and {MAX_NATIVE_ATTACHMENTS} files.",
        "attachment_not_png": "Attach the original PNG file.",
        "attachment_not_jpeg": "Attach the original JPEG file.",
        "attachment_not_webp": "Attach the original WebP file.",
        "attachment_not_pdf": "Attach the original PDF file.",
        "attachment_not_xlsx": "Attach the original Excel workbook in XLSX format.",
        "attachment_not_docx": "Attach the original Word document in DOCX format.",
        "attachment_not_pptx": "Attach the original PowerPoint presentation in PPTX format.",
        "attachment_not_text": "Attach the original Unicode text file.",
        "attachment_not_json": "Attach a valid original JSON file.",
        "attachment_type_unsupported": "This attachment format is not supported.",
        "attachment_source_not_allowed": "The attachment source is not enabled for this tool.",
        "attachment_link_unavailable": "Attach the original file again to obtain a fresh link.",
        "attachment_download_failed": "The original attachment could not be downloaded.",
        "no_previous": "No previous copy is available.",
        "invalid_export_selection": f"Select 1 to {MAX_EXPORT_FILES} distinct file IDs.",
        "export_too_large": "The selected files exceed the total size limit for ZIP downloads.",
        "invalid_request": "Invalid workspace request.",
    }

    async def request(action, **fields):
        receipt = REQUEST_ID.get()
        try:
            async with httpx.AsyncClient(timeout=12, trust_env=False, follow_redirects=False) as client:
                response = await client.post(endpoint, headers={
                    "Authorization": f"Bearer {service_token}",
                    "X-Plugin-Stage-Issuer": issuer,
                    "X-Plugin-Stage-Subject": principal(),
                    "X-Plugin-Request-ID": receipt,
                }, json={"action": action, **fields})
            body = response.json()
            if response.is_error and isinstance(body, dict):
                code = body.get("error")
                if isinstance(code, str) and code in errors:
                    LOG.info("request_id=%s workspace=%s outcome=%s", REQUEST_ID.get(), action, code)
                    suffix = f" Request ID {receipt}." if action.startswith("import_") else ""
                    raise ToolError(errors[code] + suffix)
            response.raise_for_status()
            if not isinstance(body, dict):
                raise ValueError("Invalid workspace reply")
            LOG.info("request_id=%s workspace=%s completed", receipt, action)
            return {**body, "request_id": receipt}
        except (ValueError, httpx.HTTPError) as error:
            LOG.info("request_id=%s workspace=%s unavailable=%s", REQUEST_ID.get(), action, type(error).__name__)
            raise ToolError("Workspace unavailable.") from None

    publish(mcp, request)
