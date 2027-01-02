"""Cluster authentication routes mounted directly on ``hexaqueue-server`` (#407).

Notes/Architectural Intent:
    Makes the central controller the single auth authority for CLI and API
    callers in split 2-process deployments. Users run
    ``hq auth login --url <controller_url>`` once, storing the real
    ``controller_url`` in ``contexts.toml`` so subsequent CLI commands require
    no repeated ``--url`` flag. Recorded ``CliSessionRecord`` rows live in the
    shared ``app.state.rbac_store`` and surface immediately in the Dashboard
    **Operator Profile** dialog.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request, Response, status
from hexastack_auth.adapters.jwt import JwtSecurityAdapter
from hexastack_auth.adapters.password import Pbkdf2PasswordHasher
from hexastack_auth.domain.exceptions import AuthError
from hexastack_auth.domain.models import Identity
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from hexaqueue_core.domain.rbac import AuditLogEntry, AuthzContext, CliSessionRecord
from hexaqueue_server.ports.rbac import RbacPolicyPort

SESSION_COOKIE_NAME = "hxq_session"


class ServerLoginRequest(BaseModel):
    """Credential login payload for cluster ``POST /auth/login``."""

    model_config = ConfigDict(extra="forbid")

    username: str = Field(..., min_length=1, description="Principal username")
    password: SecretStr = Field(..., description="Account password")
    device_label: str | None = Field(
        default=None, description="Optional workstation hostname / context label"
    )
    os_name: str | None = Field(
        default=None, description="Optional client operating system label"
    )


class ServerAuthStatusResponse(BaseModel):
    """Authenticated principal identity and issued JWT returned by ``/auth``."""

    user_id: str
    roles: list[str]
    effective_roles: list[str]
    role_mask: int
    permissions: list[str]
    is_admin: bool
    access_token: str | None = None


def _require_jwt_adapter() -> JwtSecurityAdapter:
    """Return HS256 JWT adapter configured from ``HEXAQUEUE_JWT_SECRET``."""
    jwt_secret = os.environ.get("HEXAQUEUE_JWT_SECRET", "").strip()
    if not jwt_secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "HEXAQUEUE_JWT_SECRET is not configured on the controller; "
                "cannot issue or verify cluster JWT sessions."
            ),
        )
    return JwtSecurityAdapter(
        secret_key=jwt_secret,
        issuer="hexaqueue",
        default_ttl_seconds=3600,
    )


def _require_rbac_store(request: Request) -> RbacPolicyPort:
    """Return ``app.state.rbac_store`` or raise HTTP 503 if unavailable."""
    store = getattr(request.app.state, "rbac_store", None)
    if store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="RBAC policy store is not configured on the controller.",
        )
    return store


def _build_team_claims(
    store: RbacPolicyPort, principal_id: str
) -> tuple[list[str], list[str]]:
    """Return ``(team_ids, lead_team_ids)`` for ``principal_id``."""
    memberships = store.list_principal_teams(principal_id)
    teams = sorted({m.team_id for m in memberships})
    leads = sorted({m.team_id for m in memberships if m.role == "lead"})
    return teams, leads


def _build_auth_status(
    identity: Identity,
    *,
    access_token: str | None = None,
) -> ServerAuthStatusResponse:
    """Compile ``ServerAuthStatusResponse`` from an authenticated ``Identity``."""
    claims = identity.claims if isinstance(identity.claims, dict) else {}
    raw_teams = claims.get("teams")
    raw_leads = claims.get("lead_teams")
    team_items = (
        raw_teams if isinstance(raw_teams, (list, tuple, set, frozenset)) else ()
    )
    lead_items = (
        raw_leads if isinstance(raw_leads, (list, tuple, set, frozenset)) else ()
    )
    authz = AuthzContext.from_roles(
        identity.user_id,
        identity.roles,
        explicit_permissions=identity.permissions,
        project_ids=[str(t) for t in team_items if str(t).strip()],
        lead_team_ids=[str(t) for t in lead_items if str(t).strip()],
    )
    return ServerAuthStatusResponse(
        user_id=identity.user_id,
        roles=sorted(identity.roles),
        effective_roles=sorted(authz.roles),
        role_mask=authz.role_mask,
        permissions=sorted(authz.permissions),
        is_admin="admin" in {str(r).lower() for r in identity.roles},
        access_token=access_token,
    )


def _record_cli_session(
    request: Request,
    store: RbacPolicyPort,
    principal_id: str,
    jti: str,
    payload: ServerLoginRequest,
) -> None:
    """Persist a ``CliSessionRecord`` if the request carries device metadata."""
    if not payload.device_label:
        return
    now = datetime.now(UTC)
    now_iso = now.isoformat()
    client_host = request.client.host if request.client is not None else "unknown"
    session_id = uuid4().hex
    device_label = payload.device_label.strip()
    os_name = (payload.os_name or "unknown").strip() or "unknown"
    store.create_cli_session(
        CliSessionRecord(
            session_id=session_id,
            principal_id=principal_id,
            device_label=device_label,
            os_name=os_name,
            client_ip=client_host,
            jti=jti,
            status="active",
            issued_at=now_iso,
            last_seen_at=now_iso,
            expires_at=(now + timedelta(seconds=3600)).isoformat(),
        )
    )
    record_fn = getattr(store, "record_audit_event", None)
    if callable(record_fn):
        record_fn(
            AuditLogEntry(
                event_id=f"aud-{uuid4().hex[:12]}",
                timestamp=now_iso,
                actor_id=principal_id,
                action="cli_session.create",
                resource_type="cli_session",
                resource_id=session_id,
                outcome="allow",
                reason=f"Created CLI/workstation session '{device_label}'",
                metadata={"device_label": device_label, "os_name": os_name},
            )
        )


def create_server_auth_router() -> APIRouter:
    """Construct ``/auth`` routes mounted directly on ``hexaqueue-server``.

    Returns:
        Configured FastAPI ``APIRouter`` exposing ``/auth/login``,
        ``/auth/logout``, and ``/auth/me``.

    Notes/Architectural Intent:
        Uses the same ``app.state.rbac_store``, PBKDF2 verifier, and
        ``JwtSecurityAdapter`` issuer (``"hexaqueue"``) as the dashboard so
        tokens issued by either process verify identically everywhere.
    """
    router = APIRouter(prefix="/auth", tags=["Cluster Auth"])
    hasher = Pbkdf2PasswordHasher()

    @router.post(
        "/login",
        response_model=ServerAuthStatusResponse,
        summary="Authenticate against cluster controller and issue JWT session",
    )
    def login(
        payload: ServerLoginRequest,
        request: Request,
        response: Response,
    ) -> ServerAuthStatusResponse:
        """Authenticate username/password and return a signed bearer JWT."""
        jwt_adapter = _require_jwt_adapter()
        store = _require_rbac_store(request)
        principal = store.get_principal(payload.username)
        if (
            principal is None
            or not principal.is_active
            or not hasher.verify_password(
                payload.password.get_secret_value(), principal.hashed_secret
            )
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid username or password.",
            )

        teams, lead_teams = _build_team_claims(store, principal.principal_id)
        roles = set(principal.roles)
        if lead_teams:
            roles.add("team_lead")

        jti = uuid4().hex
        identity = Identity(
            user_id=principal.principal_id,
            roles=frozenset(roles),
            permissions=frozenset(principal.permissions),
            claims={"teams": teams, "lead_teams": lead_teams, "jti": jti},
            is_authenticated=True,
        )
        token = jwt_adapter.create_token(identity)
        _record_cli_session(request, store, principal.principal_id, jti, payload)

        is_https = request.url.scheme == "https" or (
            request.headers.get("x-forwarded-proto", "").lower() == "https"
        )
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=token,
            httponly=True,
            secure=is_https,
            samesite="lax",
            max_age=3600,
            path="/",
        )
        return _build_auth_status(identity, access_token=token)

    @router.post("/logout", summary="Clear cluster session cookie")
    def logout(response: Response) -> dict[str, str]:
        """Clear the optional ``hxq_session`` cookie."""
        response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
        return {"status": "logged_out"}

    @router.get(
        "/me",
        response_model=ServerAuthStatusResponse,
        summary="Return identity and RBAC scope for the active Bearer JWT",
    )
    def me(request: Request) -> ServerAuthStatusResponse:
        """Verify the caller's Bearer JWT or cookie and return auth status."""
        jwt_adapter = _require_jwt_adapter()
        auth_header = request.headers.get("authorization", "")
        token = (
            auth_header[7:].strip()
            if auth_header.startswith("Bearer ")
            else request.cookies.get(SESSION_COOKIE_NAME, "").strip()
        )
        if not token:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required.",
            )
        try:
            identity = jwt_adapter.verify_token(token)
        except AuthError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired token.",
            ) from exc
        return _build_auth_status(identity)

    return router


__all__ = [
    "create_server_auth_router",
    "ServerAuthStatusResponse",
    "ServerLoginRequest",
    "SESSION_COOKIE_NAME",
]
