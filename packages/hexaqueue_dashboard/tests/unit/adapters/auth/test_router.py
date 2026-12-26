"""Unit tests for Hexaqueue Dashboard hexastack-auth RBAC and HTTPS transport."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from hexastack_auth.adapters.password import Pbkdf2PasswordHasher
from hexastack_auth.domain.models import Identity

from hexaqueue_core.adapters.queue.in_memory import InMemoryJobQueueAdapter
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.resources import ResourceRequirements
from hexaqueue_core.domain.run import RunSpec
from hexaqueue_dashboard.adapters.auth import (
    SESSION_COOKIE_NAME,
    DashboardAuthManager,
    LoginRequest,
    create_auth_router,
    require_roles,
)
from hexaqueue_dashboard.infra.app import create_dashboard_app
from hexaqueue_server.adapters.local import LocalSchedulerControllerAdapter
from hexaqueue_server.adapters.rbac_store import SqliteRbacPolicyAdapter
from hexaqueue_server.domain.models import RunSubmission
from hexaqueue_server.domain.rbac import RbacPrincipal
from hexaqueue_server.infra.cqrs import create_hexaqueue_execution_pipeline


def _build_seeded_client(
    monkeypatch: pytest.MonkeyPatch,
    *,
    base_url: str = "https://testserver",
) -> tuple[TestClient, DashboardAuthManager]:
    """Create a hermetic TestClient with rjdw (admin) and hexaqueue-ci (ci) jobs."""
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)
    rjdw_job = JobSpec(
        id="job-rjdw-1",
        run_id="run-rjdw",
        name="admin-task",
        command="echo admin",
        resources=ResourceRequirements(cpus=1, ram_mb=512),
        tags=["owner:rjdw"],
    )
    ci_job = JobSpec(
        id="job-ci-1",
        run_id="run-ci",
        name="ci-task",
        command="echo ci",
        resources=ResourceRequirements(cpus=1, ram_mb=512),
        tags=["owner:hexaqueue-ci"],
    )
    asyncio.run(
        controller.submit_run(
            RunSubmission(
                run_spec=RunSpec(id="run-rjdw", name="rjdw-run", tags=["owner:rjdw"]),
                jobs=[rjdw_job],
            )
        )
    )
    asyncio.run(
        controller.submit_run(
            RunSubmission(
                run_spec=RunSpec(
                    id="run-ci", name="ci-run", tags=["owner:hexaqueue-ci"]
                ),
                jobs=[ci_job],
            )
        )
    )
    pipeline = create_hexaqueue_execution_pipeline(controller=controller)
    rbac_store = SqliteRbacPolicyAdapter(":memory:")
    auth_manager = DashboardAuthManager(
        jwt_secret="test-jwt-secret-key-at-least-32-bytes-long",
        rbac_store=rbac_store,
    )
    rbac_store.upsert_principal(
        RbacPrincipal(
            principal_id="rjdw",
            hashed_secret=auth_manager.hash_secret("rjdw-web-secret"),
            roles=frozenset({"admin"}),
        )
    )
    rbac_store.upsert_principal(
        RbacPrincipal(
            principal_id="hexaqueue-ci",
            hashed_secret=auth_manager.hash_secret("ci-api-secret"),
            roles=frozenset({"ci"}),
        )
    )

    monkeypatch.setenv("HEXAQUEUE_ALLOW_ANONYMOUS_ADMIN", "0")
    monkeypatch.setenv("HEXAQUEUE_REQUIRE_HTTPS", "1")
    app = create_dashboard_app(
        pipeline=pipeline,
        auth_manager=auth_manager,
        enable_ui=False,
    )
    return TestClient(app, base_url=base_url), auth_manager


def test_dashboard_auth_rbac_and_kill_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify rjdw can kill hexaqueue-ci jobs while hexaqueue-ci cannot kill rjdw jobs."""
    client, _ = _build_seeded_client(monkeypatch)
    with client:
        unauth_resp = client.get("/dashboard/auth/me")
        unauth_code = unauth_resp.status_code
        assert unauth_code == 401

        # Authenticate as hexaqueue-ci over Tailscale-style X-Forwarded-Proto: https
        ci_login = client.post(
            "/dashboard/auth/login",
            json={"username": "hexaqueue-ci", "password": "ci-api-secret"},
            headers={"X-Forwarded-Proto": "https"},
        )
        ci_status = ci_login.status_code
        assert ci_status == 200
        ci_cookie = ci_login.cookies.get(SESSION_COOKIE_NAME)
        assert ci_cookie is not None
        set_cookie_hdr = ci_login.headers.get("set-cookie", "")
        assert "HttpOnly" in set_cookie_hdr
        assert "Secure" in set_cookie_hdr

        # hexaqueue-ci cannot kill rjdw's job even when attempting elevate=True in body
        ci_kill_rjdw = client.post(
            "/dashboard/jobs/job-rjdw-1/action",
            json={"action": "cancel", "elevate": True},
        )
        ci_kill_rjdw_code = ci_kill_rjdw.status_code
        assert ci_kill_rjdw_code == 403

        # hexaqueue-ci can kill its own job
        ci_kill_own = client.post(
            "/dashboard/jobs/job-ci-1/action",
            json={"action": "cancel"},
        )
        ci_kill_own_code = ci_kill_own.status_code
        assert ci_kill_own_code == 200

        # Sign in as rjdw (admin)
        admin_login = client.post(
            "/dashboard/auth/login",
            json={"username": "rjdw", "password": "rjdw-web-secret"},
            headers={"X-Forwarded-Proto": "https"},
        )
        admin_status = admin_login.status_code
        assert admin_status == 200
        admin_data = admin_login.json()
        assert admin_data["user_id"] == "rjdw"
        assert admin_data["is_admin"] is True

        # rjdw can kill any job (including hexaqueue-ci's)
        admin_kill_ci = client.post(
            "/dashboard/jobs/job-ci-1/action",
            json={"action": "cancel"},
        )
        admin_kill_ci_code = admin_kill_ci.status_code
        assert admin_kill_ci_code == 200


def test_dashboard_rejects_non_https_non_loopback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify non-loopback plaintext HTTP is rejected when HTTPS is required."""
    client, _ = _build_seeded_client(monkeypatch, base_url="http://testserver")
    with client:
        resp = client.get(
            "/dashboard/auth/me",
            headers={"X-Forwarded-For": "203.0.113.10", "X-Forwarded-Proto": "http"},
        )
        code = resp.status_code
        assert code == 403


def test_login_request_redacts_secret_in_repr() -> None:
    """Verify LoginRequest SecretStr never leaks raw credentials in logs/repr."""
    req = LoginRequest(username="rjdw", password="super-secret-value")
    rendered = repr(req)
    assert "super-secret-value" not in rendered


def test_require_roles_single_any_and_all(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify generalized require_roles dependency for single, any, and all role modes."""
    monkeypatch.setenv("HEXAQUEUE_REQUIRE_HTTPS", "1")
    store = SqliteRbacPolicyAdapter(":memory:")
    manager = DashboardAuthManager(
        jwt_secret="test-jwt-secret-key-at-least-32-bytes-long",
        rbac_store=store,
    )
    app = FastAPI()
    app.state.auth_manager = manager

    @app.get("/any-op")
    def any_op(
        identity: Annotated[Identity, Depends(require_roles("admin", "operator"))],
    ) -> dict[str, str]:
        return {"user": identity.user_id}

    @app.get("/all-roles")
    def all_roles(
        identity: Annotated[
            Identity, Depends(require_roles("admin", "operator", match_all=True))
        ],
    ) -> dict[str, str]:
        return {"user": identity.user_id}

    op_token = manager.issue_token(
        Identity(user_id="ops-1", roles=frozenset({"operator"}), is_authenticated=True)
    )
    both_token = manager.issue_token(
        Identity(
            user_id="rjdw",
            roles=frozenset({"admin", "operator"}),
            is_authenticated=True,
        )
    )

    with TestClient(app, base_url="https://testserver") as client:
        unauth_code = client.get("/any-op").status_code
        assert unauth_code == 401

        any_ok = client.get("/any-op", headers={"Authorization": f"Bearer {op_token}"})
        assert any_ok.status_code == 200

        all_denied = client.get(
            "/all-roles", headers={"Authorization": f"Bearer {op_token}"}
        )
        assert all_denied.status_code == 403

        all_ok = client.get(
            "/all-roles", headers={"Authorization": f"Bearer {both_token}"}
        )
        assert all_ok.status_code == 200


def test_dashboard_rotate_password_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify POST /dashboard/auth/rotate-password verifies current secret and updates hash."""
    client, _ = _build_seeded_client(monkeypatch)
    with client:
        bad_rot = client.post(
            "/dashboard/auth/rotate-password",
            json={
                "username": "rjdw",
                "current_secret": "wrong-pw",
                "new_secret": "new-pw-123",
            },
            headers={"X-Forwarded-Proto": "https"},
        )
        bad_code = bad_rot.status_code
        assert bad_code == 401

        good_rot = client.post(
            "/dashboard/auth/rotate-password",
            json={
                "username": "rjdw",
                "current_secret": "rjdw-web-secret",
                "new_secret": "new-pw-123",
            },
            headers={"X-Forwarded-Proto": "https"},
        )
        good_code = good_rot.status_code
        assert good_code == 200
        assert good_rot.json() == {"status": "rotated", "principal_id": "rjdw"}

        old_login = client.post(
            "/dashboard/auth/login",
            json={"username": "rjdw", "password": "rjdw-web-secret"},
            headers={"X-Forwarded-Proto": "https"},
        )
        old_code = old_login.status_code
        assert old_code == 401

        new_login = client.post(
            "/dashboard/auth/login",
            json={"username": "rjdw", "password": "new-pw-123"},
            headers={"X-Forwarded-Proto": "https"},
        )
        new_code = new_login.status_code
        assert new_code == 200


def test_external_identities_rejects_forged_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Negative control: forged X-Hexaqueue-User header cannot access profile endpoints."""
    client, _ = _build_seeded_client(monkeypatch)
    with client:
        forged_resp = client.get(
            "/dashboard/auth/me/external-identities",
            headers={
                "X-Forwarded-Proto": "https",
                "X-Hexaqueue-User": "rjdw",
            },
        )
        assert forged_resp.status_code == 401

        forged_start = client.post(
            "/dashboard/auth/me/github/device-start",
            headers={
                "X-Forwarded-Proto": "https",
                "X-Hexaqueue-User": "rjdw",
            },
        )
        assert forged_start.status_code == 401

        # Authenticated session can list (empty) external identities
        login = client.post(
            "/dashboard/auth/login",
            json={"username": "rjdw", "password": "rjdw-web-secret"},
            headers={"X-Forwarded-Proto": "https"},
        )
        token = login.json()["access_token"]
        authed_resp = client.get(
            "/dashboard/auth/me/external-identities",
            headers={
                "X-Forwarded-Proto": "https",
                "Authorization": f"Bearer {token}",
            },
        )
        assert authed_resp.status_code == 200
        assert authed_resp.json() == []

        # Unknown provider on generic /me/{provider}/device-start returns 404
        unknown_resp = client.post(
            "/dashboard/auth/me/gitlab/device-start",
            headers={
                "X-Forwarded-Proto": "https",
                "Authorization": f"Bearer {token}",
            },
        )
        assert unknown_resp.status_code == 404


def test_bootstrap_admin_merges_user_role(tmp_path: Path) -> None:
    """Verify existing bootstrap admin principal merges missing user role."""
    store = SqliteRbacPolicyAdapter(tmp_path / "rbac.db")
    base_mgr = DashboardAuthManager(
        jwt_secret="test-jwt-secret-key-at-least-32-bytes-long",
        rbac_store=store,
    )
    existing_hash = base_mgr.hash_secret("keep-secret")
    store.upsert_principal(
        RbacPrincipal(
            principal_id="rjdw",
            hashed_secret=existing_hash,
            roles=frozenset({"admin"}),
        )
    )
    restarted_mgr = DashboardAuthManager(
        jwt_secret="test-jwt-secret-key-at-least-32-bytes-long",
        rbac_store=store,
        admin_user="rjdw",
        admin_password_hash=base_mgr.hash_secret("ignored"),
    )
    ident = restarted_mgr.authenticate_user("rjdw", "keep-secret")
    assert ident.roles == frozenset({"admin", "user"})


def test_scoped_bot_tokens_and_audit_log_routes(tmp_path: Path) -> None:
    """Verify scoped API token lifecycle, escalation prevention, and audit log API."""
    store = SqliteRbacPolicyAdapter(tmp_path / "rbac.db")
    mgr = DashboardAuthManager(
        jwt_secret="test-jwt-secret-key-at-least-32-bytes-long",
        rbac_store=store,
        admin_user="rjdw",
        admin_password_hash=Pbkdf2PasswordHasher().hash_password("admin-pass"),
    )
    store.upsert_principal(
        RbacPrincipal(
            principal_id="alice",
            hashed_secret=mgr.hash_secret("alice-pass"),
            roles=frozenset({"user"}),
        )
    )
    app = FastAPI()
    app.state.auth_manager = mgr
    app.include_router(create_auth_router(), prefix="/dashboard")
    client = TestClient(app)

    alice_login = client.post(
        "/dashboard/auth/login",
        json={"username": "alice", "password": "alice-pass"},
        headers={"X-Forwarded-Proto": "https"},
    )
    assert alice_login.status_code == 200
    alice_data = alice_login.json()
    assert "runs.submit" in alice_data["permissions"]
    alice_headers = {
        "X-Forwarded-Proto": "https",
        "Authorization": f"Bearer {alice_data['access_token']}",
    }

    # Privilege escalation blocked: user cannot mint token with nodes.drain
    bad_tok = client.post(
        "/dashboard/auth/tokens",
        json={"name": "escalated", "permissions": ["nodes.drain"]},
        headers=alice_headers,
    )
    assert bad_tok.status_code == 403

    # Valid scoped token creation, listing, and revocation
    good_tok = client.post(
        "/dashboard/auth/tokens",
        json={
            "name": "ci-pytest",
            "permissions": ["runs.submit", "jobs.read.own"],
            "allowed_queues": ["cpu-free"],
            "max_concurrency": 4,
            "ttl_hours": 24,
        },
        headers=alice_headers,
    )
    assert good_tok.status_code == 201
    tok_json = good_tok.json()
    assert tok_json["raw_token"].startswith("hxq_")
    assert "." in tok_json["raw_token"]

    listed = client.get("/dashboard/auth/tokens", headers=alice_headers)
    assert listed.status_code == 200
    assert len(listed.json()) == 1

    # User cannot read cluster audit log; admin can
    assert client.get("/dashboard/auth/audit", headers=alice_headers).status_code == 403

    admin_login = client.post(
        "/dashboard/auth/login",
        json={"username": "rjdw", "password": "admin-pass"},
        headers={"X-Forwarded-Proto": "https"},
    )
    admin_headers = {
        "X-Forwarded-Proto": "https",
        "Authorization": f"Bearer {admin_login.json()['access_token']}",
    }
    audit_resp = client.get("/dashboard/auth/audit", headers=admin_headers)
    assert audit_resp.status_code == 200
    assert len(audit_resp.json()) >= 1

    revoked = client.delete(
        f"/dashboard/auth/tokens/{tok_json['token_id']}", headers=alice_headers
    )
    assert revoked.status_code == 200
    assert revoked.json()["revoked"] is True


def test_cli_workstation_sessions_and_jti_revocation(tmp_path: Path) -> None:
    """Verify CLI session metadata (OS, IP, user), admin-all view, and suspend/resume/revoke."""
    store = SqliteRbacPolicyAdapter(tmp_path / "rbac.db")
    mgr = DashboardAuthManager(
        jwt_secret="test-jwt-secret-key-at-least-32-bytes-long",
        rbac_store=store,
        admin_user="rjdw",
        admin_password_hash=Pbkdf2PasswordHasher().hash_password("admin-pass"),
    )
    store.upsert_principal(
        RbacPrincipal(
            principal_id="alice",
            hashed_secret=mgr.hash_secret("alice-pass"),
            roles=frozenset({"user"}),
        )
    )
    app = FastAPI()
    app.state.auth_manager = mgr
    app.include_router(create_auth_router(), prefix="/dashboard")
    client = TestClient(app)

    alice_login = client.post(
        "/dashboard/auth/login",
        json={
            "username": "alice",
            "password": "alice-pass",
            "device_label": "alice-macbook (prod)",
            "os_name": "Darwin 24.1",
        },
        headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": "100.64.0.12"},
    )
    assert alice_login.status_code == 200
    alice_jwt = alice_login.json()["access_token"]
    alice_headers = {
        "X-Forwarded-Proto": "https",
        "Authorization": f"Bearer {alice_jwt}",
    }

    admin_login = client.post(
        "/dashboard/auth/login",
        json={
            "username": "rjdw",
            "password": "admin-pass",
            "device_label": "thinkpad-x1 (default)",
            "os_name": "Linux 6.8",
        },
        headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": "100.64.0.5"},
    )
    assert admin_login.status_code == 200
    admin_headers = {
        "X-Forwarded-Proto": "https",
        "Authorization": f"Bearer {admin_login.json()['access_token']}",
    }

    # Regular user sees only their own session even with ?all=true
    alice_sessions = client.get(
        "/dashboard/auth/me/sessions?all=true", headers=alice_headers
    ).json()
    assert len(alice_sessions) == 1
    assert alice_sessions[0]["device_label"] == "alice-macbook (prod)"
    assert alice_sessions[0]["os_name"] == "Darwin 24.1"
    assert alice_sessions[0]["client_ip"] == "100.64.0.12"
    assert alice_sessions[0]["status"] == "active"
    alice_sid = alice_sessions[0]["session_id"]

    # Admin sees all users' sessions with ?all=true
    all_sessions = client.get(
        "/dashboard/auth/me/sessions?all=true", headers=admin_headers
    ).json()
    assert len(all_sessions) == 2

    # Admin suspends alice's session -> alice's JWT fails closed (401)
    assert (
        client.post(
            f"/dashboard/auth/me/sessions/{alice_sid}/suspend", headers=admin_headers
        ).json()["suspended"]
        is True
    )
    assert client.get("/dashboard/auth/me", headers=alice_headers).status_code == 401

    # Admin resumes alice's session -> alice's JWT works again (200)
    assert (
        client.post(
            f"/dashboard/auth/me/sessions/{alice_sid}/resume", headers=admin_headers
        ).json()["resumed"]
        is True
    )
    assert client.get("/dashboard/auth/me", headers=alice_headers).status_code == 200

    # Revoke the session -> subsequent JWT usage fails closed permanently (401)
    revoke_resp = client.post(
        f"/dashboard/auth/me/sessions/{alice_sid}/revoke", headers=alice_headers
    )
    assert revoke_resp.status_code == 200
    assert revoke_resp.json()["revoked"] is True
    assert client.get("/dashboard/auth/me", headers=alice_headers).status_code == 401


def test_dashboard_login_delegates_to_controller(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify /dashboard/auth/login delegates to controller /auth/login when configured."""
    from fastapi import HTTPException
    from pydantic import SecretStr

    from hexaqueue_dashboard.adapters.auth.models import LoginRequest
    from hexaqueue_dashboard.adapters.auth.router import (
        _delegate_login_to_controller,
    )

    payload = LoginRequest(
        username="frank",
        password=SecretStr("frank-pass"),
        device_label="frank-laptop",
        os_name="Linux",
    )

    from hexaqueue_client import (
        ClientConnectionError,
        ClientResponseError,
        HttpHexaqueueClient,
    )

    def _ok_login(self: object, *_a: object, **_kw: object) -> dict[str, object]:
        return {
            "user_id": "frank",
            "roles": ["user"],
            "effective_roles": ["user", "viewer"],
            "role_mask": 3,
            "permissions": [],
            "is_admin": False,
            "access_token": "delegated-jwt-token",
        }

    monkeypatch.setattr(HttpHexaqueueClient, "login", _ok_login)
    delegated = _delegate_login_to_controller("http://controller:8000", payload)
    assert delegated is not None
    assert delegated.user_id == "frank"
    assert delegated.access_token == "delegated-jwt-token"

    def _bad_login(self: object, *_a: object, **_kw: object) -> dict[str, object]:
        raise ClientResponseError(401, '{"detail": "Bad credentials"}')

    monkeypatch.setattr(HttpHexaqueueClient, "login", _bad_login)
    with pytest.raises(HTTPException) as exc_info:
        _delegate_login_to_controller("http://controller:8000", payload)
    assert exc_info.value.status_code == 401

    def _missing_login(self: object, *_a: object, **_kw: object) -> dict[str, object]:
        raise ClientResponseError(404, '{"detail": "Not found"}')

    monkeypatch.setattr(HttpHexaqueueClient, "login", _missing_login)
    assert _delegate_login_to_controller("http://controller:8000", payload) is None

    def _down_login(self: object, *_a: object, **_kw: object) -> dict[str, object]:
        raise ClientConnectionError("unreachable")

    monkeypatch.setattr(HttpHexaqueueClient, "login", _down_login)
    assert _delegate_login_to_controller("http://controller:8000", payload) is None

    def _err_login(self: object, *_a: object, **_kw: object) -> dict[str, object]:
        raise ClientResponseError(502, "bad gateway")

    monkeypatch.setattr(HttpHexaqueueClient, "login", _err_login)
    with pytest.raises(HTTPException) as exc_502:
        _delegate_login_to_controller("http://controller:8000", payload)
    assert exc_502.value.status_code == 502
