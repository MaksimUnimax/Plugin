"""Structured MCP results shared by the direct and Stage permission lookups."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel


class KeyPermissions(BaseModel):
    provider: Literal["ozon_seller", "ozon_performance", "wb"]
    label: str
    key_revision: int
    authority: Literal["marketplace_key"]
    services: list[str]


class PermissionsReport(BaseModel):
    connections: list[KeyPermissions]
    request_id: str


class ScopedKeyPermissions(KeyPermissions):
    key_id: UUID
    current: bool


class ScopedPermissionsReport(BaseModel):
    connections: list[ScopedKeyPermissions]
    request_id: str
