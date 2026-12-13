"""Domain models and pure evaluation logic for Hexaqueue Dashboard RBAC.

Notes/Architectural Intent:
    Defines storage-agnostic RBAC principal models and pure permission evaluation
    rules so authorization policies can be persisted in Oracle ADB, local SQLite,
    or in-memory stores without coupling domain logic to any database engine.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class ExternalUserIdentity(BaseModel):
    """Verified non-secret user profile metadata from an external provider."""

    external_id: str = Field(
        ..., min_length=1, description="Immutable external provider user identifier"
    )
    external_login: str = Field(
        ..., min_length=1, description="Display handle returned by the provider"
    )


class DeviceFlowStartResult(BaseModel):
    """Response returned when initiating an OAuth Device Flow session.

    Notes/Architectural Intent:
        Contains only public user-facing verification fields so operators can
        authorize at `verification_uri` using `user_code` without a callback URL.
    """

    device_code: str = Field(..., min_length=1, description="Transient device code")
    user_code: str = Field(..., min_length=1, description="Short code entered by user")
    verification_uri: str = Field(
        ..., min_length=1, description="Provider verification URL"
    )
    expires_in: int = Field(default=900, ge=1, description="Code lifetime in seconds")
    interval: int = Field(default=5, ge=1, description="Recommended poll interval (s)")


class DeviceFlowPollResult(BaseModel):
    """Outcome of a single OAuth Device Flow poll attempt."""

    status: str = Field(
        ...,
        description="One of 'linked', 'authorization_pending', 'slow_down', 'expired_token', or 'error'",
    )
    user: ExternalUserIdentity | None = Field(
        default=None, description="Verified identity when status == 'linked'"
    )
    error_description: str | None = Field(
        default=None, description="Optional non-sensitive status detail"
    )


class ExternalIdentityLink(BaseModel):
    """Links an external identity provider account to a Hexaqueue RBAC principal.

    Notes/Architectural Intent:
        Stores only non-secret identity metadata (provider name, immutable
        external subject/user ID, display login, and link timestamp). Raw
        provider OAuth tokens are never persisted in the RBAC database.
    """

    principal_id: str = Field(..., min_length=1, description="Linked RBAC principal ID")
    provider: str = Field(
        ..., min_length=1, description="Identity provider name (e.g. 'github')"
    )
    external_id: str = Field(
        ..., min_length=1, description="Immutable external provider user identifier"
    )
    external_login: str = Field(
        ..., min_length=1, description="Display handle at link time (e.g. GitHub login)"
    )
    linked_at: str = Field(..., min_length=1, description="ISO-8601 UTC link timestamp")


class RbacPrincipal(BaseModel):
    """Represents an authenticated dashboard or CI principal and its RBAC grants.

    Notes/Architectural Intent:
        Decouples principal identity and role/permission grants from hardcoded
        usernames, enabling dynamic management in Oracle ADB or local SQLite.
        Defaults to least-privilege `guest` role when no roles are specified.
    """

    principal_id: str = Field(..., min_length=1, description="Unique principal name")
    hashed_secret: str = Field(
        ..., min_length=1, description="PBKDF2 password or API token hash"
    )
    roles: frozenset[str] = Field(
        default_factory=lambda: frozenset({"guest"}),
        description="Assigned RBAC roles (default least-privilege guest)",
    )
    permissions: frozenset[str] = Field(
        default_factory=frozenset,
        description="Fine-grained permission grants (e.g. jobs:cancel:any)",
    )
    is_active: bool = Field(default=True, description="Whether principal is enabled")


def evaluate_rbac_permission(
    principal: RbacPrincipal,
    action: str,
    resource_owner: str | None = None,
) -> bool:
    """Evaluate whether a principal may perform an action on a resource.

    Args:
        principal: Authenticated RbacPrincipal.
        action: Logical action string (e.g. 'jobs:cancel').
        resource_owner: Optional owner principal_id of the target resource.

    Returns:
        True if permitted, False otherwise.
    """
    if not principal.is_active:
        return False
    if "admin" in principal.roles or "*" in principal.permissions:
        return True
    if f"{action}:any" in principal.permissions:
        return True
    if action in principal.permissions:
        return True
    return bool(
        resource_owner is not None
        and resource_owner == principal.principal_id
        and ("ci" in principal.roles or "user" in principal.roles)
    )


__all__ = [
    "DeviceFlowPollResult",
    "DeviceFlowStartResult",
    "evaluate_rbac_permission",
    "ExternalIdentityLink",
    "ExternalUserIdentity",
    "RbacPrincipal",
]
