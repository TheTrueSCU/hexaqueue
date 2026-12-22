"""Tests for get_auth_context authentication and elevation dependency."""

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from hexaqueue_server.adapters.api.app import create_server_app
from hexaqueue_server.adapters.api.auth import get_auth_context


def test_auth_context_default_identity() -> None:
    """Verify default identity when no headers or query parameters provided."""
    user_id, is_elevated = get_auth_context()
    assert user_id == "default"
    assert is_elevated is False


def test_auth_context_explicit_user_headers_and_query() -> None:
    """Verify explicit user extraction from header or query parameter."""
    user_header, _ = get_auth_context(x_hexaqueue_user="alice")
    assert user_header == "alice"

    user_query, _ = get_auth_context(user="bob")
    assert user_query == "bob"


def test_auth_context_anonymous_admin_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify administrative elevation succeeds when anonymous admin is permitted."""
    monkeypatch.setenv("HEXAQUEUE_ALLOW_ANONYMOUS_ADMIN", "1")
    monkeypatch.delenv("HEXAQUEUE_ADMIN_TOKEN", raising=False)

    user_id, is_elevated = get_auth_context(elevate=True)
    assert user_id == "default"
    assert is_elevated is True


def test_auth_context_anonymous_admin_forbidden_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify elevation without token fails when anonymous admin is not permitted."""
    monkeypatch.setenv("HEXAQUEUE_ALLOW_ANONYMOUS_ADMIN", "0")
    monkeypatch.delenv("HEXAQUEUE_ADMIN_TOKEN", raising=False)

    with pytest.raises(HTTPException) as exc_info:
        get_auth_context(elevate=True)
    status_code = exc_info.value.status_code
    assert status_code == 403


def test_auth_context_configured_admin_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify token validation against configured HEXAQUEUE_ADMIN_TOKEN."""
    monkeypatch.setenv("HEXAQUEUE_ADMIN_TOKEN", "secret-token-123")

    # Invalid token -> 403
    with pytest.raises(HTTPException) as exc_info:
        get_auth_context(elevate=True, admin_token="wrong-token")
    err_status = exc_info.value.status_code
    assert err_status == 403

    # Valid token -> elevated
    user_id, is_elevated = get_auth_context(
        elevate=True, admin_token="secret-token-123"
    )
    assert user_id == "default"
    assert is_elevated is True


def test_auth_context_github_oidc_run_owner_attribution_and_negative_controls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify OIDC JWT attribution on POST /v1/runs and fail-closed negative controls."""
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace
    from typing import Any

    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa
    from fastapi.testclient import TestClient
    from hexastack_auth.adapters.github_oidc import (
        DEFAULT_GITHUB_OIDC_ISSUER,
        GitHubActionsOidcAdapter,
    )

    from hexaqueue_server.adapters.api.app import create_server_app
    from hexaqueue_server.adapters.security.external_identity import (
        InMemoryExternalIdentityResolverAdapter,
    )

    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub = priv.public_key()
    attacker_priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def _mint(
        signing_key: rsa.RSAPrivateKey = priv,
        *,
        aud: str = "hexaqueue",
        repo: str = "TheTrueSCU/hexaqueue",
        actor_id: str = "57961660",
        exp_delta: int = 300,
    ) -> str:
        now = datetime.now(tz=UTC)
        payload: dict[str, Any] = {
            "iss": DEFAULT_GITHUB_OIDC_ISSUER,
            "aud": aud,
            "sub": f"repo:{repo}:ref:refs/heads/main",
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(seconds=exp_delta)).timestamp()),
            "repository": repo,
            "actor_id": actor_id,
            "actor": "TheTrueSCU",
        }
        return jwt.encode(payload, signing_key, algorithm="RS256")

    class _StaticJwkClient:
        def get_jwk_set(self, *, refresh: bool = False) -> None:
            return None

        def get_signing_key_from_jwt(self, _token: str) -> SimpleNamespace:
            return SimpleNamespace(key=pub)

    app = create_server_app()
    app.state.github_oidc_verifier = GitHubActionsOidcAdapter(
        audience="hexaqueue",
        allowed_repositories=("TheTrueSCU/hexaqueue",),
        jwk_client=_StaticJwkClient(),
    )
    app.state.external_identity_resolver = InMemoryExternalIdentityResolverAdapter(
        {("github", "57961660"): "rjdw"}
    )

    client = TestClient(app)
    run_payload = {
        "run_spec": {"id": "run-oidc-1", "name": "oidc-run"},
        "jobs": [
            {
                "id": "job-oidc-1",
                "run_id": "run-oidc-1",
                "name": "pytest",
                "command": "pytest",
            }
        ],
        "dependencies": {},
    }

    # 1. Valid OIDC JWT maps linked actor_id -> rjdw (ignores spoofed X-Hexaqueue-User)
    valid_jwt = _mint()
    resp_ok = client.post(
        "/v1/runs",
        json=run_payload,
        headers={
            "X-Hexaqueue-GitHub-OIDC": valid_jwt,
            "X-Hexaqueue-User": "spoofed-user",
        },
    )
    assert resp_ok.status_code == 201
    report = resp_ok.json()
    assert report["owner"] == "rjdw"

    jobs_resp = client.get(
        "/v1/jobs?run_id=run-oidc-1",
        headers={"X-Hexaqueue-GitHub-OIDC": valid_jwt},
    )
    assert jobs_resp.status_code == 200
    jobs_list = jobs_resp.json()
    assert jobs_list[0]["owner"] == "rjdw"

    # 2. Unlinked GitHub actor_id fails closed to "default" (never uses env vars)
    monkeypatch.setenv("HEXAQUEUE_GH_ACTOR_ID", "57961660")
    unlinked_jwt = _mint(actor_id="999999")
    unlinked_payload = {
        "run_spec": {"id": "run-oidc-2", "name": "unlinked-run"},
        "jobs": [
            {
                "id": "job-oidc-2",
                "run_id": "run-oidc-2",
                "name": "pytest",
                "command": "pytest",
            }
        ],
        "dependencies": {},
    }
    resp_unlinked = client.post(
        "/v1/runs",
        json=unlinked_payload,
        headers={"X-Hexaqueue-GitHub-OIDC": unlinked_jwt},
    )
    assert resp_unlinked.status_code == 201
    assert resp_unlinked.json()["owner"] == "default"

    # 3. Negative controls: forged, wrong-aud, expired, untrusted-repo -> 401
    for bad_jwt in (
        _mint(signing_key=attacker_priv),
        _mint(aud="wrong-audience"),
        _mint(exp_delta=-60),
        _mint(repo="evil-fork/hexaqueue"),
    ):
        bad_resp = client.post(
            "/v1/runs",
            json=run_payload,
            headers={"X-Hexaqueue-GitHub-OIDC": bad_jwt},
        )
        assert bad_resp.status_code == 401

    # 4. Missing OIDC JWT when HEXAQUEUE_REQUIRE_GITHUB_OIDC=1 -> 401
    monkeypatch.setenv("HEXAQUEUE_REQUIRE_GITHUB_OIDC", "1")
    missing_resp = client.post("/v1/runs", json=run_payload)
    assert missing_resp.status_code == 401


def test_whoami_active_role_and_permission_enforcement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify /v1/auth/whoami, active-role step-down, and permission enforcement."""
    monkeypatch.setenv("HEXAQUEUE_ADMIN_TOKEN", "top-secret-admin")
    app = create_server_app()
    client = TestClient(app)

    # Default user sees user+viewer implied roles, denied notifications.read
    user_whoami = client.get("/v1/auth/whoami", headers={"X-Hexaqueue-User": "alice"})
    assert user_whoami.status_code == 200
    body = user_whoami.json()
    assert body["principal_id"] == "alice"
    assert "user" in body["roles"]
    assert "runs.submit" in body["permissions"]
    assert "notifications.write" not in body["permissions"]

    denied_notif = client.get(
        "/v1/cluster/notifications/settings",
        headers={"X-Hexaqueue-User": "alice"},
    )
    assert denied_notif.status_code == 403

    # Elevated admin stepping down to viewer cannot escalate
    step_down = client.get(
        "/v1/auth/whoami",
        headers={
            "X-Hexaqueue-User": "rjdw",
            "X-Hexaqueue-Elevate": "true",
            "X-Hexaqueue-Admin-Token": "top-secret-admin",
            "X-Hexaqueue-Active-Role": "viewer",
        },
    )
    assert step_down.status_code == 200
    step_body = step_down.json()
    assert step_body["roles"] == ["viewer"]
    assert step_body["permissions"] == ["runs.read.any"]


def test_auth_context_jwt_admin_elevation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify valid HS256 admin JWT satisfies elevate=True without static admin token."""
    from hexastack_auth.adapters.jwt import JwtSecurityAdapter
    from hexastack_auth.domain.models import Identity

    monkeypatch.setenv("HEXAQUEUE_ADMIN_TOKEN", "static-server-admin-secret")
    monkeypatch.setenv("HEXAQUEUE_JWT_SECRET", "jwt-signing-secret-1234567890")
    jwt_adapter = JwtSecurityAdapter(
        secret_key="jwt-signing-secret-1234567890",
        issuer="hexaqueue",
    )
    admin_jwt = jwt_adapter.create_token(
        Identity(user_id="rjdw", roles=frozenset({"admin", "user"}))
    )
    user_jwt = jwt_adapter.create_token(
        Identity(user_id="alice", roles=frozenset({"user"}))
    )

    uid, elevated = get_auth_context(elevate=True, x_hexaqueue_admin_token=admin_jwt)
    assert uid == "rjdw"
    assert elevated is True

    with pytest.raises(HTTPException) as exc_info:
        get_auth_context(elevate=True, x_hexaqueue_admin_token=user_jwt)
    assert exc_info.value.status_code == 403


def test_get_authz_context_derives_team_lead_from_store_memberships() -> None:
    """Verify get_authz_context sets Role.TEAM_LEAD bit when principal leads a team (#383)."""
    from types import SimpleNamespace
    from typing import cast

    from fastapi import Request

    from hexaqueue_core.domain.rbac import Role, TeamMembership
    from hexaqueue_server.adapters.api.auth import get_authz_context

    class _FakeRbacStore:
        def get_principal(self, principal_id: str) -> object | None:
            if principal_id in {"alice", "bob"}:
                return SimpleNamespace(
                    principal_id=principal_id,
                    roles=frozenset({"user"}),
                    permissions=frozenset(),
                    is_active=True,
                )
            return None

        def list_principal_teams(self, principal_id: str) -> list[TeamMembership]:
            if principal_id == "alice":
                return [
                    TeamMembership(
                        team_id="platform", principal_id="alice", role="lead"
                    ),
                    TeamMembership(team_id="ml", principal_id="alice", role="member"),
                ]
            if principal_id == "bob":
                return [TeamMembership(team_id="ml", principal_id="bob", role="member")]
            return []

    req = cast(
        "Request",
        SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace(rbac_store=_FakeRbacStore()))
        ),
    )

    alice_ctx = get_authz_context(auth=("alice", False), request=req)
    assert alice_ctx.has_role_mask(Role.TEAM_LEAD) is True
    assert alice_ctx.is_team_lead("platform") is True
    assert alice_ctx.is_team_lead("ml") is False
    assert alice_ctx.has_team_access("ml") is True

    bob_ctx = get_authz_context(auth=("bob", False), request=req)
    assert bob_ctx.has_role_mask(Role.TEAM_LEAD) is False
    assert bob_ctx.has_team_access("ml") is True
    assert bob_ctx.is_team_lead("ml") is False
