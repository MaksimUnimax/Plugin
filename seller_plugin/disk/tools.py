"""Disk command descriptions. The server supplies account and connection identity."""
from typing import Annotated, Any, Literal
from uuid import UUID

from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import BlobResourceContents, CallToolResult, EmbeddedResource, ToolAnnotations
from pydantic import ConfigDict, Field, ValidationError, WrapValidator
from typing_extensions import NotRequired, TypedDict

from ..workspace_contract import MAX_EXPORT_FILES, MAX_NATIVE_ATTACHMENTS

Name = Annotated[str, Field(min_length=1, max_length=255)]
Version = Annotated[int, Field(strict=True, ge=1, le=2147483647)]
Page = Annotated[int, Field(ge=1, le=1_000_000)]
Content = Annotated[str, Field(max_length=174764)]
Encoding = Literal["utf8", "base64"]
Reply = dict[str, Any]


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
Multiple = Annotated[list[Original], Field(min_length=2, max_length=MAX_NATIVE_ATTACHMENTS),
                     WrapValidator(_private)]


def publish(server, send):
    def command(*, writes=False, destructive=False, attachment=None, binary=False):
        # The attachment source is a private ChatGPT file, never an arbitrary URL.
        hints = ToolAnnotations(readOnlyHint=not writes, destructiveHint=destructive,
                                openWorldHint=False, idempotentHint=not writes or bool(attachment))
        info = {"openai/fileParams": [attachment]} if attachment else None
        return server.tool(annotations=hints, structured_output=not binary, meta=info)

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
    async def read_workspace_file(file_id: UUID, offset: Annotated[int, Field(ge=0, le=8388608)] = 0,
                                  size: Annotated[int, Field(ge=1, le=16384)] = 16384) -> Reply:
        """Read bytes as UTF-8 or base64. Continue at next_offset until it is null."""
        return await send("read", file_id=str(file_id), offset=offset, size=size)

    @command(writes=True)
    async def create_workspace_file(name: Name, content: Content, encoding: Encoding = "utf8") -> Reply:
        """Create a file of up to 128 KiB. Repeating the same name and data returns the existing file."""
        return await send("create", content=content, encoding=encoding, name=name)

    @command(writes=True, destructive=True)
    async def update_workspace_file(file_id: UUID, revision: Version, content: Content,
                                    encoding: Encoding = "utf8") -> Reply:
        """Replace up to 128 KiB at this revision. Keep the current bytes as the previous copy,
        discarding any older copy. Both retained copies use storage."""
        return await send("update", revision=revision, file_id=str(file_id), encoding=encoding, content=content)

    @command(writes=True, destructive=True)
    async def rename_workspace_file(file_id: UUID, revision: Version, name: Name) -> Reply:
        """Change the name and keep both copies under the same file ID."""
        return await send("rename", name=name, revision=revision, file_id=str(file_id))

    @command(writes=True, destructive=True)
    async def restore_workspace_file(file_id: UUID, revision: Version) -> Reply:
        """Make the previous copy current and retain the replaced bytes as the previous copy."""
        return await send("restore", revision=revision, file_id=str(file_id))

    @command(writes=True, destructive=True)
    async def delete_workspace_file(file_id: UUID, revision: Version) -> Reply:
        """Permanently remove both copies of the user's specified file at its current revision."""
        return await send("delete", revision=revision, file_id=str(file_id))

    @command()
    async def export_workspace_data(file_ids: Annotated[list[UUID], Field(min_length=1, max_length=MAX_EXPORT_FILES)]) -> Reply:
        """Prepare a short-lived ZIP link for the selected revisions. The owner signs in to download it."""
        return await send("export", file_ids=list(map(str, file_ids)))

    @command(binary=True)
    async def download_workspace_file(file_id: UUID, copy: Literal["previous", "current"] = "current") -> CallToolResult:
        """Download either copy as a binary resource with SHA-256, up to 128 KiB."""
        info = await send("download", copy=copy, file_id=str(file_id))
        binary = BlobResourceContents(blob=info.pop("data"), mimeType=info["mime_type"],
                                      uri=f"sellrum://workspace/files/{file_id}?copy={copy}")
        return CallToolResult(structuredContent=info, content=[EmbeddedResource(type="resource", resource=binary)])

    @command(writes=True, attachment="file")
    async def save_attached_file(file: Single) -> Reply:
        """Store an original ChatGPT attachment without converting its bytes."""
        return await send("import_attachment", file=file)

    @command(writes=True, attachment="files")
    async def save_attached_files(files: Multiple) -> Reply:
        """Store two to four original ChatGPT attachments together. All files must fit and validate."""
        return await send("import_attachment_batch", files=files)

    @command(writes=True, attachment="file")
    async def save_attached_pdf(file: Single) -> Reply:
        """Import an attached PDF as an unmodified file."""
        return await send("import_pdf", file=file)

    @command(writes=True, attachment="file")
    async def save_attached_png(file: Single) -> Reply:
        """Import an attached PNG as an unmodified file."""
        return await send("import_png", file=file)
