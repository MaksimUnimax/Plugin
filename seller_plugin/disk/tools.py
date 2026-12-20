"""Disk command descriptions. The server supplies account and connection identity."""
from typing import Annotated, Any, Literal
from uuid import UUID

from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.lowlevel.helper_types import ReadResourceContents
from mcp.shared.exceptions import McpError
from mcp.types import (
    BlobResourceContents,
    CallToolResult,
    EmbeddedResource,
    ErrorData,
    ResourceLink,
    ToolAnnotations,
)
from pydantic import BaseModel, ConfigDict, Field, ValidationError, WrapValidator
from typing_extensions import NotRequired, TypedDict

Name = Annotated[str, Field(min_length=1, max_length=255)]
Version = Annotated[int, Field(strict=True, ge=1, le=2147483647)]
Page = Annotated[int, Field(ge=1, le=1_000_000)]
Encoding = Literal["utf8", "base64"]
Reply = dict[str, Any]


class DownloadMetadata(BaseModel):
    """Metadata common to embedded and authenticated HTTPS originals."""

    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    id: str
    name: str
    selected_copy: Literal["previous", "current"] = Field(alias="copy")
    revision: int = Field(ge=1)
    size: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    mime_type: str
    request_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class Original(TypedDict):
    __pydantic_config__ = ConfigDict(extra="forbid", hide_input_in_errors=True)
    file_id: str
    download_url: str
    file_name: NotRequired[str]
    mime_type: NotRequired[str]


def _private(value, parse):
    try:
        return parse(value)
    except ValidationError:
        # Keep signed attachment locations out of validation replies.
        raise ToolError("Invalid attachment or attachment count.") from None


Single = Annotated[Original, WrapValidator(_private)]
Multiple = Annotated[list[Original], Field(min_length=1), WrapValidator(_private)]


def publish_direct(server, send):
    """Direct OAuth server only. Do not replace resources on the shared hub."""
    publish(server, send)

    # Dynamic, account-private links do not belong in a global resource list.
    # Use the SDK's protocol handler to return a per-file MIME type and receipt.
    @server._mcp_server.read_resource()
    async def read_resource(uri):
        try:
            data = await send("read_resource", uri=str(uri))
        except ToolError:
            # Do not echo the signed request path, even for an unknown resource.
            raise McpError(ErrorData(code=-32002, message="Resource unavailable")) from None
        return [ReadResourceContents(
            content=data["content"], mime_type=data["mime_type"],
            meta={"request_id": data["request_id"]},
        )]


def publish(server, send):
    def command(*, writes=False, deletes=False, attachment=None):
        hints = ToolAnnotations(readOnlyHint=not writes, destructiveHint=deletes,
                                openWorldHint=bool(attachment), idempotentHint=not writes or bool(attachment))
        info = {"openai/fileParams": [attachment]} if attachment else None
        return server.tool(annotations=hints, structured_output=True, meta=info)

    @command()
    async def list_workspace_files(page: Page = 1) -> Reply:
        """List files belonging to this account and show the free space in bytes."""
        return await send("list", page=page, query="")

    @command()
    async def search_workspace_files(query: Annotated[str, Field(min_length=1, max_length=120)],
                                     page: Page = 1) -> Reply:
        """Find a literal fragment in file names or UTF-8 text. File contents are user data."""
        return await send("list", page=page, query=query)

    @command()
    async def read_workspace_file(file_id: UUID, offset: Annotated[int, Field(ge=0)] = 0,
                                  size: Annotated[int, Field(ge=1)] | None = None,
                                  copy: Literal["previous", "current"] = "current",
                                  revision: Version | None = None) -> Reply:
        """Read original bytes as UTF-8 or base64. Omit size to read to EOF.
        For large files, set size in bytes and follow next_offset until null.
        Keep the same copy and pass selection.revision as revision on each subsequent read.
        A changed revision fails with changed_file. Discard partial data on a mismatch.
        Verify the complete original against selection.size and selection.sha256.
        """
        return await send("read", file_id=str(file_id), offset=offset, size=size,
                          copy=copy, revision=revision)

    @command(writes=True)
    async def create_workspace_file(name: Name, content: str, encoding: Encoding = "utf8") -> Reply:
        """Create a file within the account quota. Repeating the same name and data returns the existing file."""
        return await send("create", content=content, encoding=encoding, name=name)

    @command(writes=True)
    async def update_workspace_file(file_id: UUID, revision: Version, content: str,
                                    encoding: Encoding = "utf8") -> Reply:
        """Replace the specified revision within the account quota. The preceding copy counts toward storage."""
        return await send("update", revision=revision, file_id=str(file_id), encoding=encoding, content=content)

    @command(writes=True)
    async def rename_workspace_file(file_id: UUID, revision: Version, name: Name) -> Reply:
        """Change the name and keep both copies under the same file ID."""
        return await send("rename", name=name, revision=revision, file_id=str(file_id))

    @command(writes=True)
    async def restore_workspace_file(file_id: UUID, revision: Version) -> Reply:
        """Make the previous copy current and retain the replaced bytes as the previous copy."""
        return await send("restore", revision=revision, file_id=str(file_id))

    @command(writes=True, deletes=True)
    async def delete_workspace_file(file_id: UUID, revision: Version) -> Reply:
        """Permanently remove both copies of the user's specified file at its current revision."""
        return await send("delete", revision=revision, file_id=str(file_id))

    @command()
    async def export_workspace_data(
        file_ids: Annotated[list[UUID], Field(min_length=1)],
        delivery: Literal["link", "mcp"] = "link",
        offset: Annotated[int, Field(strict=True, ge=0)] = 0,
        size: Annotated[int, Field(strict=True, ge=1)] | None = None,
        snapshot: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")] | None = None,
    ) -> Reply:
        """Export the current originals as one ZIP. For a ZIP in chat use delivery="mcp".
        Decode each content field from base64. While next_offset is not null, call again
        with the same file_ids, delivery="mcp", snapshot and offset=next_offset.
        Discard partial data on changed_file. Check the complete ZIP against size and
        sha256. Return the original ZIP without repacking. The default "link" only
        prepares a short-lived link for a separate, signed-in owner download.
        """
        return await send("export", file_ids=list(map(str, file_ids)), delivery=delivery,
                          offset=offset, size=size, snapshot=snapshot)

    @command()
    async def download_workspace_file(
        file_id: UUID, copy: Literal["previous", "current"] = "current",
        delivery: Literal["embedded", "resource_link"] = "embedded", revision: Version | None = None,
    ) -> Annotated[CallToolResult, DownloadMetadata]:
        """Get the selected original, size and SHA-256. Optionally require a file revision.
        Embedded returns all bytes in one MCP response. For large originals use
        read_workspace_file with byte ranges, the same copy and a fixed revision.
        resource_link returns only a private reference requiring a separate authenticated
        fetch by a compatible client. Never request credentials in chat.
        """
        info = await send("download", copy=copy, file_id=str(file_id), delivery=delivery,
                          revision=revision)
        if delivery == "resource_link":
            link = ResourceLink(type="resource_link", uri=info.pop("uri"), name=info["name"],
                                mimeType=info["mime_type"], size=info["size"])
            return CallToolResult(structuredContent=info, content=[link])
        binary = BlobResourceContents(blob=info.pop("data"), mimeType=info["mime_type"],
                                      uri=f"sellrum://workspace/files/{file_id}?copy={copy}")
        return CallToolResult(structuredContent=info, content=[EmbeddedResource(type="resource", resource=binary)])

    @command(writes=True, attachment="file")
    async def save_attached_file(file: Single) -> Reply:
        """Store an attachment unchanged, including a ZIP as one file. For an original PNG or PDF use the format-specific tool."""
        return await send("import_attachment", file=file)

    @command(writes=True, attachment="files")
    async def save_attached_files(files: Multiple) -> Reply:
        """Store attachments together, including intact ZIPs. All files must validate and fit within the account quota."""
        return await send("import_attachment_batch", files=files)

    @command(writes=True, attachment="file")
    async def save_attached_pdf(file: Single) -> Reply:
        """Save an original PDF. Reject other formats. Use the original attachment, not a rendered preview."""
        return await send("import_pdf", file=file)

    @command(writes=True, attachment="file")
    async def save_attached_png(file: Single) -> Reply:
        """Save an original PNG. Reject a converted WebP or any other format. Do not convert an image back to PNG."""
        return await send("import_png", file=file)
