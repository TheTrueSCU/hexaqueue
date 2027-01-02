# hexaqual: max-lines=900
"""FastAPI auth router, API token management, audit log, and CLI session routes."""

from __future__ import annotations

import contextlib
import json
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from hexastack_auth.adapters.password import Pbkdf2PasswordHasher
from hexastack_auth.domain.models import Identity

from hexaqueue_client import (
    ClientConfig,
    ClientConnectionError,
    ClientResponseError,
    HttpHexaqueueClient,
)
from hexaqueue_core.domain.rbac import (
    ApiTokenSpec,
    AuditLogEntry,
    AuthzContext,
    CliSessionRecord,
    Permission,
)
from hexaqueue_dashboard.adapters.auth.audit import (
    record_rbac_audit as _record_rbac_audit,
)
from hexaqueue_dashboard.adapters.auth.manager import (
    SESSION_COOKIE_NAME,
    DashboardAuthManager,
    default_identity_providers,
    enforce_https_transport,
    extract_bearer_or_cookie_token,
    get_auth_manager,
    is_https_request,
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
from hexaqueue_server.domain.rbac import (
    DeviceFlowStartResult,
    ExternalIdentityLink,
    RbacPrincipal,
)
from hexaqueue_server.ports.rbac import ExternalIdentityProviderPort


def _delegate_login_to_controller(
    controller_url: str,
    payload: LoginRequest,
) -> AuthStatusResponse | None:
    """Delegate credential login to ``hexaqueue-server`` ``POST /auth/login`` (#407).

    Args:
        controller_url: Base URL of the central controller process.
        payload: Login credentials and optional workstation metadata.

    Returns:
        ``AuthStatusResponse`` from the controller on HTTP 200, or ``None`` to
        fall back to local verification when the controller returns 404/503.

    Raises:
        HTTPException: Propagates HTTP 401 when the controller rejects credentials.
    """
    try:
        with HttpHexaqueueClient(
            ClientConfig(base_url=controller_url, timeout_seconds=10.0)
        ) as sdk:
            data = sdk.login(
                payload.username,
                payload.password.get_secret_value(),
                device_label=payload.device_label,
                os_name=payload.os_name,
            )
    except ClientConnectionError:
        return None
    except ClientResponseError as exc:
        if exc.status_code == 401:
            detail = "Invalid username or password."
            with contextlib.suppress(ValueError):
                # Non-JSON error bodies intentionally fall back to default text.
                err_body = json.loads(exc.message)
                if isinstance(err_body, dict) and err_body.get("detail"):
                    detail = str(err_body["detail"])
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail=detail
            ) from exc
        if exc.status_code in (404, 503):
            return None
        raise HTTPException(
            status_code=exc.status_code,
            detail=exc.message[:200] or "Controller authentication failed.",
        ) from exc
    return AuthStatusResponse.model_validate(data)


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
        controller_url = getattr(request.app.state, "controller_url", None)
        if isinstance(controller_url, str) and controller_url.strip():
            delegated = _delegate_login_to_controller(controller_url.strip(), payload)
            if delegated is not None and delegated.access_token:
                response.set_cookie(
                    key=SESSION_COOKIE_NAME,
                    value=delegated.access_token,
                    httponly=True,
                    secure=is_https_request(request),
                    samesite="lax",
                    max_age=3600,
                    path="/",
                )
                return delegated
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
        identity: Annotated[Identity, Depends(require_roles("admin"))],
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
        _record_rbac_audit(
            manager,
            actor_id=identity.user_id,
            action="rbac.principal.upsert",
            resource_type="principal",
            resource_id=principal.principal_id,
            reason=f"Updated RBAC principal '{principal.principal_id}'",
            metadata={
                "roles": sorted(principal.roles),
                "permissions": sorted(principal.permissions),
                "is_active": principal.is_active,
            },
        )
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
        identity: Annotated[Identity, Depends(require_roles("admin"))],
        manager: Annotated[DashboardAuthManager, Depends(get_auth_manager)],
    ) -> dict[str, Any]:
        deleted = manager.rbac_store.delete_principal(principal_id)
        if deleted:
            _record_rbac_audit(
                manager,
                actor_id=identity.user_id,
                action="rbac.principal.delete",
                resource_type="principal",
                resource_id=principal_id,
                reason=f"Deleted RBAC principal '{principal_id}'",
            )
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

    _register_external_identity_routes(router, _require_authenticated, providers)
    _register_token_and_audit_routes(router, _require_authenticated)
    _register_cli_session_routes(router, _require_authenticated)
    return router


def _register_external_identity_routes(
    router: APIRouter,
    require_authenticated: Callable[[Request, DashboardAuthManager], Identity],
    providers: dict[str, Callable[[], ExternalIdentityProviderPort]],
) -> None:
    """Register external identity listing, linking, and unlinking routes."""

    @router.get(
        "/me/external-identities",
        response_model=list[ExternalIdentityResponse],
        summary="List external identity links for the authenticated principal",
    )
    def list_my_external_identities(
        request: Request,
        manager: Annotated[DashboardAuthManager, Depends(get_auth_manager)],
    ) -> list[ExternalIdentityResponse]:
        identity = require_authenticated(request, manager)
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
        identity = require_authenticated(request, manager)
        norm = provider.strip().lower()
        removed = manager.rbac_store.unlink_external_identity(
            identity.user_id, provider
        )
        if removed:
            _record_rbac_audit(
                manager,
                actor_id=identity.user_id,
                action="external_identity.unlink",
                resource_type="external_identity",
                resource_id=f"{norm}:{identity.user_id}",
                reason=f"Unlinked external identity provider '{norm}'",
                metadata={"provider": norm},
            )
        return {"unlinked": removed, "provider": norm}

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
        require_authenticated(request, manager)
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
        identity = require_authenticated(request, manager)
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
        _record_rbac_audit(
            manager,
            actor_id=identity.user_id,
            action="external_identity.link",
            resource_type="external_identity",
            resource_id=f"{link.provider}:{link.external_id}",
            reason=f"Linked {link.provider} account '@{link.external_login}'",
            metadata={
                "provider": link.provider,
                "external_id": link.external_id,
                "external_login": link.external_login,
            },
        )
        return {
            "status": "linked",
            "provider": link.provider,
            "external_id": link.external_id,
            "external_login": link.external_login,
            "linked_at": link.linked_at,
        }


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
    session_id = f"sess-{uuid4().hex[:12]}"
    device_label = payload.device_label.strip()[:256]
    manager.rbac_store.create_cli_session(
        CliSessionRecord(
            session_id=session_id,
            principal_id=identity.user_id,
            device_label=device_label,
            os_name=os_label,
            client_ip=client_ip[:64],
            jti=jti,
            status="active",
            issued_at=now.isoformat(),
            expires_at=(now + timedelta(hours=1)).isoformat(),
            last_seen_at=now.isoformat(),
        )
    )
    _record_rbac_audit(
        manager,
        actor_id=identity.user_id,
        action="cli_session.create",
        resource_type="cli_session",
        resource_id=session_id,
        reason=f"Created CLI/workstation session '{device_label}'",
        metadata={"device_label": device_label, "os_name": os_label},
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
        revoked_at = datetime.now(UTC).isoformat()
        revoked = manager.rbac_store.revoke_api_token(token_id, revoked_at)
        if revoked:
            manager.rbac_store.record_audit_event(
                AuditLogEntry(
                    event_id=f"aud-{uuid4().hex[:12]}",
                    timestamp=revoked_at,
                    actor_id=identity.user_id,
                    action=Permission.RBAC_TOKENS_OWN,
                    resource_type="api_token",
                    resource_id=token_id,
                    outcome="allow",
                    reason=f"Revoked API token '{token_id}'",
                )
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
        if suspended:
            _record_rbac_audit(
                manager,
                actor_id=identity.user_id,
                action="cli_session.suspend",
                resource_type="cli_session",
                resource_id=session_id,
                reason=f"Suspended CLI/workstation session '{session_id}'",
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
        if resumed:
            _record_rbac_audit(
                manager,
                actor_id=identity.user_id,
                action="cli_session.resume",
                resource_type="cli_session",
                resource_id=session_id,
                reason=f"Resumed CLI/workstation session '{session_id}'",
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
        if revoked:
            _record_rbac_audit(
                manager,
                actor_id=identity.user_id,
                action="cli_session.revoke",
                resource_type="cli_session",
                resource_id=session_id,
                reason=f"Revoked CLI/workstation session '{session_id}'",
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
        if count > 0:
            _record_rbac_audit(
                manager,
                actor_id=identity.user_id,
                action="cli_session.revoke_all",
                resource_type="cli_session",
                resource_id=identity.user_id,
                reason=f"Revoked {count} CLI/workstation session(s)",
                metadata={"revoked_count": count},
            )
        return {"revoked_count": count}


__all__ = ["create_auth_router"]
