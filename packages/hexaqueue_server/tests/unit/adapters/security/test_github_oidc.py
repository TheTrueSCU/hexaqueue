"""Unit and negative-control tests for GitHubOidcVerifier."""

from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from hexaqueue_server.adapters.security.github_oidc import (
    DEFAULT_GITHUB_OIDC_AUDIENCE,
    DEFAULT_GITHUB_OIDC_ISSUER,
    GitHubOidcVerificationError,
    GitHubOidcVerifier,
)


def _generate_rsa_pair() -> tuple[rsa.RSAPrivateKey, rsa.RSAPublicKey]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return private_key, private_key.public_key()


def _sign_oidc_jwt(
    private_key: rsa.RSAPrivateKey,
    *,
    issuer: str = DEFAULT_GITHUB_OIDC_ISSUER,
    audience: str = DEFAULT_GITHUB_OIDC_AUDIENCE,
    repository: str = "TheTrueSCU/hexaqueue",
    actor_id: str | None = "57961660",
    actor: str = "TheTrueSCU",
    exp_offset_seconds: int = 300,
    sub: str = "repo:TheTrueSCU/hexaqueue:ref:refs/heads/main",
) -> str:
    now = datetime.now(tz=UTC)
    payload: dict[str, Any] = {
        "iss": issuer,
        "aud": audience,
        "sub": sub,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=exp_offset_seconds)).timestamp()),
        "repository": repository,
        "repository_owner": repository.split("/", 1)[0] if "/" in repository else "",
        "actor": actor,
        "workflow_ref": "TheTrueSCU/hexaqueue/.github/workflows/ci.yml@refs/heads/main",
    }
    if actor_id is not None:
        payload["actor_id"] = actor_id
    return jwt.encode(payload, private_key, algorithm="RS256", headers={"kid": "gh-1"})


def test_github_oidc_verifier_accepts_valid_token() -> None:
    """Verify valid RS256 GitHub OIDC JWT resolves actor_id and repository."""
    priv, pub = _generate_rsa_pair()
    verifier = GitHubOidcVerifier(
        audience="hexaqueue",
        allowed_repositories=("TheTrueSCU/hexaqueue",),
        signing_key_resolver=lambda _tok: pub,
    )
    token = _sign_oidc_jwt(priv)
    claims = verifier.verify(token)
    assert claims.actor_id == "57961660"
    assert claims.actor == "TheTrueSCU"
    assert claims.repository == "TheTrueSCU/hexaqueue"


def test_github_oidc_verifier_supports_owner_wildcard() -> None:
    """Verify owner/* wildcard allowlist matches repositories in that org."""
    priv, pub = _generate_rsa_pair()
    verifier = GitHubOidcVerifier(
        allowed_repositories=("TheTrueSCU/*",),
        signing_key_resolver=lambda _tok: pub,
    )
    token = _sign_oidc_jwt(priv, repository="TheTrueSCU/hexastack")
    claims = verifier.verify(token)
    assert claims.repository == "TheTrueSCU/hexastack"


def test_github_oidc_verifier_rejects_forged_signature() -> None:
    """Negative control: reject JWT signed by an untrusted private key."""
    _priv, pub = _generate_rsa_pair()
    attacker_priv, _attacker_pub = _generate_rsa_pair()
    verifier = GitHubOidcVerifier(
        allowed_repositories=("TheTrueSCU/hexaqueue",),
        signing_key_resolver=lambda _tok: pub,
    )
    forged = _sign_oidc_jwt(attacker_priv)
    with pytest.raises(GitHubOidcVerificationError, match="verification failed"):
        verifier.verify(forged)


def test_github_oidc_verifier_rejects_wrong_audience() -> None:
    """Negative control: reject JWT with wrong aud claim."""
    priv, pub = _generate_rsa_pair()
    verifier = GitHubOidcVerifier(
        audience="hexaqueue",
        allowed_repositories=("TheTrueSCU/hexaqueue",),
        signing_key_resolver=lambda _tok: pub,
    )
    wrong_aud = _sign_oidc_jwt(priv, audience="https://github.com/other")
    with pytest.raises(GitHubOidcVerificationError, match="verification failed"):
        verifier.verify(wrong_aud)


def test_github_oidc_verifier_rejects_wrong_issuer() -> None:
    """Negative control: reject JWT with wrong iss claim."""
    priv, pub = _generate_rsa_pair()
    verifier = GitHubOidcVerifier(
        allowed_repositories=("TheTrueSCU/hexaqueue",),
        signing_key_resolver=lambda _tok: pub,
    )
    wrong_iss = _sign_oidc_jwt(priv, issuer="https://evil.example.com")
    with pytest.raises(GitHubOidcVerificationError, match="verification failed"):
        verifier.verify(wrong_iss)


def test_github_oidc_verifier_rejects_expired_token() -> None:
    """Negative control: reject expired JWT."""
    priv, pub = _generate_rsa_pair()
    verifier = GitHubOidcVerifier(
        allowed_repositories=("TheTrueSCU/hexaqueue",),
        signing_key_resolver=lambda _tok: pub,
    )
    expired = _sign_oidc_jwt(priv, exp_offset_seconds=-60)
    with pytest.raises(GitHubOidcVerificationError, match="verification failed"):
        verifier.verify(expired)


def test_github_oidc_verifier_rejects_untrusted_repository() -> None:
    """Negative control: reject JWT from an untrusted or fork repository."""
    priv, pub = _generate_rsa_pair()
    verifier = GitHubOidcVerifier(
        allowed_repositories=("TheTrueSCU/hexaqueue",),
        signing_key_resolver=lambda _tok: pub,
    )
    untrusted = _sign_oidc_jwt(priv, repository="fork-attacker/hexaqueue")
    with pytest.raises(GitHubOidcVerificationError, match="Untrusted"):
        verifier.verify(untrusted)


def test_github_oidc_verifier_rejects_when_allowlist_empty() -> None:
    """Negative control: fail closed when no allowed repositories are configured."""
    priv, pub = _generate_rsa_pair()
    verifier = GitHubOidcVerifier(
        allowed_repositories=(),
        signing_key_resolver=lambda _tok: pub,
    )
    token = _sign_oidc_jwt(priv)
    with pytest.raises(GitHubOidcVerificationError, match="No trusted GitHub"):
        verifier.verify(token)


def test_github_oidc_verifier_rejects_missing_actor_id_and_empty_token() -> None:
    """Negative control: reject empty token string or missing actor_id claim."""
    priv, pub = _generate_rsa_pair()
    verifier = GitHubOidcVerifier(
        allowed_repositories=("TheTrueSCU/hexaqueue",),
        signing_key_resolver=lambda _tok: pub,
    )
    with pytest.raises(GitHubOidcVerificationError, match="Empty"):
        verifier.verify("   ")

    no_actor_id = _sign_oidc_jwt(priv, actor_id=None)
    with pytest.raises(GitHubOidcVerificationError, match="actor_id"):
        verifier.verify(no_actor_id)
