"""Cryptographic GitHub Actions OIDC JWT verifier for Hexaqueue Server.

Notes/Architectural Intent:
    Verifies GitHub Actions OIDC ID tokens (`RS256`) against GitHub's JWKS,
    validating ``iss``, ``aud``, ``exp``, ``repository`` allowlist, and
    ``actor_id`` claims before mapping to local RBAC principals. Fails closed
    on any missing, expired, forged, wrong-audience, or untrusted-repository token.
"""

import os
from collections.abc import Callable, Sequence
from typing import Any

import jwt
from pydantic import BaseModel, ConfigDict, Field

DEFAULT_GITHUB_OIDC_ISSUER = "https://token.actions.githubusercontent.com"
DEFAULT_GITHUB_OIDC_JWKS_URL = (
    "https://token.actions.githubusercontent.com/.well-known/jwks"
)
DEFAULT_GITHUB_OIDC_AUDIENCE = "hexaqueue"


class GitHubOidcVerificationError(ValueError):
    """Raised when a GitHub Actions OIDC JWT fails cryptographic or claim validation."""


class VerifiedGitHubOidcClaims(BaseModel):
    """Validated claims extracted from a GitHub Actions OIDC JWT."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    actor_id: str = Field(min_length=1, description="Immutable GitHub numeric actor ID")
    actor: str = Field(default="", description="GitHub actor login")
    repository: str = Field(min_length=1, description="GitHub owner/repo slug")
    repository_owner: str = Field(default="", description="GitHub repository owner")
    sub: str = Field(min_length=1, description="OIDC subject claim")
    workflow_ref: str = Field(default="", description="GitHub workflow ref claim")


def _parse_allowed_repos(raw: str | None) -> tuple[str, ...]:
    """Parse comma-separated repository allowlist into normalized lowercase entries."""
    if not raw:
        return ()
    return tuple(
        item.strip().lower() for item in raw.split(",") if item and item.strip()
    )


def _is_repo_allowed(repo: str, allowed_repos: Sequence[str]) -> bool:
    """Return True when ``repo`` matches an explicit entry or ``owner/*`` wildcard."""
    norm_repo = repo.strip().lower()
    if "/" not in norm_repo:
        return False
    repo_owner = norm_repo.split("/", 1)[0]
    for pattern in allowed_repos:
        norm_pattern = pattern.strip().lower()
        if not norm_pattern:
            continue
        if norm_pattern == norm_repo:
            return True
        if norm_pattern.endswith("/*") and norm_pattern[:-2] == repo_owner:
            return True
    return False


class GitHubOidcVerifier:
    """Verifies GitHub Actions OIDC ID tokens using RS256 JWKS and strict claim checks."""

    def __init__(
        self,
        *,
        audience: str = DEFAULT_GITHUB_OIDC_AUDIENCE,
        allowed_repositories: Sequence[str] = (),
        issuer: str = DEFAULT_GITHUB_OIDC_ISSUER,
        jwks_url: str = DEFAULT_GITHUB_OIDC_JWKS_URL,
        jwk_client: Any | None = None,
        signing_key_resolver: Callable[[str], Any] | None = None,
        leeway_seconds: int = 0,
    ) -> None:
        """Initialize GitHub OIDC JWT verifier.

        Args:
            audience: Expected OIDC ``aud`` claim (defaults to ``'hexaqueue'``).
            allowed_repositories: Trusted ``owner/repo`` (or ``owner/*``) patterns.
            issuer: Expected OIDC ``iss`` claim.
            jwks_url: JWKS endpoint URL used when ``jwk_client`` is not injected.
            jwk_client: Optional pre-configured PyJWKClient-compatible object.
            signing_key_resolver: Optional callable ``(token) -> key`` for testing.
            leeway_seconds: Clock skew leeway in seconds for ``exp`` validation.
        """
        self.audience = audience.strip() or DEFAULT_GITHUB_OIDC_AUDIENCE
        self.allowed_repositories = tuple(
            r.strip().lower() for r in allowed_repositories if r and r.strip()
        )
        self.issuer = issuer.strip().rstrip("/")
        self.jwks_url = jwks_url
        self._signing_key_resolver = signing_key_resolver
        self._leeway_seconds = leeway_seconds
        if jwk_client is not None:
            self._jwk_client = jwk_client
        elif signing_key_resolver is None:
            self._jwk_client = jwt.PyJWKClient(jwks_url, lifespan=300)
        else:
            self._jwk_client = None

    @classmethod
    def from_env(cls) -> "GitHubOidcVerifier":
        """Construct a GitHubOidcVerifier from server environment variables.

        Returns:
            Configured GitHubOidcVerifier instance.
        """
        audience = (
            os.environ.get(
                "HEXAQUEUE_GITHUB_OIDC_AUDIENCE", DEFAULT_GITHUB_OIDC_AUDIENCE
            ).strip()
            or DEFAULT_GITHUB_OIDC_AUDIENCE
        )
        allowed_repos = _parse_allowed_repos(
            os.environ.get("HEXAQUEUE_GITHUB_OIDC_ALLOWED_REPOS")
        )
        issuer = (
            os.environ.get(
                "HEXAQUEUE_GITHUB_OIDC_ISSUER", DEFAULT_GITHUB_OIDC_ISSUER
            ).strip()
            or DEFAULT_GITHUB_OIDC_ISSUER
        )
        jwks_url = (
            os.environ.get(
                "HEXAQUEUE_GITHUB_OIDC_JWKS_URL", DEFAULT_GITHUB_OIDC_JWKS_URL
            ).strip()
            or DEFAULT_GITHUB_OIDC_JWKS_URL
        )
        return cls(
            audience=audience,
            allowed_repositories=allowed_repos,
            issuer=issuer,
            jwks_url=jwks_url,
        )

    def _resolve_key(self, token: str) -> Any:
        if self._signing_key_resolver is not None:
            return self._signing_key_resolver(token)
        if self._jwk_client is None:
            msg = "No JWKS client or signing key resolver configured."
            raise GitHubOidcVerificationError(msg)
        signing_key = self._jwk_client.get_signing_key_from_jwt(token)
        return signing_key.key

    def verify(self, token: str) -> VerifiedGitHubOidcClaims:
        """Cryptographically verify a GitHub Actions OIDC JWT and its required claims.

        Args:
            token: Raw compact JWT string from ``X-Hexaqueue-GitHub-OIDC``.

        Returns:
            VerifiedGitHubOidcClaims containing validated ``actor_id`` and ``repository``.

        Raises:
            GitHubOidcVerificationError: If signature, ``iss``, ``aud``, ``exp``,
                ``repository``, or ``actor_id`` validation fails.
        """
        raw_token = token.strip()
        if not raw_token:
            raise GitHubOidcVerificationError("Empty GitHub OIDC token.")

        if not self.allowed_repositories:
            raise GitHubOidcVerificationError(
                "No trusted GitHub repositories configured for OIDC verification "
                "(HEXAQUEUE_GITHUB_OIDC_ALLOWED_REPOS)."
            )

        try:
            key = self._resolve_key(raw_token)
            payload = jwt.decode(
                raw_token,
                key=key,
                algorithms=["RS256"],
                audience=self.audience,
                issuer=self.issuer,
                leeway=self._leeway_seconds,
                options={
                    "require": ["exp", "iss", "aud", "sub"],
                    "verify_signature": True,
                    "verify_exp": True,
                    "verify_aud": True,
                    "verify_iss": True,
                },
            )
        except GitHubOidcVerificationError:
            raise
        except jwt.PyJWTError as exc:
            raise GitHubOidcVerificationError(
                f"GitHub OIDC JWT verification failed: {exc}"
            ) from exc
        except Exception as exc:
            raise GitHubOidcVerificationError(
                f"GitHub OIDC key resolution failed: {exc}"
            ) from exc

        repository = str(payload.get("repository") or "").strip()
        if not repository or not _is_repo_allowed(
            repository, self.allowed_repositories
        ):
            raise GitHubOidcVerificationError(
                f"Untrusted or missing GitHub OIDC repository claim: {repository!r}"
            )

        actor_id = str(payload.get("actor_id") or "").strip()
        if not actor_id:
            raise GitHubOidcVerificationError(
                "Missing required GitHub OIDC actor_id claim."
            )

        return VerifiedGitHubOidcClaims(
            actor_id=actor_id,
            actor=str(payload.get("actor") or "").strip(),
            repository=repository,
            repository_owner=str(payload.get("repository_owner") or "").strip(),
            sub=str(payload.get("sub") or "").strip(),
            workflow_ref=str(payload.get("workflow_ref") or "").strip(),
        )


__all__ = [
    "DEFAULT_GITHUB_OIDC_AUDIENCE",
    "DEFAULT_GITHUB_OIDC_ISSUER",
    "DEFAULT_GITHUB_OIDC_JWKS_URL",
    "GitHubOidcVerificationError",
    "GitHubOidcVerifier",
    "VerifiedGitHubOidcClaims",
]
