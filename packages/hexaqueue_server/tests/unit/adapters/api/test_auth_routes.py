"""Unit tests for cluster ``/auth`` routes mounted on ``hexaqueue-server`` (#407)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from hexastack_auth.adapters.password import Pbkdf2PasswordHasher

from hexaqueue_core.domain.rbac import TeamMembership, TeamSpec
from hexaqueue_server.adapters.api.app import create_server_app
from hexaqueue_server.adapters.rbac_store import InMemoryRbacPolicyAdapter
from hexaqueue_server.domain.rbac import RbacPrincipal

_JWT_SECRET = "test-cluster-auth-secret-0123456789abcdef"


def _make_client(
    monkeypatch: pytest.MonkeyPatch,
    *,
    set_jwt_secret: bool = True,
) -> tuple[TestClient, InMemoryRbacPolicyAdapter]:
    if set_jwt_secret:
        monkeypatch.setenv("HEXAQUEUE_JWT_SECRET", _JWT_SECRET)
    else:
        monkeypatch.delenv("HEXAQUEUE_JWT_SECRET", raising=False)
    monkeypatch.setenv("HEXAQUEUE_REQUIRE_HTTPS", "0")
    store = InMemoryRbacPolicyAdapter()
    store.create_team(TeamSpec(team_id="frontend", name="Frontend"))
    store.upsert_principal(
        RbacPrincipal(
            principal_id="frank",
            hashed_secret=Pbkdf2PasswordHasher().hash_password("frank-pass"),
            roles=frozenset({"user"}),
            is_active=True,
        )
    )
    store.upsert_team_membership(
        TeamMembership(team_id="frontend", principal_id="frank", role="member")
    )
    app = create_server_app()
    app.state.rbac_store = store
    return TestClient(app), store


def test_cluster_auth_login_me_and_cli_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify POST /auth/login issues JWT, records CLI session, and feeds GET /auth/me."""
    client, store = _make_client(monkeypatch)
    login_resp = client.post(
        "/auth/login",
        json={
            "username": "frank",
            "password": "frank-pass",
            "device_label": "frank-laptop",
            "os_name": "Linux",
        },
    )
    assert login_resp.status_code == 200
    body = login_resp.json()
    assert body["user_id"] == "frank"
    assert body["is_admin"] is False
    token = body["access_token"]
    assert isinstance(token, str) and len(token) > 20

    sessions = store.list_cli_sessions("frank")
    assert len(sessions) == 1
    assert sessions[0].device_label == "frank-laptop"

    me_resp = client.get(
        "/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert me_resp.status_code == 200
    assert me_resp.json()["user_id"] == "frank"

    logout_resp = client.post("/auth/logout")
    assert logout_resp.status_code == 200
    assert logout_resp.json()["status"] == "logged_out"


def test_cluster_auth_rejects_bad_password_and_missing_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify wrong password returns 401 and missing JWT secret returns 503."""
    client, _ = _make_client(monkeypatch, set_jwt_secret=True)
    bad_resp = client.post(
        "/auth/login",
        json={"username": "frank", "password": "wrong-password"},
    )
    assert bad_resp.status_code == 401

    no_secret_client, _ = _make_client(monkeypatch, set_jwt_secret=False)
    unconfigured_resp = no_secret_client.post(
        "/auth/login",
        json={"username": "frank", "password": "frank-pass"},
    )
    assert unconfigured_resp.status_code == 503


def test_cluster_auth_me_errors_team_lead_and_missing_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cover /auth/me 401 paths, team_lead role derivation, no device_label, and 503 store."""
    client, store = _make_client(monkeypatch)
    no_tok = client.get("/auth/me")
    assert no_tok.status_code == 401

    bad_tok = client.get(
        "/auth/me",
        headers={"Authorization": "Bearer not-a-valid-jwt"},
    )
    assert bad_tok.status_code == 401

    # Promote frank to frontend lead and log in without device_label
    store.upsert_team_membership(
        TeamMembership(team_id="frontend", principal_id="frank", role="lead")
    )
    lead_login = client.post(
        "/auth/login",
        json={"username": "frank", "password": "frank-pass"},
    )
    assert lead_login.status_code == 200
    assert "team_lead" in lead_login.json()["roles"]
    assert store.list_cli_sessions("frank") == []

    # Missing rbac_store -> 503
    no_store_app = create_server_app()
    no_store_app.state.rbac_store = None
    no_store_resp = TestClient(no_store_app).post(
        "/auth/login",
        json={"username": "frank", "password": "frank-pass"},
    )
    assert no_store_resp.status_code == 503
