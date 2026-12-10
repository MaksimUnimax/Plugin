"""Structured MCP results shared by the direct and Stage permission lookups."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel


class KeyPermissions(BaseModel):
    provider: Literal["ozon_seller", "ozon_performance", "wb"]
    label: str
    read: list[str]
    write_capabilities: list[str]
    write_state: Literal["verified", "read_only", "unknown"]
    consent_state: Literal["granted", "not_granted", "revoked", "not_applicable"]
    edit: list[str]


class PermissionsReport(BaseModel):
    connections: list[KeyPermissions]
    request_id: str


class ScopedKeyPermissions(KeyPermissions):
    key_id: UUID


class ScopedPermissionsReport(BaseModel):
    connections: list[ScopedKeyPermissions]
    request_id: str
