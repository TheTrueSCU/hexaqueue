"""Hexastack-Auth JWT, RBAC, and HTTPS transport enforcement for Hexaqueue Dashboard."""

from __future__ import annotations

from hexaqueue_dashboard.adapters.auth.manager import (
    SESSION_COOKIE_NAME,
    DashboardAuthManager,
    default_identity_providers,
    enforce_https_transport,
    extract_bearer_or_cookie_token,
    get_auth_manager,
    is_https_request,
    is_loopback_request,
    require_roles,
)
from hexaqueue_dashboard.adapters.auth.models import (
    ApiTokenCreateRequest,
    ApiTokenCreateResponse,
    ApiTokenSummaryResponse,
    AuditLogEntryResponse,
    AuthStatusResponse,
    CliSessionResponse,
    DeviceFlowPollRequest,
    ExternalIdentityResponse,
    LoginRequest,
    PrincipalSummaryResponse,
    PrincipalUpsertRequest,
    RotatePasswordRequest,
)
from hexaqueue_dashboard.adapters.auth.router import create_auth_router

__all__ = [
    "ApiTokenCreateRequest",
    "ApiTokenCreateResponse",
    "ApiTokenSummaryResponse",
    "AuditLogEntryResponse",
    "AuthStatusResponse",
    "CliSessionResponse",
    "create_auth_router",
    "DashboardAuthManager",
    "default_identity_providers",
    "DeviceFlowPollRequest",
    "enforce_https_transport",
    "ExternalIdentityResponse",
    "extract_bearer_or_cookie_token",
    "get_auth_manager",
    "is_https_request",
    "is_loopback_request",
    "LoginRequest",
    "PrincipalSummaryResponse",
    "PrincipalUpsertRequest",
    "require_roles",
    "RotatePasswordRequest",
    "SESSION_COOKIE_NAME",
]
