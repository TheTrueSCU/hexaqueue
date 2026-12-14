"""Hexastack-Auth JWT, RBAC, and HTTPS transport enforcement for Hexaqueue Dashboard.

Notes/Architectural Intent:
    Replaces spoofable header-based identity with cryptographic JWT validation
    and PBKDF2 password verification from `hexastack-auth`. Enforces distinct
    principals (`rjdw` as `admin`, `hexaqueue-ci` as `ci`), `HttpOnly`/`Secure`
    session cookies, and HTTPS/loopback transport checks for Tailscale Serve
    and SSH-tunneled deployments.
"""

from __future__ import annotations

import os
import secrets
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from hexastack_auth.adapters.jwt import JwtSecurityAdapter
from hexastack_auth.adapters.password import Pbkdf2PasswordHasher
from hexastack_auth.domain.exceptions import AuthError
from hexastack_auth.domain.models import Identity
from pydantic import BaseModel, Field, SecretStr

from hexaqueue_core.domain.rbac import (
    ApiTokenSpec,
    AuditLogEntry,
    AuthzContext,
    CliSessionRecord,
    Permission,
)
from hexaqueue_dashboard.adapters.github_device_flow import GitHubDeviceFlowClient
from hexaqueue_dashboard.adapters.rbac_store import create_rbac_policy_store
from hexaqueue_dashboard.domain.rbac import (
    DeviceFlowStartResult,
    ExternalIdentityLink,
    RbacPrincipal,
)
from hexaqueue_dashboard.ports.rbac import ExternalIdentityProviderPort, RbacPolicyPort

SESSION_COOKIE_NAME = "hexaqueue_session"
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})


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


def is_https_request(request: Request) -> bool:
    """Return True if the inbound request arrived over HTTPS.

    Args:
        request: Active FastAPI/Starlette Request.

    Returns:
        True when scheme is https or X-Forwarded-Proto indicates https.
    """
    if request.url.scheme.lower() == "https":
        return True
    forwarded_proto = request.headers.get("x-forwarded-proto", "")
    return forwarded_proto.split(",")[0].strip().lower() == "https"


def is_loopback_request(request: Request) -> bool:
    """Return True if the inbound request originates from or targets loopback.

    Args:
        request: Active FastAPI/Starlette Request.

    Returns:
        True for localhost / 127.0.0.1 / ::1 / Starlette TestClient requests.
    """
    if request.headers.get("x-forwarded-for"):
        return False
    client_host = request.client.host if request.client else ""
    url_host = (request.url.hostname or "").lower()
    return client_host in _LOOPBACK_HOSTS or url_host in _LOOPBACK_HOSTS


def enforce_https_transport(request: Request) -> None:
    """Reject non-HTTPS, non-loopback requests when HTTPS enforcement is active.

    Args:
        request: Active FastAPI/Starlette Request.

    Raises:
        HTTPException: 403 Forbidden if plaintext HTTP is used over a non-loopback path.
    """
    require_https = os.environ.get("HEXAQUEUE_REQUIRE_HTTPS", "1") != "0"
    if not require_https:
        return
    if is_https_request(request) or is_loopback_request(request):
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="HTTPS is required for Hexaqueue Dashboard access.",
    )


class DashboardAuthManager:
    """Coordinates `hexastack-auth` credential verification and JWT issuance.

    Notes/Architectural Intent:
        Keeps web/dashboard credentials (`rjdw`) and CI API credentials
        (`hexaqueue-ci`) strictly separated from OCI SSH keys, deriving roles
        (`admin` vs `ci`) deterministically from verified identities.
    """

    def __init__(
        self,
        *,
        jwt_secret: str | None = None,
        rbac_store: RbacPolicyPort | None = None,
        admin_user: str | None = None,
        admin_password_hash: str | None = None,
        ci_user: str | None = None,
        ci_token_hash: str | None = None,
        ttl_seconds: int = 3600,
    ) -> None:
        """Initialize the dashboard authentication manager.

        Args:
            jwt_secret: HMAC secret for signing/verifying JWTs.
            rbac_store: Port-backed RBAC policy store (Oracle ADB, SQLite, or memory).
            admin_user: Optional bootstrap admin principal name.
            admin_password_hash: Optional PBKDF2 password hash for bootstrap admin.
            ci_user: Optional bootstrap CI principal name.
            ci_token_hash: Optional PBKDF2 hash for bootstrap CI credential.
            ttl_seconds: Issued JWT lifetime in seconds.
        """
        effective_secret = (
            jwt_secret
            or os.environ.get("HEXAQUEUE_JWT_SECRET")
            or secrets.token_urlsafe(32)
        )
        self._jwt = JwtSecurityAdapter(
            secret_key=effective_secret,
            default_ttl_seconds=ttl_seconds,
            issuer="hexaqueue",
        )
        self._hasher = Pbkdf2PasswordHasher()
        self._rbac_store = rbac_store or create_rbac_policy_store()
        self._seed_bootstrap_principal(
            principal_id=admin_user or os.environ.get("HEXAQUEUE_ADMIN_USER", "rjdw"),
            hashed_secret=admin_password_hash
            or os.environ.get("HEXAQUEUE_ADMIN_PASSWORD_HASH"),
            roles=frozenset({"admin", "user"}),
        )
        self._seed_bootstrap_principal(
            principal_id=ci_user or os.environ.get("HEXAQUEUE_CI_USER", "hexaqueue-ci"),
            hashed_secret=ci_token_hash or os.environ.get("HEXAQUEUE_CI_TOKEN_HASH"),
            roles=frozenset({"ci"}),
        )

    def _seed_bootstrap_principal(
        self,
        *,
        principal_id: str,
        hashed_secret: str | None,
        roles: frozenset[str],
    ) -> None:
        """Seed or merge roles for an env-configured bootstrap principal."""
        if not hashed_secret:
            return
        existing = self._rbac_store.get_principal(principal_id)
        if existing is None:
            self._rbac_store.upsert_principal(
                RbacPrincipal(
                    principal_id=principal_id,
                    hashed_secret=hashed_secret,
                    roles=roles,
                )
            )
        elif not roles.issubset(existing.roles):
            self._rbac_store.upsert_principal(
                existing.model_copy(update={"roles": existing.roles | roles})
            )
        elif not roles.issubset(existing.roles):
            self._rbac_store.upsert_principal(
                RbacPrincipal(
                    principal_id=existing.principal_id,
                    hashed_secret=existing.hashed_secret,
                    roles=existing.roles | roles,
                )
            )

    @property
    def rbac_store(self) -> RbacPolicyPort:
        """Return the underlying RbacPolicyPort store."""
        return self._rbac_store

    def hash_secret(self, plaintext: str) -> str:
        """Hash a plaintext password or CI token using PBKDF2-HMAC-SHA256.

        Args:
            plaintext: Raw secret string.

        Returns:
            Encoded PBKDF2 hash string.
        """
        return self._hasher.hash_password(plaintext)

    def authenticate_user(self, username: str, password: str) -> Identity:
        """Verify username and secret against the configured RbacPolicyPort store.

        Args:
            username: Submitted principal name.
            password: Submitted credential unwrapped transiently for verification.

        Returns:
            Authenticated Identity with assigned RBAC roles and permissions.

        Raises:
            HTTPException: 401 Unauthorized if credentials are invalid or inactive.
        """
        principal = self._rbac_store.get_principal(username.strip())
        if (
            principal is not None
            and principal.is_active
            and self._hasher.verify_password(password, principal.hashed_secret)
        ):
            return Identity(
                user_id=principal.principal_id,
                roles=principal.roles,
                permissions=principal.permissions,
                is_authenticated=True,
            )

        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or credential.",
        )

    def rotate_password(
        self,
        username: str,
        current_secret: SecretStr,
        new_secret: SecretStr,
    ) -> RbacPrincipal:
        """Verify existing credential and rotate a principal's PBKDF2 hash.

        Args:
            username: Principal identifier to update.
            current_secret: Existing credential wrapped in SecretStr.
            new_secret: Replacement credential wrapped in SecretStr.

        Returns:
            Updated RbacPrincipal with preserved roles and permissions.

        Raises:
            HTTPException: 401 Unauthorized if current credential is invalid.
        """
        identity = self.authenticate_user(username, current_secret.get_secret_value())
        existing = self._rbac_store.get_principal(identity.user_id)
        if existing is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Principal '{identity.user_id}' not found in RBAC store.",
            )
        new_hash = self.hash_secret(new_secret.get_secret_value())
        updated = RbacPrincipal(
            principal_id=existing.principal_id,
            hashed_secret=new_hash,
            roles=existing.roles,
            permissions=existing.permissions,
            is_active=existing.is_active,
        )
        self._rbac_store.upsert_principal(updated)
        return updated

    def issue_token(self, identity: Identity, *, jti: str | None = None) -> str:
        """Issue a signed JWT for an authenticated Identity.

        Args:
            identity: Verified Identity object.
            jti: Optional JWT token identifier for session revocation tracking.

        Returns:
            Signed JWT string.
        """
        effective_jti = jti or uuid4().hex
        merged_claims = {**(identity.claims or {}), "jti": effective_jti}
        return self._jwt.create_token(replace(identity, claims=merged_claims))

    def verify_token(self, token: str) -> Identity:
        """Verify a JWT string and return the decoded Identity.

        Args:
            token: Raw JWT string.

        Returns:
            Verified Identity object.

        Raises:
            HTTPException: 401 Unauthorized if token is invalid, expired, or revoked.
        """
        try:
            identity = self._jwt.verify_token(token)
        except AuthError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=f"Invalid or expired authentication token: {exc}",
            ) from exc
        jti = str((identity.claims or {}).get("jti") or "")
        if jti and self._rbac_store.is_jti_revoked(jti):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication session has been revoked.",
            )
        return identity


def extract_bearer_or_cookie_token(request: Request) -> str | None:
    """Extract JWT from Authorization Bearer header or HttpOnly session cookie.

    Args:
        request: Active FastAPI/Starlette Request.

    Returns:
        Token string if present, otherwise None.
    """
    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            return token
    cookie_token = request.cookies.get(SESSION_COOKIE_NAME)
    if cookie_token:
        return cookie_token.strip()
    return None


def get_auth_manager(request: Request) -> DashboardAuthManager:
    """Resolve or lazily bind DashboardAuthManager on FastAPI application state.

    Args:
        request: Active FastAPI/Starlette Request.

    Returns:
        Configured DashboardAuthManager instance.
    """
    manager = getattr(request.app.state, "auth_manager", None)
    if manager is None:
        manager = DashboardAuthManager()
        request.app.state.auth_manager = manager
    return manager


def require_roles(
    *roles: str,
    match_all: bool = False,
) -> Callable[..., Identity]:
    """Create a FastAPI dependency requiring an authenticated principal with given role(s).

    Args:
        *roles: Allowed or required role names. If empty, any authenticated user passes.
        match_all: If True, caller must hold all specified roles; if False, any one suffices.

    Returns:
        FastAPI dependency callable resolving to the verified Identity.
    """
    required = frozenset(roles)

    def _dependency(
        request: Request,
        manager: Annotated[DashboardAuthManager, Depends(get_auth_manager)],
    ) -> Identity:
        enforce_https_transport(request)
        token = extract_bearer_or_cookie_token(request)
        if not token:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required.",
            )
        identity = manager.verify_token(token)
        if required:
            authorized = (
                required.issubset(identity.roles)
                if match_all
                else bool(required & identity.roles)
            )
            if not authorized:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Required role(s): {', '.join(sorted(required))}.",
                )
        return identity

    return _dependency


def default_identity_providers() -> dict[
    str, Callable[[], ExternalIdentityProviderPort]
]:
    """Return default RFC 8628 external identity provider factories keyed by name."""
    return {"github": GitHubDeviceFlowClient}


def create_auth_router(
    *,
    identity_providers: (
        dict[str, Callable[[], ExternalIdentityProviderPort]] | None
    ) = None,
) -> APIRouter:
    """Construct `/auth` routes for Dashboard login, logout, and identity inspection.

    Args:
        identity_providers: Optional registry mapping lowercase provider names
            (e.g. 'github', 'gitlab') to `ExternalIdentityProviderPort` factories.

    Returns:
        APIRouter mounted under the dashboard prefix.
    """
    providers = (
        identity_providers
        if identity_providers is not None
        else default_identity_providers()
    )
    router = APIRouter(prefix="/auth", tags=["Dashboard Auth"])

    @router.post(
        "/login",
        response_model=AuthStatusResponse,
        summary="Authenticate user or CI principal and issue HttpOnly JWT session",
    )
    def login(
        payload: LoginRequest,
        request: Request,
        response: Response,
        manager: Annotated[DashboardAuthManager, Depends(get_auth_manager)],
    ) -> AuthStatusResponse:
        enforce_https_transport(request)
        identity = manager.authenticate_user(
            payload.username, payload.password.get_secret_value()
        )
        jti = uuid4().hex
        token = manager.issue_token(identity, jti=jti)
        _record_cli_login_session(request, manager, identity, jti, payload)
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=token,
            httponly=True,
            secure=is_https_request(request),
            samesite="lax",
            max_age=3600,
            path="/",
        )
        authz = AuthzContext.from_roles(
            identity.user_id, identity.roles, explicit_permissions=identity.permissions
        )
        return AuthStatusResponse(
            user_id=identity.user_id,
            roles=sorted(identity.roles),
            effective_roles=sorted(authz.roles),
            role_mask=authz.role_mask,
            permissions=sorted(authz.permissions),
            is_admin="admin" in identity.roles,
            access_token=token,
        )

    @router.post(
        "/logout",
        summary="Clear Dashboard HttpOnly session cookie",
    )
    def logout(request: Request, response: Response) -> dict[str, Any]:
        enforce_https_transport(request)
        response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
        return {"status": "logged_out"}

    @router.post(
        "/rotate-password",
        summary="Verify existing credential and rotate principal password hash",
    )
    def rotate_password(
        payload: RotatePasswordRequest,
        request: Request,
        manager: Annotated[DashboardAuthManager, Depends(get_auth_manager)],
    ) -> dict[str, str]:
        enforce_https_transport(request)
        updated = manager.rotate_password(
            payload.username,
            payload.current_secret,
            payload.new_secret,
        )
        return {"status": "rotated", "principal_id": updated.principal_id}

    @router.get(
        "/me",
        response_model=AuthStatusResponse,
        summary="Return currently authenticated principal and RBAC roles",
    )
    def me(
        request: Request,
        manager: Annotated[DashboardAuthManager, Depends(get_auth_manager)],
    ) -> AuthStatusResponse:
        enforce_https_transport(request)
        token = extract_bearer_or_cookie_token(request)
        if not token:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required.",
            )
        identity = manager.verify_token(token)
        authz = AuthzContext.from_roles(
            identity.user_id, identity.roles, explicit_permissions=identity.permissions
        )
        return AuthStatusResponse(
            user_id=identity.user_id,
            roles=sorted(identity.roles),
            effective_roles=sorted(authz.roles),
            role_mask=authz.role_mask,
            permissions=sorted(authz.permissions),
            is_admin="admin" in identity.roles,
        )

    @router.get(
        "/principals",
        response_model=list[PrincipalSummaryResponse],
        summary="List RBAC principals (admin only)",
    )
    def list_principals(
        _identity: Annotated[Identity, Depends(require_roles("admin"))],
        manager: Annotated[DashboardAuthManager, Depends(get_auth_manager)],
    ) -> list[PrincipalSummaryResponse]:
        return [
            PrincipalSummaryResponse(
                principal_id=p.principal_id,
                roles=sorted(p.roles),
                permissions=sorted(p.permissions),
                is_active=p.is_active,
            )
            for p in manager.rbac_store.list_principals()
        ]

    @router.post(
        "/principals",
        response_model=PrincipalSummaryResponse,
        summary="Create or update an RBAC principal using a pre-derived hash (admin only)",
    )
    def upsert_principal(
        payload: PrincipalUpsertRequest,
        _identity: Annotated[Identity, Depends(require_roles("admin"))],
        manager: Annotated[DashboardAuthManager, Depends(get_auth_manager)],
    ) -> PrincipalSummaryResponse:
        principal = RbacPrincipal(
            principal_id=payload.principal_id.strip(),
            hashed_secret=payload.hashed_secret,
            roles=frozenset(payload.roles) if payload.roles else frozenset({"guest"}),
            permissions=frozenset(payload.permissions),
            is_active=payload.is_active,
        )
        manager.rbac_store.upsert_principal(principal)
        return PrincipalSummaryResponse(
            principal_id=principal.principal_id,
            roles=sorted(principal.roles),
            permissions=sorted(principal.permissions),
            is_active=principal.is_active,
        )

    @router.delete(
        "/principals/{principal_id}",
        summary="Delete an RBAC principal (admin only)",
    )
    def delete_principal(
        principal_id: str,
        _identity: Annotated[Identity, Depends(require_roles("admin"))],
        manager: Annotated[DashboardAuthManager, Depends(get_auth_manager)],
    ) -> dict[str, Any]:
        deleted = manager.rbac_store.delete_principal(principal_id)
        return {"deleted": deleted, "principal_id": principal_id}

    def _require_authenticated(
        request: Request,
        manager: DashboardAuthManager,
    ) -> Identity:
        enforce_https_transport(request)
        token = extract_bearer_or_cookie_token(request)
        if not token:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required.",
            )
        return manager.verify_token(token)

    @router.get(
        "/me/external-identities",
        response_model=list[ExternalIdentityResponse],
        summary="List external identity links for the authenticated principal",
    )
    def list_my_external_identities(
        request: Request,
        manager: Annotated[DashboardAuthManager, Depends(get_auth_manager)],
    ) -> list[ExternalIdentityResponse]:
        identity = _require_authenticated(request, manager)
        return [
            ExternalIdentityResponse(
                provider=link.provider,
                external_id=link.external_id,
                external_login=link.external_login,
                linked_at=link.linked_at,
            )
            for link in manager.rbac_store.get_external_identities(identity.user_id)
        ]

    @router.delete(
        "/me/external-identities/{provider}",
        summary="Unlink an external identity provider from the authenticated principal",
    )
    def unlink_my_external_identity(
        provider: str,
        request: Request,
        manager: Annotated[DashboardAuthManager, Depends(get_auth_manager)],
    ) -> dict[str, Any]:
        identity = _require_authenticated(request, manager)
        removed = manager.rbac_store.unlink_external_identity(
            identity.user_id, provider
        )
        return {"unlinked": removed, "provider": provider.strip().lower()}

    def _resolve_provider(provider: str) -> ExternalIdentityProviderPort:
        norm = provider.strip().lower()
        factory = providers.get(norm)
        if factory is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"External identity provider '{norm}' is not registered.",
            )
        return factory()

    @router.post(
        "/me/{provider}/device-start",
        response_model=DeviceFlowStartResult,
        summary="Initiate OAuth Device Flow linking for a registered provider",
    )
    def provider_device_start(
        provider: str,
        request: Request,
        manager: Annotated[DashboardAuthManager, Depends(get_auth_manager)],
    ) -> DeviceFlowStartResult:
        _require_authenticated(request, manager)
        client = _resolve_provider(provider)
        if not client.is_configured:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"OAuth Device Flow for '{client.provider_name}' is not configured.",
            )
        try:
            return client.start()
        except RuntimeError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=str(exc),
            ) from exc

    @router.post(
        "/me/{provider}/device-poll",
        summary="Poll OAuth Device Flow and link verified external identity",
    )
    def provider_device_poll(
        provider: str,
        payload: DeviceFlowPollRequest,
        request: Request,
        manager: Annotated[DashboardAuthManager, Depends(get_auth_manager)],
    ) -> dict[str, Any]:
        identity = _require_authenticated(request, manager)
        client = _resolve_provider(provider)
        result = client.poll_and_fetch_user(payload.device_code)
        if result.status != "linked" or result.user is None:
            return {
                "status": result.status,
                "error_description": result.error_description,
            }
        link = ExternalIdentityLink(
            principal_id=identity.user_id,
            provider=client.provider_name,
            external_id=result.user.external_id,
            external_login=result.user.external_login,
            linked_at=datetime.now(UTC).isoformat(),
        )
        try:
            manager.rbac_store.link_external_identity(link)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=str(exc),
            ) from exc
        return {
            "status": "linked",
            "provider": link.provider,
            "external_id": link.external_id,
            "external_login": link.external_login,
            "linked_at": link.linked_at,
        }

    _register_token_and_audit_routes(router, _require_authenticated)
    _register_cli_session_routes(router, _require_authenticated)
    return router


def _record_cli_login_session(
    request: Request,
    manager: DashboardAuthManager,
    identity: Identity,
    jti: str,
    payload: LoginRequest,
) -> None:
    """Persist a tracked CLI/workstation session if ``device_label`` was provided."""
    if not payload.device_label or not payload.device_label.strip():
        return
    now = datetime.now(UTC)
    fwd = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
    client_ip = (
        fwd or (request.client.host if request.client is not None else "") or "unknown"
    )
    os_label = (payload.os_name or "").strip()[:128] or "unknown"
    manager.rbac_store.create_cli_session(
        CliSessionRecord(
            session_id=f"sess-{uuid4().hex[:12]}",
            principal_id=identity.user_id,
            device_label=payload.device_label.strip()[:256],
            os_name=os_label,
            client_ip=client_ip[:64],
            jti=jti,
            status="active",
            issued_at=now.isoformat(),
            expires_at=(now + timedelta(hours=1)).isoformat(),
            last_seen_at=now.isoformat(),
        )
    )


def _register_token_and_audit_routes(
    router: APIRouter,
    require_authenticated: Callable[[Request, DashboardAuthManager], Identity],
) -> None:
    """Register scoped API token CRUD and audit log routes on the auth router."""

    def _token_summary(tok: ApiTokenSpec) -> ApiTokenSummaryResponse:
        return ApiTokenSummaryResponse(
            token_id=tok.token_id,
            principal_id=tok.principal_id,
            name=tok.name,
            token_prefix=tok.token_prefix,
            permissions=sorted(tok.permissions),
            allowed_queues=sorted(tok.allowed_queues),
            allowed_templates=sorted(tok.allowed_templates),
            max_concurrency=tok.max_concurrency,
            expires_at=tok.expires_at,
            created_at=tok.created_at,
            revoked_at=tok.revoked_at,
            is_active=tok.is_active,
        )

    @router.get(
        "/tokens",
        response_model=list[ApiTokenSummaryResponse],
        summary="List scoped API/bot tokens for caller (or all for admin)",
    )
    def list_api_tokens(
        request: Request,
        manager: Annotated[DashboardAuthManager, Depends(get_auth_manager)],
        principal_id: str | None = None,
    ) -> list[ApiTokenSummaryResponse]:
        identity = require_authenticated(request, manager)
        authz = AuthzContext.from_roles(
            identity.user_id, identity.roles, explicit_permissions=identity.permissions
        )
        target_principal = (
            principal_id
            if authz.has_permission(Permission.RBAC_TOKENS_ANY)
            else identity.user_id
        )
        return [
            _token_summary(t)
            for t in manager.rbac_store.list_api_tokens(target_principal)
        ]

    @router.post(
        "/tokens",
        response_model=ApiTokenCreateResponse,
        status_code=status.HTTP_201_CREATED,
        summary="Issue a scoped API/bot token bound to queues, templates, and TTL",
    )
    def create_api_token(
        payload: ApiTokenCreateRequest,
        request: Request,
        manager: Annotated[DashboardAuthManager, Depends(get_auth_manager)],
    ) -> ApiTokenCreateResponse:
        identity = require_authenticated(request, manager)
        authz = AuthzContext.from_roles(
            identity.user_id, identity.roles, explicit_permissions=identity.permissions
        )
        target_principal = payload.principal_id or identity.user_id
        if target_principal != identity.user_id and not authz.has_permission(
            Permission.RBAC_TOKENS_ANY
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient permissions to issue tokens for another principal.",
            )
        if not authz.has_any_permission(
            Permission.RBAC_TOKENS_OWN, Permission.RBAC_TOKENS_ANY
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient permissions to issue API tokens.",
            )
        requested_perms = frozenset(payload.permissions)
        if "*" not in authz.permissions and not requested_perms.issubset(
            authz.permissions
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Cannot issue a token with permissions exceeding your own grants.",
            )
        now = datetime.now(UTC)
        expires_at = (
            (now + timedelta(hours=payload.ttl_hours)).isoformat()
            if payload.ttl_hours is not None
            else None
        )
        prefix = f"hxq_{secrets.token_hex(4)}"
        raw_secret = secrets.token_urlsafe(24)
        hasher = Pbkdf2PasswordHasher()
        spec = ApiTokenSpec(
            token_id=f"tok-{uuid4().hex[:12]}",
            principal_id=target_principal,
            name=payload.name.strip(),
            token_prefix=prefix,
            hashed_secret=hasher.hash_password(raw_secret),
            permissions=requested_perms,
            allowed_queues=frozenset(payload.allowed_queues),
            allowed_templates=frozenset(payload.allowed_templates),
            max_concurrency=payload.max_concurrency,
            expires_at=expires_at,
            created_at=now.isoformat(),
        )
        try:
            manager.rbac_store.create_api_token(spec)
        except KeyError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=str(exc),
            ) from exc
        manager.rbac_store.record_audit_event(
            AuditLogEntry(
                event_id=f"aud-{uuid4().hex[:12]}",
                timestamp=now.isoformat(),
                actor_id=identity.user_id,
                action=Permission.RBAC_TOKENS_OWN,
                resource_type="api_token",
                resource_id=spec.token_id,
                outcome="allow",
                reason=f"Issued scoped token '{spec.name}' for '{target_principal}'",
            )
        )
        summary = _token_summary(spec)
        return ApiTokenCreateResponse(
            **summary.model_dump(),
            raw_token=f"{prefix}.{raw_secret}",
        )

    @router.delete(
        "/tokens/{token_id}",
        summary="Revoke a scoped API/bot token",
    )
    def revoke_api_token(
        token_id: str,
        request: Request,
        manager: Annotated[DashboardAuthManager, Depends(get_auth_manager)],
    ) -> dict[str, Any]:
        identity = require_authenticated(request, manager)
        authz = AuthzContext.from_roles(
            identity.user_id, identity.roles, explicit_permissions=identity.permissions
        )
        if not authz.has_permission(Permission.RBAC_TOKENS_ANY):
            own_ids = {
                t.token_id for t in manager.rbac_store.list_api_tokens(identity.user_id)
            }
            if token_id not in own_ids:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Cannot revoke another principal's API token.",
                )
        revoked = manager.rbac_store.revoke_api_token(
            token_id, datetime.now(UTC).isoformat()
        )
        return {"revoked": revoked, "token_id": token_id}

    @router.get(
        "/audit",
        response_model=list[AuditLogEntryResponse],
        summary="List RBAC authorization and mutation audit events (audit.read)",
    )
    def list_audit_events(
        request: Request,
        manager: Annotated[DashboardAuthManager, Depends(get_auth_manager)],
        actor_id: str | None = None,
        limit: int = 100,
    ) -> list[AuditLogEntryResponse]:
        identity = require_authenticated(request, manager)
        authz = AuthzContext.from_roles(
            identity.user_id, identity.roles, explicit_permissions=identity.permissions
        )
        if not authz.has_permission(Permission.AUDIT_READ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Requires audit.read permission.",
            )
        entries = manager.rbac_store.list_audit_events(actor_id=actor_id, limit=limit)
        return [AuditLogEntryResponse(**e.model_dump()) for e in entries]


def _register_cli_session_routes(
    router: APIRouter,
    require_authenticated: Callable[[Request, DashboardAuthManager], Identity],
) -> None:
    """Register CLI/workstation session listing, suspend, resume, and revoke routes."""

    def _session_owner_filter(identity: Identity) -> str | None:
        authz = AuthzContext.from_roles(
            identity.user_id, identity.roles, explicit_permissions=identity.permissions
        )
        return (
            None
            if authz.has_permission(Permission.RBAC_PRINCIPALS_MANAGE)
            else identity.user_id
        )

    @router.get(
        "/me/sessions",
        response_model=list[CliSessionResponse],
        summary="List CLI/workstation sessions (own for users, all for admins with ?all=true)",
    )
    def list_my_sessions(
        request: Request,
        manager: Annotated[DashboardAuthManager, Depends(get_auth_manager)],
        all: bool = False,
    ) -> list[CliSessionResponse]:
        identity = require_authenticated(request, manager)
        is_admin = _session_owner_filter(identity) is None
        target_principal = None if (all and is_admin) else identity.user_id
        sessions = manager.rbac_store.list_cli_sessions(target_principal)
        return [
            CliSessionResponse(
                session_id=s.session_id,
                principal_id=s.principal_id,
                device_label=s.device_label,
                os_name=s.os_name,
                client_ip=s.client_ip,
                status=s.status,
                issued_at=s.issued_at,
                expires_at=s.expires_at,
                last_seen_at=s.last_seen_at,
                revoked_at=s.revoked_at,
                is_active=s.is_active,
            )
            for s in sessions
        ]

    @router.post(
        "/me/sessions/{session_id}/suspend",
        summary="Temporarily suspend an active CLI/workstation session",
    )
    def suspend_my_session(
        session_id: str,
        request: Request,
        manager: Annotated[DashboardAuthManager, Depends(get_auth_manager)],
    ) -> dict[str, Any]:
        identity = require_authenticated(request, manager)
        suspended = manager.rbac_store.suspend_cli_session(
            session_id, _session_owner_filter(identity)
        )
        return {"suspended": suspended, "session_id": session_id}

    @router.post(
        "/me/sessions/{session_id}/resume",
        summary="Resume a suspended CLI/workstation session",
    )
    def resume_my_session(
        session_id: str,
        request: Request,
        manager: Annotated[DashboardAuthManager, Depends(get_auth_manager)],
    ) -> dict[str, Any]:
        identity = require_authenticated(request, manager)
        resumed = manager.rbac_store.resume_cli_session(
            session_id, _session_owner_filter(identity)
        )
        return {"resumed": resumed, "session_id": session_id}

    @router.post(
        "/me/sessions/{session_id}/revoke",
        summary="Revoke a single CLI/workstation session",
    )
    def revoke_my_session(
        session_id: str,
        request: Request,
        manager: Annotated[DashboardAuthManager, Depends(get_auth_manager)],
    ) -> dict[str, Any]:
        identity = require_authenticated(request, manager)
        revoked = manager.rbac_store.revoke_cli_session(
            session_id, _session_owner_filter(identity), datetime.now(UTC).isoformat()
        )
        return {"revoked": revoked, "session_id": session_id}

    @router.post(
        "/me/sessions/revoke-all",
        summary="Revoke all active CLI/workstation sessions for the caller",
    )
    def revoke_all_my_sessions(
        request: Request,
        manager: Annotated[DashboardAuthManager, Depends(get_auth_manager)],
    ) -> dict[str, Any]:
        identity = require_authenticated(request, manager)
        count = manager.rbac_store.revoke_all_cli_sessions(
            identity.user_id, datetime.now(UTC).isoformat()
        )
        return {"revoked_count": count}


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
