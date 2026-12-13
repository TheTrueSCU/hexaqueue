"""Authentication and elevation resolution dependencies for Hexaqueue REST API.

Notes/Architectural Intent:
    Implements the Principle of Least Privilege: callers act under their natural
    identity by default, with administrative elevation asserted explicitly via
    header (`X-Hexaqueue-Elevate: true`) or query parameter (`?elevate=true` / `?admin=true`).
"""

import os
from typing import Annotated, Any, cast

from fastapi import Header, HTTPException, Query, Request, status

from hexaqueue_server.adapters.security.external_identity import (
    create_external_identity_resolver,
)
from hexaqueue_server.adapters.security.github_oidc import (
    GitHubOidcVerificationError,
    GitHubOidcVerifier,
)
from hexaqueue_server.ports.identity import ExternalIdentityResolverPort


def _get_oidc_verifier(request: Request | None) -> GitHubOidcVerifier:
    """Resolve GitHubOidcVerifier from FastAPI app state or environment."""
    state = getattr(getattr(request, "app", None), "state", None)
    verifier = getattr(state, "github_oidc_verifier", None)
    if isinstance(verifier, GitHubOidcVerifier):
        return verifier
    return GitHubOidcVerifier.from_env()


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


def get_auth_context(
    x_hexaqueue_user: Annotated[str | None, Header()] = None,
    user: Annotated[str | None, Query()] = None,
    x_hexaqueue_elevate: Annotated[bool, Header()] = False,
    elevate: Annotated[bool, Query()] = False,
    admin: Annotated[bool, Query()] = False,
    x_hexaqueue_admin_token: Annotated[str | None, Header()] = None,
    admin_token: Annotated[str | None, Query()] = None,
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
    requested_elevation = bool(x_hexaqueue_elevate or elevate or admin)
    if requested_elevation:
        configured_token = os.environ.get("HEXAQUEUE_ADMIN_TOKEN")
        if configured_token is not None:
            provided_token = x_hexaqueue_admin_token or admin_token
            if provided_token != configured_token:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Invalid or missing administrative elevation token.",
                )
            is_elevated = True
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
            claims = verifier.verify(x_hexaqueue_github_oidc)
        except GitHubOidcVerificationError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=str(exc),
            ) from exc
        resolver = _get_identity_resolver(request)
        matched = resolver.find_principal_by_external_identity(
            "github", claims.actor_id
        )
        user_id = _extract_principal_id(matched)
    elif (
        os.environ.get("HEXAQUEUE_REQUIRE_GITHUB_OIDC", "0") == "1" and not is_elevated
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing required GitHub OIDC token (X-Hexaqueue-GitHub-OIDC).",
        )
    else:
        user_id = x_hexaqueue_user or user or "default"

    return user_id, is_elevated


__all__ = [
    "get_auth_context",
]
