"""Authentication and elevation resolution dependencies for Hexaqueue REST API.

Notes/Architectural Intent:
    Implements the Principle of Least Privilege: callers act under their natural
    identity by default, with administrative elevation asserted explicitly via
    header (`X-Hexaqueue-Elevate: true`) or query parameter (`?elevate=true` / `?admin=true`).
"""

import os
from datetime import UTC, datetime
from typing import Annotated, Any, cast
from uuid import uuid4

from fastapi import Depends, Header, HTTPException, Query, Request, status
from hexastack_auth.adapters.github_oidc import (
    DEFAULT_GITHUB_OIDC_ISSUER,
    DEFAULT_GITHUB_OIDC_JWKS_URL,
    GitHubActionsOidcAdapter,
)
from hexastack_auth.adapters.jwt import JwtSecurityAdapter
from hexastack_auth.adapters.password import Pbkdf2PasswordHasher
from hexastack_auth.domain.exceptions import AuthError
from hexastack_auth.domain.models import Identity
from hexastack_core.adapters.logging import get_logger

from hexaqueue_core.domain.rbac import (
    AuditLogEntry,
    AuthzContext,
    Permission,
    Role,
)
from hexaqueue_server.adapters.security.external_identity import (
    create_external_identity_resolver,
)
from hexaqueue_server.adapters.security.policy import (
    HexaqueuePolicyEngine,
    create_policy_engine_from_env,
)
from hexaqueue_server.ports.identity import ExternalIdentityResolverPort


def create_github_oidc_adapter_from_env() -> GitHubActionsOidcAdapter:
    """Construct a ``GitHubActionsOidcAdapter`` from server environment variables."""
    audience = (
        os.environ.get("HEXAQUEUE_GITHUB_OIDC_AUDIENCE", "hexaqueue").strip()
        or "hexaqueue"
    )
    raw_repos = os.environ.get("HEXAQUEUE_GITHUB_OIDC_ALLOWED_REPOS", "")
    allowed_repos = tuple(
        item.strip().lower() for item in raw_repos.split(",") if item and item.strip()
    )
    issuer = (
        os.environ.get(
            "HEXAQUEUE_GITHUB_OIDC_ISSUER", DEFAULT_GITHUB_OIDC_ISSUER
        ).strip()
        or DEFAULT_GITHUB_OIDC_ISSUER
    )
    jwks_uri = (
        os.environ.get(
            "HEXAQUEUE_GITHUB_OIDC_JWKS_URL", DEFAULT_GITHUB_OIDC_JWKS_URL
        ).strip()
        or DEFAULT_GITHUB_OIDC_JWKS_URL
    )
    return GitHubActionsOidcAdapter(
        audience=audience,
        allowed_repositories=allowed_repos,
        issuer=issuer,
        jwks_uri=jwks_uri,
    )


def _get_oidc_verifier(request: Request | None) -> GitHubActionsOidcAdapter:
    """Resolve ``GitHubActionsOidcAdapter`` from FastAPI app state or environment."""
    state = getattr(getattr(request, "app", None), "state", None)
    verifier = getattr(state, "github_oidc_verifier", None)
    if isinstance(verifier, GitHubActionsOidcAdapter):
        return verifier
    return create_github_oidc_adapter_from_env()


def _get_identity_resolver(
    request: Request | None,
) -> ExternalIdentityResolverPort | Any:
    """Resolve ExternalIdentityResolverPort from FastAPI app state or environment."""
    state = getattr(getattr(request, "app", None), "state", None)
    resolver = getattr(state, "external_identity_resolver", None)
    if resolver is not None and hasattr(
        resolver, "find_principal_by_external_identity"
    ):
        return resolver
    return create_external_identity_resolver()


def _extract_principal_id(matched: Any) -> str:
    """Normalize resolver return value (str or RbacPrincipal-like) into principal_id."""
    if matched is None:
        return "default"
    if isinstance(matched, str):
        return matched.strip() or "default"
    if not getattr(matched, "is_active", True):
        return "default"
    principal_id = getattr(matched, "principal_id", None)
    return str(principal_id).strip() or "default" if principal_id else "default"


def _verify_jwt_identity(
    token: str | None,
    request: Request | None,
) -> Identity | None:
    """Verify an HS256 Dashboard/CLI JWT if HEXAQUEUE_JWT_SECRET is configured."""
    if not token or token.startswith("hxq_"):
        return None
    jwt_secret = os.environ.get("HEXAQUEUE_JWT_SECRET", "").strip()
    if not jwt_secret:
        return None
    try:
        adapter = JwtSecurityAdapter(secret_key=jwt_secret, issuer="hexaqueue")
        return adapter.verify_token(token)
    except (AuthError, Exception):
        return None


def _is_jwt_admin(identity: Identity | None, request: Request | None) -> bool:
    """Return True if a verified JWT identity holds the admin role."""
    if identity is None:
        return False
    if "admin" in {str(r).lower() for r in identity.roles}:
        return True
    rbac_store = _get_rbac_store(request) if request is not None else None
    principal = (
        rbac_store.get_principal(identity.user_id)
        if rbac_store is not None and hasattr(rbac_store, "get_principal")
        else None
    )
    return bool(
        principal is not None
        and getattr(principal, "is_active", True)
        and "admin" in {str(r).lower() for r in getattr(principal, "roles", ())}
    )


def get_auth_context(
    x_hexaqueue_user: Annotated[str | None, Header()] = None,
    user: Annotated[str | None, Query()] = None,
    x_hexaqueue_elevate: Annotated[bool, Header()] = False,
    elevate: Annotated[bool, Query()] = False,
    admin: Annotated[bool, Query()] = False,
    x_hexaqueue_admin_token: Annotated[str | None, Header()] = None,
    admin_token: Annotated[str | None, Query()] = None,
    authorization: Annotated[str | None, Header()] = None,
    x_hexaqueue_github_oidc: Annotated[str | None, Header()] = None,
    request: Request = cast("Request", None),
) -> tuple[str, bool]:
    """Resolve requesting user identity and elevation status.

    Args:
        x_hexaqueue_user: User identity from X-Hexaqueue-User header.
        user: User identity from user query parameter.
        x_hexaqueue_elevate: Elevation flag from X-Hexaqueue-Elevate header.
        elevate: Elevation flag from elevate query parameter.
        admin: Administrative elevation flag from admin query parameter.
        x_hexaqueue_admin_token: Administrative bearer token from header.
        admin_token: Administrative token from query parameter.
        authorization: Optional Bearer JWT from ``Authorization`` header.
        x_hexaqueue_github_oidc: Optional GitHub Actions OIDC JWT from
            ``X-Hexaqueue-GitHub-OIDC`` header.
        request: FastAPI Request object (injected automatically).

    Returns:
        Tuple of (resolved_user_id, is_elevated).

    Raises:
        HTTPException: If admin elevation is asserted with invalid credentials,
            or if a GitHub OIDC JWT is invalid/forged/missing when required.

    Notes/Architectural Intent:
        Centralized authentication and elevation resolution dependency for REST endpoints.
        When ``X-Hexaqueue-GitHub-OIDC`` is present, the JWT is cryptographically
        verified and mapped via ``find_principal_by_external_identity("github", actor_id)``
        without trusting unverified headers or environment variables.
    """
    bearer_token = (
        authorization[7:].strip()
        if isinstance(authorization, str) and authorization.startswith("Bearer ")
        else None
    )
    provided_token = x_hexaqueue_admin_token or admin_token or bearer_token
    jwt_identity = _verify_jwt_identity(provided_token, request)

    requested_elevation = bool(x_hexaqueue_elevate or elevate or admin)
    if requested_elevation:
        configured_token = os.environ.get("HEXAQUEUE_ADMIN_TOKEN")
        if (configured_token is not None and provided_token == configured_token) or (
            _is_jwt_admin(jwt_identity, request)
        ):
            is_elevated = True
        elif configured_token is not None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Invalid or missing administrative elevation token.",
            )
        elif os.environ.get("HEXAQUEUE_ALLOW_ANONYMOUS_ADMIN", "0") != "1":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Administrative elevation requires HEXAQUEUE_ADMIN_TOKEN to be configured.",
            )
        else:
            is_elevated = True
    else:
        is_elevated = False

    if x_hexaqueue_github_oidc is not None:
        verifier = _get_oidc_verifier(request)
        try:
            claims = verifier.verify_claims(x_hexaqueue_github_oidc)
        except AuthError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=str(exc),
            ) from exc
        resolver = _get_identity_resolver(request)
        matched = resolver.find_principal_by_external_identity(
            "github", claims.actor_id
        )
        user_id = _extract_principal_id(matched)
        if user_id == "default":
            get_logger(__name__).warning(
                f"Verified GitHub OIDC token for actor_id={claims.actor_id} "
                f"repo={getattr(claims, 'repository', '')} did not match any "
                "active local principal; defaulting owner to 'default'."
            )
    elif (
        os.environ.get("HEXAQUEUE_REQUIRE_GITHUB_OIDC", "0") == "1" and not is_elevated
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing required GitHub OIDC token (X-Hexaqueue-GitHub-OIDC).",
        )
    else:
        user_id = (
            x_hexaqueue_user
            or user
            or (jwt_identity.user_id if jwt_identity is not None else "default")
        )

    return user_id, is_elevated


def _get_rbac_store(request: Request | None) -> Any:
    state = getattr(getattr(request, "app", None), "state", None)
    return getattr(state, "rbac_store", None)


def _get_policy_engine(request: Request | None) -> HexaqueuePolicyEngine:
    state = getattr(getattr(request, "app", None), "state", None)
    engine = getattr(state, "policy_engine", None)
    if isinstance(engine, HexaqueuePolicyEngine):
        return engine
    return create_policy_engine_from_env()


def _resolve_bot_token(raw_token: str, rbac_store: Any) -> AuthzContext | None:
    """Verify a scoped ``hxq_<prefix>.<secret>`` API/bot token against ``rbac_store``."""
    if "." not in raw_token or rbac_store is None:
        return None
    prefix, secret = raw_token.split(".", 1)
    token_spec = rbac_store.get_api_token_by_prefix(prefix)
    if token_spec is None or not token_spec.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or revoked API token.",
        )
    if token_spec.expires_at is not None:
        exp = datetime.fromisoformat(token_spec.expires_at.replace("Z", "+00:00"))
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=UTC)
        if exp <= datetime.now(UTC):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="API token has expired.",
            )
    hasher = Pbkdf2PasswordHasher()
    if not hasher.verify_password(secret, token_spec.hashed_secret):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API token secret.",
        )
    return AuthzContext(
        principal_id=token_spec.principal_id,
        roles=frozenset({"bot"}),
        role_mask=int(Role.USER),
        permissions=token_spec.permissions,
        token_id=token_spec.token_id,
        allowed_queues=token_spec.allowed_queues or None,
        allowed_templates=token_spec.allowed_templates or None,
        max_concurrency=token_spec.max_concurrency,
    )


def _load_team_scopes(rbac_store: Any, user_id: str) -> tuple[set[str], set[str]]:
    """Load ``(project_ids, lead_team_ids)`` from ``rbac_store`` when supported."""
    project_ids: set[str] = set()
    lead_team_ids: set[str] = set()
    if rbac_store is None or not hasattr(rbac_store, "list_principal_teams"):
        return project_ids, lead_team_ids
    for m in rbac_store.list_principal_teams(user_id):
        tid = str(getattr(m, "team_id", "")).strip()
        if not tid:
            continue
        project_ids.add(tid)
        if str(getattr(m, "role", "")).strip().lower() == "lead":
            lead_team_ids.add(tid)
    return project_ids, lead_team_ids


def get_authz_context(
    auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
    x_hexaqueue_token: Annotated[str | None, Header()] = None,
    x_hexaqueue_roles: Annotated[str | None, Header()] = None,
    x_hexaqueue_active_role: Annotated[str | None, Header()] = None,
    request: Request = cast("Request", None),
) -> AuthzContext:
    """Resolve full ``AuthzContext`` with bitmask roles, permissions, and bot scope.

    Args:
        auth: Base ``(user_id, is_elevated)`` tuple from ``get_auth_context``.
        x_hexaqueue_token: Optional scoped API/bot token (``<prefix>.<secret>``).
        x_hexaqueue_roles: Optional comma-separated role claims for test/dev callers.
        x_hexaqueue_active_role: Optional step-down active role for UI view switching.
        request: FastAPI Request object.

    Returns:
        Compiled frozen ``AuthzContext``.
    """
    rbac_store = _get_rbac_store(request)
    if x_hexaqueue_token:
        bot_ctx = _resolve_bot_token(x_hexaqueue_token, rbac_store)
        if bot_ctx is not None:
            return bot_ctx

    user_id, is_elevated = auth
    principal = (
        rbac_store.get_principal(user_id)
        if rbac_store is not None and hasattr(rbac_store, "get_principal")
        else None
    )
    if principal is not None:
        if not principal.is_active:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Principal account is disabled.",
            )
        roles = set(principal.roles)
        if is_elevated:
            roles.add("admin")
        project_ids, lead_team_ids = _load_team_scopes(rbac_store, user_id)
        return AuthzContext.from_roles(
            user_id,
            roles,
            explicit_permissions=principal.permissions,
            project_ids=project_ids,
            lead_team_ids=lead_team_ids,
            active_role=x_hexaqueue_active_role,
        )

    if is_elevated:
        roles = {"admin"}
    elif x_hexaqueue_roles:
        roles = {r.strip().lower() for r in x_hexaqueue_roles.split(",") if r.strip()}
    else:
        roles = {"user"}

    return AuthzContext.from_roles(
        user_id,
        roles,
        active_role=x_hexaqueue_active_role,
    )


def require_permission(
    *permissions: str | Permission,
    resource_type: str = "cluster",
) -> Any:
    """FastAPI dependency factory enforcing that caller holds at least one permission.

    Args:
        *permissions: Allowed dot-notation permission(s).
        resource_type: Logical resource type for audit logging.

    Returns:
        FastAPI dependency returning the verified ``AuthzContext``.
    """

    def _dependency(
        ctx: Annotated[AuthzContext, Depends(get_authz_context)],
        request: Request = cast("Request", None),
    ) -> AuthzContext:
        engine = _get_policy_engine(request)
        if any(
            engine.evaluate(ctx, str(p), resource=resource_type) for p in permissions
        ):
            return ctx

        rbac_store = _get_rbac_store(request)
        if rbac_store is not None and hasattr(rbac_store, "record_audit_event"):
            rbac_store.record_audit_event(
                AuditLogEntry(
                    event_id=f"aud-{uuid4().hex[:12]}",
                    timestamp=datetime.now(UTC).isoformat(),
                    actor_id=ctx.principal_id,
                    action=",".join(str(p) for p in permissions),
                    resource_type=resource_type,
                    resource_id=str(getattr(getattr(request, "url", None), "path", "")),
                    outcome="deny",
                    reason="Missing required RBAC permission",
                )
            )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Insufficient permissions; requires one of: "
                + ", ".join(str(p) for p in permissions)
            ),
        )

    return _dependency


__all__ = [
    "get_auth_context",
    "get_authz_context",
    "require_permission",
]
