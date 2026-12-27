"""Unit tests for server MFA step-up guard and trusted-device endpoints (#353)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient

from hexaqueue_server.adapters.api.mfa_routes import (
    InMemoryTrustedDeviceStore,
    create_server_mfa_router,
    issue_trusted_device,
    require_recent_mfa,
)
from hexaqueue_server.domain.mfa_policy import MfaPolicyConfig


def _build_app() -> tuple[TestClient, InMemoryTrustedDeviceStore, MfaPolicyConfig]:
    store = InMemoryTrustedDeviceStore()
    cfg = MfaPolicyConfig()
    app = FastAPI()
    app.include_router(create_server_mfa_router(policy=cfg, trusted_device_store=store))

    @app.post("/admin/sensitive", dependencies=[Depends(require_recent_mfa(900))])
    def sensitive_action() -> dict[str, bool]:
        return {"ok": True}

    @app.middleware("http")
    async def inject_claims(request: Request, call_next):  # type: ignore[no-untyped-def]
        mode = request.headers.get("x-test-amr")
        if mode == "mfa":
            request.state.auth_claims = {
                "amr": ["pwd", "otp"],
                "mfa_verified_at": datetime.now(UTC).isoformat(),
            }
        elif mode == "stale":
            request.state.auth_claims = {
                "amr": ["pwd", "otp"],
                "mfa_verified_at": (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
            }
        elif mode == "pwd":
            request.state.auth_claims = {"amr": ["pwd"]}
        return await call_next(request)

    return TestClient(app), store, cfg


def test_step_up_guard_enforces_fresh_mfa() -> None:
    client, _, _ = _build_app()
    missing_res = client.post("/admin/sensitive")
    assert missing_res.status_code == 403
    pwd_res = client.post("/admin/sensitive", headers={"x-test-amr": "pwd"})
    assert pwd_res.status_code == 403
    assert pwd_res.json()["detail"]["code"] == "mfa_step_up_required"

    stale_res = client.post("/admin/sensitive", headers={"x-test-amr": "stale"})
    assert stale_res.status_code == 403

    ok_res = client.post("/admin/sensitive", headers={"x-test-amr": "mfa"})
    assert ok_res.status_code == 200
    assert ok_res.json() == {"ok": True}


def test_trusted_devices_lifecycle_and_admin_disabled_by_default() -> None:
    client, store, cfg = _build_app()

    # Policy endpoint reflects opt-in nudge default
    policy_res = client.get("/auth/mfa/policy")
    assert policy_res.status_code == 200
    assert policy_res.json()["mode"] == "nudge"

    # Admin trusted devices disabled by default
    admin_dev = issue_trusted_device(store, cfg, principal_id="admin", is_admin=True)
    assert admin_dev is None

    issued = issue_trusted_device(
        store, cfg, principal_id="alice", label="MacBook Chrome"
    )
    assert issued is not None
    raw_token, rec = issued
    assert rec.token_hash != raw_token

    listed = client.get("/auth/trusted-devices/alice")
    assert listed.status_code == 200
    devices = listed.json()["devices"]
    assert len(devices) == 1
    assert "token_hash" not in devices[0]

    # Cross-user revoke fails with 404
    wrong_rev = client.delete(f"/auth/trusted-devices/bob/{rec.device_id}")
    assert wrong_rev.status_code == 404

    rev = client.delete(f"/auth/trusted-devices/alice/{rec.device_id}")
    assert rev.status_code == 200
    assert rev.json()["revoked"] is True

    # Already revoked returns 404
    again = client.delete(f"/auth/trusted-devices/alice/{rec.device_id}")
    assert again.status_code == 404

    issue_trusted_device(store, cfg, principal_id="alice", label="Laptop 2")
    rev_all = client.delete("/auth/trusted-devices/alice")
    assert rev_all.status_code == 200
    assert rev_all.json()["revoked_count"] == 1


def test_update_mfa_policy_requires_step_up_and_enforces_floor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, _ = _build_app()

    # Without fresh MFA, updating policy fails with 403 step-up required
    denied = client.put("/auth/mfa/policy", json={"mode": "required_for_admin"})
    assert denied.status_code == 403
    assert denied.json()["detail"]["code"] == "mfa_step_up_required"

    # Tightening without explicit grace_until defaults to +14 days
    tightened = client.put(
        "/auth/mfa/policy",
        json={"mode": "required_for_admin"},
        headers={"x-test-amr": "mfa"},
    )
    assert tightened.status_code == 200
    body = tightened.json()
    assert body["previous"]["mode"] == "nudge"
    assert body["current"]["mode"] == "required_for_admin"
    assert body["current"]["grace_until"] is not None

    # Deployment floor blocks downgrading below HEXAQUEUE_MFA_MIN_MODE
    monkeypatch.setenv("HEXAQUEUE_MFA_MIN_MODE", "required_for_admin")
    blocked = client.put(
        "/auth/mfa/policy",
        json={"mode": "optional"},
        headers={"x-test-amr": "mfa"},
    )
    assert blocked.status_code == 400
    assert "HEXAQUEUE_MFA_MIN_MODE" in blocked.json()["detail"]

    # Policy remains at required_for_admin
    current = client.get("/auth/mfa/policy")
    assert current.status_code == 200
    assert current.json()["mode"] == "required_for_admin"
