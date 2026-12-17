"""Pydantic request/response models for Hexaqueue Dashboard authentication."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, SecretStr


class LoginRequest(BaseModel):
    """Dashboard credential login payload.

    Notes/Architectural Intent:
        Uses `SecretStr` so credentials are redacted in repr/logs and only
        unwrapped transiently during constant-time hash verification.
    """

    username: str = Field(
        ..., min_length=1, description="Principal username (e.g. rjdw)"
    )
    password: SecretStr = Field(
        ..., min_length=1, description="Web/API credential secret (redacted in logs)"
    )
    device_label: str | None = Field(
        default=None,
        max_length=256,
        description="Optional non-secret workstation/hostname label for CLI sessions",
    )
    os_name: str | None = Field(
        default=None,
        max_length=128,
        description="Optional client operating system label",
    )


class PrincipalUpsertRequest(BaseModel):
    """Admin request payload to create or update an RBAC principal in the policy store.

    Notes/Architectural Intent:
        Requires a pre-derived PBKDF2 hash (`hashed_secret`) so plaintext
        secrets are never transmitted to or logged by RBAC management endpoints.
    """

    principal_id: str = Field(..., min_length=1, description="Unique principal name")
    hashed_secret: str = Field(
        ..., min_length=1, description="Pre-derived PBKDF2 password or token hash"
    )
    roles: list[str] = Field(
        default_factory=lambda: ["guest"],
        description="Assigned RBAC roles (defaults to ['guest'])",
    )
    permissions: list[str] = Field(
        default_factory=list,
        description="Optional fine-grained permission grants",
    )
    is_active: bool = Field(default=True, description="Whether principal is active")


class PrincipalSummaryResponse(BaseModel):
    """Sanitized RBAC principal summary (never exposes credential hashes)."""

    principal_id: str
    roles: list[str]
    permissions: list[str]
    is_active: bool


class RotatePasswordRequest(BaseModel):
    """Request payload for self-service password rotation.

    Notes/Architectural Intent:
        Uses SecretStr for both current and new credentials so plaintext values
        are masked in Pydantic representations and never written to logs.
    """

    username: str = Field(..., min_length=1, description="Principal username")
    current_secret: SecretStr = Field(
        ..., min_length=1, description="Existing password or token"
    )
    new_secret: SecretStr = Field(
        ..., min_length=1, description="Replacement password or token"
    )


class ExternalIdentityResponse(BaseModel):
    """Sanitized external identity link summary (never exposes OAuth tokens)."""

    provider: str
    external_id: str
    external_login: str
    linked_at: str


class DeviceFlowPollRequest(BaseModel):
    """Transient device code submitted to complete OAuth Device Flow linking."""

    device_code: str = Field(..., min_length=1, description="Provider device code")


class AuthStatusResponse(BaseModel):
    """Authenticated principal metadata returned by auth endpoints.

    Notes/Architectural Intent:
        Exposes resolved identity and RBAC role flags without leaking secrets.
    """

    user_id: str = Field(..., description="Authenticated principal identifier")
    roles: list[str] = Field(default_factory=list, description="Assigned RBAC roles")
    effective_roles: list[str] = Field(
        default_factory=list, description="Effective roles after bitmask implications"
    )
    role_mask: int = Field(default=0, description="Compiled Role(IntFlag) bitmask")
    permissions: list[str] = Field(
        default_factory=list, description="Granted dot-notation permissions"
    )
    is_admin: bool = Field(
        default=False, description="True if principal holds admin role"
    )
    access_token: str | None = Field(
        default=None, description="Bearer JWT returned on login"
    )
    token_type: str = Field(default="bearer", description="Token scheme")


class ApiTokenCreateRequest(BaseModel):
    """Request payload to issue a scoped service/bot API token."""

    name: str = Field(..., min_length=1, max_length=128)
    principal_id: str | None = Field(
        default=None, description="Target principal (admin-only; defaults to caller)"
    )
    permissions: list[str] = Field(
        default_factory=lambda: ["runs.submit", "jobs.read.own"],
        description="Explicit dot-notation permission subset",
    )
    allowed_queues: list[str] = Field(default_factory=list)
    allowed_templates: list[str] = Field(default_factory=list)
    max_concurrency: int | None = Field(default=None, ge=1)
    ttl_hours: int | None = Field(default=720, ge=1, le=8760)


class ApiTokenSummaryResponse(BaseModel):
    """Non-secret metadata for a scoped API token."""

    token_id: str
    principal_id: str
    name: str
    token_prefix: str
    permissions: list[str]
    allowed_queues: list[str]
    allowed_templates: list[str]
    max_concurrency: int | None
    expires_at: str | None
    created_at: str
    revoked_at: str | None
    is_active: bool


class ApiTokenCreateResponse(ApiTokenSummaryResponse):
    """Response returned once on token creation containing the raw secret."""

    raw_token: str


class AuditLogEntryResponse(BaseModel):
    """Serialized audit ledger record."""

    event_id: str
    timestamp: str
    actor_id: str
    action: str
    resource_type: str
    resource_id: str
    outcome: str
    reason: str
    metadata: dict[str, Any]


class CliSessionResponse(BaseModel):
    """Non-secret metadata for an authenticated CLI/workstation session."""

    session_id: str
    principal_id: str
    device_label: str
    os_name: str
    client_ip: str
    status: str
    issued_at: str
    expires_at: str
    last_seen_at: str
    revoked_at: str | None
    is_active: bool


__all__ = [
    "ApiTokenCreateRequest",
    "ApiTokenCreateResponse",
    "ApiTokenSummaryResponse",
    "AuditLogEntryResponse",
    "AuthStatusResponse",
    "CliSessionResponse",
    "DeviceFlowPollRequest",
    "ExternalIdentityResponse",
    "LoginRequest",
    "PrincipalSummaryResponse",
    "PrincipalUpsertRequest",
    "RotatePasswordRequest",
]
