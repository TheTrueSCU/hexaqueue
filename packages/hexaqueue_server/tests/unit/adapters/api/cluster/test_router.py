"""Tests for cluster queue stats, fair-share hierarchy, DLQ, and accounting endpoints."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from hexastack_core.infra.container import create_container

from hexaqueue_core.adapters.settings import InMemoryClusterSettingsAdapter
from hexaqueue_core.domain.settings import SettingNamespace
from hexaqueue_core.ports.settings import ClusterSettingsPort
from hexaqueue_server.adapters.api.app import (
    _hydrate_budget_settings,
    create_server_app,
)
from hexaqueue_server.domain.autoscaler import (
    BudgetAwareInstancePoolAutoscaler,
    BudgetStrategyMode,
    CreditPacingPolicy,
)


def test_cluster_fairshare_stats_and_dlq(hermetic_api_client: TestClient) -> None:
    """Verify cluster fair-share tree, aggregate queue statistics, and DLQ query."""
    client = hermetic_api_client

    # 1. Fair-share hierarchy
    resp_fs = client.get("/v1/fairshare", headers={"X-Hexaqueue-User": "alice"})
    fs_code = resp_fs.status_code
    assert fs_code == 200
    assert "root" in resp_fs.json()

    # 2. Cluster stats
    resp_stats = client.get("/v1/stats", headers={"X-Hexaqueue-User": "alice"})
    stats_code = resp_stats.status_code
    assert stats_code == 200
    stats_data = resp_stats.json()
    assert "total_jobs" in stats_data
    assert "active_workers" in stats_data

    # 3. DLQ records
    resp_dlq = client.get("/v1/dlq?limit=20", headers={"X-Hexaqueue-User": "operator"})
    dlq_code = resp_dlq.status_code
    assert dlq_code == 200
    dlq_data = resp_dlq.json()
    assert "records" in dlq_data
    assert dlq_data["total_count"] == 0


def test_cluster_collateral_and_budget(hermetic_api_client: TestClient) -> None:
    """Verify collateral bundle upload staging and budget settlement endpoints."""
    client = hermetic_api_client

    # 1. Collateral upload
    col_payload = {
        "name": "model_weights.bin",
        "checksum_sha256": "a" * 64,
        "size_bytes": 1024 * 1024,
        "tier": "PERMANENT",
        "kind": "BUNDLE",
    }
    resp_col = client.post(
        "/v1/collateral/upload",
        json=col_payload,
        headers={"X-Hexaqueue-User": "alice"},
    )
    col_code = resp_col.status_code
    assert col_code == 200
    col_data = resp_col.json()
    assert col_data["filename"] == "model_weights.bin"
    assert col_data["tier"] == "PERMANENT"

    # 2. Budget settlement
    budget_payload = {
        "project_id": "proj-analytics",
        "amount_cents": 2500,
    }
    resp_budget = client.post(
        "/v1/budget/settle",
        json=budget_payload,
        headers={"X-Hexaqueue-User": "alice"},
    )
    budget_code = resp_budget.status_code
    assert budget_code == 200
    budget_data = resp_budget.json()
    assert budget_data["status"] == "SETTLED"
    assert budget_data["settled_amount_cents"] == 2500

    # 3. Reservation settlement with tenant ownership verification
    resp_res = client.post(
        "/v1/budget/reserve",
        json={
            "tenant_id": "tenant-cluster-api",
            "job_id": "job-api-res-1",
            "estimated_credits": 100.0,
        },
        headers={"X-Hexaqueue-User": "alice"},
    )
    res_code = resp_res.status_code
    assert res_code == 200
    res_id = resp_res.json()["reservation_id"]

    # Unauthorized settlement by mismatched tenant fails
    resp_unauth = client.post(
        "/v1/budget/settle",
        json={
            "project_id": "tenant-intruder",
            "reservation_id": res_id,
            "actual_credits": 40.0,
        },
        headers={"X-Hexaqueue-User": "bob"},
    )
    unauth_code = resp_unauth.status_code
    assert unauth_code == 400

    # Authorized settlement succeeds
    resp_auth = client.post(
        "/v1/budget/settle",
        json={
            "project_id": "tenant-cluster-api",
            "reservation_id": res_id,
            "actual_credits": 40.0,
        },
        headers={"X-Hexaqueue-User": "alice"},
    )
    auth_code = resp_auth.status_code
    assert auth_code == 200
    auth_status = resp_auth.json()["status"]
    assert auth_status == "SETTLED"


def test_cluster_collateral_endpoints(hermetic_api_client: TestClient) -> None:
    """Verify collateral metadata inspection, pin, unpin, checksum lookup, and evict endpoints."""
    client = hermetic_api_client

    sha256 = "c" * 64
    reg_resp = client.post(
        "/v1/collateral/upload",
        json={
            "name": "data.tar",
            "checksum_sha256": sha256,
            "size_bytes": 2048,
            "tier": "TEMPORARY",
            "ttl_seconds": 60,
        },
        headers={"X-Hexaqueue-User": "bob"},
    )
    reg_code = reg_resp.status_code
    assert reg_code == 200
    col_id = reg_resp.json()["id"]

    # 1. Get by ID
    get_resp = client.get(
        f"/v1/collateral/{col_id}",
        headers={"X-Hexaqueue-User": "bob"},
    )
    assert get_resp.status_code == 200
    assert get_resp.json()["filename"] == "data.tar"
    assert get_resp.json()["ttl_seconds"] == 60

    # 2. Checksum lookup (in-flight REGISTERED bundle is returned for dedup)
    chk_resp = client.get(
        f"/v1/collateral/checksum/{sha256}",
        headers={"X-Hexaqueue-User": "bob"},
    )
    assert chk_resp.status_code == 200
    assert chk_resp.json()["id"] == col_id
    assert chk_resp.json()["state"] == "REGISTERED"

    # 3. Pin collateral
    pin_resp = client.post(
        f"/v1/collateral/{col_id}/pin",
        headers={"X-Hexaqueue-User": "bob"},
    )
    assert pin_resp.status_code == 200
    assert pin_resp.json()["active_pin_count"] == 1

    # 4. Unpin collateral
    unpin_resp = client.post(
        f"/v1/collateral/{col_id}/unpin",
        headers={"X-Hexaqueue-User": "bob"},
    )
    assert unpin_resp.status_code == 200
    assert unpin_resp.json()["active_pin_count"] == 0

    # 5. Evict collateral
    evict_resp = client.post(
        "/v1/collateral/evict",
        json={"max_age_seconds": 3600},
        headers={"X-Hexaqueue-User": "operator", "X-Hexaqueue-Role": "admin"},
    )
    assert evict_resp.status_code == 200
    assert isinstance(evict_resp.json(), list)


def test_cluster_metrics_columnar_api(
    hermetic_api_client: TestClient,
) -> None:
    """Verify GET /v1/cluster/metrics returns zero-copy columnar summaries."""
    client = hermetic_api_client

    # 1. JSON report
    resp_json = client.get(
        "/v1/cluster/metrics?window_hours=48&format=json",
        headers={"X-Hexaqueue-User": "operator"},
    )
    res_code = resp_json.status_code
    assert res_code == 200
    metrics_data = resp_json.json()
    assert "node_utilization_p50" in metrics_data
    assert "gpu_idle_pct" in metrics_data
    assert "error_rate_by_classification" in metrics_data
    assert metrics_data["window_hours"] == 48

    # 2. Parquet binary export
    resp_parquet = client.get(
        "/v1/cluster/metrics?format=parquet",
        headers={"X-Hexaqueue-User": "operator"},
    )
    p_code = resp_parquet.status_code
    assert p_code == 200
    p_ct = resp_parquet.headers.get("content-type")
    assert "parquet" in (p_ct or "")


def test_cluster_scaling_endpoints(
    hermetic_api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify GET /v1/cluster/scaling and role-gated POST /v1/cluster/scaling/reconcile."""
    client = hermetic_api_client

    resp = client.get(
        "/v1/cluster/scaling",
        headers={"X-Hexaqueue-User": "viewer"},
    )
    res_code = resp.status_code
    assert res_code == 200
    payload = resp.json()
    assert payload["scaling_status"] == "IDLE"

    # Unprivileged caller cannot trigger manual reconciliation
    resp_denied = client.post(
        "/v1/cluster/scaling/reconcile",
        headers={"X-Hexaqueue-User": "viewer"},
    )
    denied_code = resp_denied.status_code
    assert denied_code == 403

    # Elevated operator can trigger reconciliation
    monkeypatch.setenv("HEXAQUEUE_ALLOW_ANONYMOUS_ADMIN", "1")
    resp_ok = client.post(
        "/v1/cluster/scaling/reconcile",
        headers={"X-Hexaqueue-User": "operator", "X-Hexaqueue-Elevate": "true"},
    )
    ok_code = resp_ok.status_code
    assert ok_code == 200
    ok_payload = resp_ok.json()
    assert "scaling_status" in ok_payload


def test_cluster_settings_crud_and_secret_masking(
    hermetic_api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify GET/PUT/DELETE /v1/cluster/settings with elevation and secret masking."""
    monkeypatch.setenv("HEXAQUEUE_SETTINGS_ENCRYPTION_KEY", "api-test-key")
    monkeypatch.setenv("HEXAQUEUE_ALLOW_ANONYMOUS_ADMIN", "1")
    client = hermetic_api_client

    # List namespaces
    list_resp = client.get(
        "/v1/cluster/settings",
        headers={"X-Hexaqueue-User": "auditor", "X-Hexaqueue-Roles": "auditor"},
    )
    list_code = list_resp.status_code
    assert list_code == 200
    namespaces = [item["namespace"] for item in list_resp.json()]
    assert "budget" in namespaces
    assert "intake" in namespaces
    assert "notifications" in namespaces

    # Non-elevated PUT is rejected
    denied_resp = client.put(
        "/v1/cluster/settings/notifications",
        json={"ntfy_url": "https://ntfy.sh/secret"},
        headers={"X-Hexaqueue-User": "viewer"},
    )
    denied_code = denied_resp.status_code
    assert denied_code == 403

    # Elevated PUT persists and masks literal secret in response
    put_resp = client.put(
        "/v1/cluster/settings/notifications",
        json={"ntfy_url": "https://ntfy.sh/secret", "enabled": True},
        headers={"X-Hexaqueue-User": "operator", "X-Hexaqueue-Elevate": "true"},
    )
    put_code = put_resp.status_code
    assert put_code == 200
    put_body = put_resp.json()
    assert put_body["source"] == "persisted"
    assert put_body["has_persisted_override"] is True
    assert put_body["values"]["ntfy_url"] == "********"
    assert put_body["values"]["enabled"] is True

    # GET single namespace reflects persisted override and masked secret
    get_resp = client.get(
        "/v1/cluster/settings/notifications",
        headers={"X-Hexaqueue-User": "auditor", "X-Hexaqueue-Roles": "auditor"},
    )
    get_code = get_resp.status_code
    assert get_code == 200
    get_body = get_resp.json()
    assert get_body["values"]["ntfy_url"] == "********"

    # Non-elevated DELETE is rejected
    del_denied = client.delete(
        "/v1/cluster/settings/notifications",
        headers={"X-Hexaqueue-User": "viewer"},
    )
    del_denied_code = del_denied.status_code
    assert del_denied_code == 403

    # Elevated DELETE resets back to env defaults
    del_ok = client.delete(
        "/v1/cluster/settings/notifications",
        headers={"X-Hexaqueue-User": "operator", "X-Hexaqueue-Elevate": "true"},
    )
    del_ok_code = del_ok.status_code
    assert del_ok_code == 200
    assert del_ok.json()["reset"] is True
    assert del_ok.json()["status"] == "reset_to_env_defaults"


@pytest.mark.asyncio
async def test_hydrate_budget_settings_restores_persisted_policy() -> None:
    """Verify _hydrate_budget_settings restores persisted budget strategy onto autoscaler."""
    di = create_container()
    settings_port = InMemoryClusterSettingsAdapter()
    autoscaler = BudgetAwareInstancePoolAutoscaler(
        credit_pacing=CreditPacingPolicy(
            strategy=BudgetStrategyMode.FIXED_DAILY_CAP, daily_cap_usd=1.0
        )
    )
    di.add_instance(settings_port, declared_class=ClusterSettingsPort)
    di.add_instance(autoscaler, declared_class=BudgetAwareInstancePoolAutoscaler)

    persisted_policy = CreditPacingPolicy(
        strategy=BudgetStrategyMode.LINEAR_CREDIT_PACING,
        total_credits_usd=250.0,
        daily_cap_usd=15.0,
    )
    await settings_port.save_namespace(
        SettingNamespace.BUDGET,
        persisted_policy.model_dump(mode="json"),
        updated_by="operator",
    )

    await _hydrate_budget_settings(di)
    assert autoscaler.credit_pacing is not None
    assert autoscaler.credit_pacing.strategy == BudgetStrategyMode.LINEAR_CREDIT_PACING
    assert autoscaler.credit_pacing.daily_cap_usd == 15.0


def test_cluster_intake_endpoint_role_gated_and_persists_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify POST /v1/cluster/intake requires elevation, updates /health/ready, and persists."""
    monkeypatch.setenv("HEXAQUEUE_ALLOW_ANONYMOUS_ADMIN", "1")
    with TestClient(create_server_app()) as client:
        unauth = client.post(
            "/v1/cluster/intake",
            json={"accepting_jobs": False, "reason": "Maintenance"},
            headers={"X-Hexaqueue-User": "viewer", "X-Hexaqueue-Elevate": "false"},
        )
        unauth_code = unauth.status_code
        assert unauth_code == 403

        paused = client.post(
            "/v1/cluster/intake",
            json={"accepting_jobs": False, "reason": "Maintenance"},
            headers={"X-Hexaqueue-User": "operator", "X-Hexaqueue-Elevate": "true"},
        )
        paused_code = paused.status_code
        assert paused_code == 200
        assert paused.json()["accepting_jobs"] is False
        assert paused.json()["intake_pause_reason"] == "Maintenance"

        ready_paused = client.get("/health/ready")
        ready_paused_code = ready_paused.status_code
        assert ready_paused_code == 503
        assert ready_paused.json()["accepting_jobs"] is False
        assert ready_paused.json()["capacity_state"] == "PAUSED"
        assert ready_paused.json()["intake_pause_reason"] == "Maintenance"

        health_ok = client.get("/health")
        health_code = health_ok.status_code
        assert health_code == 200

        resumed = client.post(
            "/v1/cluster/intake",
            json={"accepting_jobs": True},
            headers={"X-Hexaqueue-User": "operator", "X-Hexaqueue-Elevate": "true"},
        )
        resumed_code = resumed.status_code
        assert resumed_code == 200
        assert resumed.json()["accepting_jobs"] is True
        assert resumed.json()["intake_pause_reason"] is None

        ready_ok = client.get("/health/ready")
        ready_ok_code = ready_ok.status_code
        assert ready_ok_code == 200
        assert ready_ok.json()["accepting_jobs"] is True


def test_cluster_notification_settings_endpoints_and_test_ping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify GET/PUT /v1/cluster/notifications/settings and POST /test with masking."""
    from hexastack_core.adapters.notification import InMemoryNotificationAdapter
    from hexastack_core.ports.notification import NotificationPort

    monkeypatch.setenv("HEXAQUEUE_ALLOW_ANONYMOUS_ADMIN", "1")
    app = create_server_app()
    fake_port = InMemoryNotificationAdapter()
    if NotificationPort not in app.state.container:
        app.state.container.add_instance(fake_port, declared_class=NotificationPort)
    from hexaqueue_core.infra.notification import NotificationDispatcher

    dispatcher = app.state.container.resolve(NotificationDispatcher)
    dispatcher._port = fake_port

    with TestClient(app) as client:
        unauth = client.put(
            "/v1/cluster/notifications/settings",
            json={"ops_critical": ["ntfy://tok@ntfy.sh/ops"]},
            headers={"X-Hexaqueue-User": "viewer", "X-Hexaqueue-Elevate": "false"},
        )
        unauth_code = unauth.status_code
        assert unauth_code == 403

        unauth_get = client.get(
            "/v1/cluster/notifications/settings",
            headers={"X-Hexaqueue-User": "viewer", "X-Hexaqueue-Elevate": "false"},
        )
        unauth_get_code = unauth_get.status_code
        assert unauth_get_code == 403

        updated = client.put(
            "/v1/cluster/notifications/settings",
            json={
                "ops_critical": ["ntfy://secret_tok@ntfy.sh/ops"],
                "ops_info": ["ntfy://ntfy.sh/info"],
                "budget": ["slack://T00/B00/SECRET"],
                "runs_default": [],
                "cooldown_seconds": 60.0,
            },
            headers={"X-Hexaqueue-User": "operator", "X-Hexaqueue-Elevate": "true"},
        )
        updated_code = updated.status_code
        assert updated_code == 200
        assert "secret_tok" not in updated.json()["ops_critical"][0]
        assert "SECRET" not in updated.json()["budget"][0]

        fetched = client.get(
            "/v1/cluster/notifications/settings",
            headers={"X-Hexaqueue-User": "operator", "X-Hexaqueue-Elevate": "true"},
        )
        fetched_code = fetched.status_code
        assert fetched_code == 200
        assert fetched.json()["cooldown_seconds"] == 60.0

        ping = client.post(
            "/v1/cluster/notifications/test",
            json={"category": "ops_critical", "message": "Hello Apprise"},
            headers={"X-Hexaqueue-User": "operator", "X-Hexaqueue-Elevate": "true"},
        )
        ping_code = ping.status_code
        assert ping_code == 200
        assert ping.json()["delivered"] is True
        assert len(fake_port.notifications) == 1
        assert fake_port.notifications[0].targets == ["ntfy://secret_tok@ntfy.sh/ops"]

        # Per-user preferences API (non-elevated user allowed for mine/project, denied for all)
        denied_all = client.put(
            "/v1/cluster/notifications/preferences",
            json={
                "enabled": True,
                "targets": ["ntfy://tok@ntfy.sh/alice"],
                "ownership_scope": "all",
            },
            headers={"X-Hexaqueue-User": "alice", "X-Hexaqueue-Elevate": "false"},
        )
        denied_code = denied_all.status_code
        assert denied_code == 403

        saved_prefs = client.put(
            "/v1/cluster/notifications/preferences",
            json={
                "enabled": True,
                "targets": ["ntfy://alice_tok@ntfy.sh/alice"],
                "run_triggers": "TERMINAL",
                "job_triggers": "FAILED,PREEMPTED",
                "ownership_scope": "mine",
                "owner_ids": ["github-actions"],
            },
            headers={"X-Hexaqueue-User": "alice", "X-Hexaqueue-Elevate": "false"},
        )
        saved_code = saved_prefs.status_code
        assert saved_code == 200
        assert "alice_tok" not in saved_prefs.json()["targets"][0]

        got_prefs = client.get(
            "/v1/cluster/notifications/preferences",
            headers={"X-Hexaqueue-User": "alice", "X-Hexaqueue-Elevate": "false"},
        )
        got_code = got_prefs.status_code
        assert got_code == 200
        assert got_prefs.json()["owner_ids"] == ["github-actions"]


@pytest.mark.asyncio
async def test_stage_collateral_concurrent_same_sha_deduplicates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify concurrent POST /v1/collateral/stage uploads with the same SHA share one bundle."""
    import asyncio
    import hashlib

    import httpx

    from hexaqueue_collateral.adapters.local import LocalCollateralServiceAdapter
    from hexaqueue_core.domain.collateral import CollateralBundle, CollateralState
    from hexaqueue_core.ports.security import SecurityQuarantinePort
    from hexaqueue_server.adapters.api.app import create_server_app
    from hexaqueue_server.domain.lease_coordinator import SliceLeaseCoordinator

    class SlowApprovingScanner(SecurityQuarantinePort):
        def __init__(self) -> None:
            self.calls = 0

        async def scan_collateral(
            self, bundle: CollateralBundle
        ) -> tuple[CollateralState, str | None]:
            self.calls += 1
            await asyncio.sleep(0.05)
            return CollateralState.APPROVED, None

    monkeypatch.setenv("HEXAQUEUE_ALLOW_ANONYMOUS_ADMIN", "1")
    app = create_server_app()
    scanner = SlowApprovingScanner()
    collateral_svc = LocalCollateralServiceAdapter(
        base_dir=tmp_path / "cas",
        security_port=scanner,
    )
    app.state.pipeline.service.collateral_service = collateral_svc

    notify_calls = 0
    coordinator = app.state.container.resolve(SliceLeaseCoordinator)
    orig_notify = coordinator.notify_collateral_ready

    async def _tracked_notify() -> None:
        nonlocal notify_calls
        notify_calls += 1
        await orig_notify()

    monkeypatch.setattr(coordinator, "notify_collateral_ready", _tracked_notify)

    payload = b"concurrent mutation workspace archive"
    sha = hashlib.sha256(payload).hexdigest()
    headers = {
        "Content-Type": "application/octet-stream",
        "X-Collateral-Name": "workspace.tar.gz",
        "X-Collateral-Sha256": sha,
        "X-Hexaqueue-User": "operator",
        "X-Hexaqueue-Elevate": "true",
    }

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp1, resp2 = await asyncio.gather(
            client.post("/v1/collateral/stage", content=payload, headers=headers),
            client.post("/v1/collateral/stage", content=payload, headers=headers),
        )

    assert resp1.status_code == 200
    assert resp2.status_code == 200
    b1 = resp1.json()
    b2 = resp2.json()
    assert b1["id"] == b2["id"]
    assert b1["owner"] == "operator"
    assert b1["state"] == "APPROVED"
    assert scanner.calls == 1
    assert notify_calls == 1


def test_collateral_gc_endpoints_persist_and_hot_reconfigure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Verify GET/PUT /v1/collateral/gc read, admin write, persistence, and restart hydration."""
    from hexastack_core.infra.container import create_container

    from hexaqueue_core.adapters.settings.json_file import (
        JsonFileClusterSettingsAdapter,
    )

    monkeypatch.setenv("HEXAQUEUE_ALLOW_ANONYMOUS_ADMIN", "1")
    settings_file = tmp_path / "cluster_settings.json"
    di1 = create_container()
    di1.add_instance(
        JsonFileClusterSettingsAdapter(settings_file),
        declared_class=ClusterSettingsPort,
    )
    app1 = create_server_app(container=di1)

    with TestClient(app1) as client1:
        # Non-admin user can read active GC config
        read_res = client1.get(
            "/v1/collateral/gc",
            headers={"X-Hexaqueue-User": "viewer", "X-Hexaqueue-Elevate": "false"},
        )
        assert read_res.status_code == 200
        assert read_res.json()["source"] == "env"
        assert read_res.json()["runner_active"] is True

        # Non-admin write is denied (403)
        denied = client1.put(
            "/v1/collateral/gc",
            json={"interval_seconds": 45.0},
            headers={"X-Hexaqueue-User": "viewer", "X-Hexaqueue-Elevate": "false"},
        )
        assert denied.status_code == 403

        # Admin write persists via ClusterSettingsPort and hot-reconfigures live runner
        updated = client1.put(
            "/v1/collateral/gc",
            json={
                "enabled": False,
                "interval_seconds": 45.0,
                "max_age_seconds": 3600,
                "high_watermark_bytes": 1048576,
            },
            headers={"X-Hexaqueue-User": "admin", "X-Hexaqueue-Elevate": "true"},
        )
        assert updated.status_code == 200
        body = updated.json()
        assert body["enabled"] is False
        assert body["runner_active"] is False
        assert body["interval_seconds"] == 45.0
        assert body["max_age_seconds"] == 3600
        assert body["high_watermark_bytes"] == 1048576
        assert body["source"] == "persisted"
        assert body["has_persisted_override"] is True
        assert body["updated_by"] == "admin"

        # Clear optional thresholds + re-enable live
        cleared = client1.put(
            "/v1/collateral/gc",
            json={
                "enabled": True,
                "clear_max_age": True,
                "clear_high_watermark": True,
            },
            headers={"X-Hexaqueue-User": "admin", "X-Hexaqueue-Elevate": "true"},
        )
        assert cleared.status_code == 200
        assert cleared.json()["enabled"] is True
        assert cleared.json()["runner_active"] is True
        assert cleared.json()["max_age_seconds"] is None
        assert cleared.json()["high_watermark_bytes"] is None
        assert cleared.json()["interval_seconds"] == 45.0

    # Restart simulation: new server app hydrates persisted COLLATERAL_GC settings
    di2 = create_container()
    di2.add_instance(
        JsonFileClusterSettingsAdapter(settings_file),
        declared_class=ClusterSettingsPort,
    )
    app2 = create_server_app(container=di2)
    with TestClient(app2) as client2:
        hydrated = client2.get(
            "/v1/collateral/gc",
            headers={"X-Hexaqueue-User": "viewer", "X-Hexaqueue-Elevate": "false"},
        )
        assert hydrated.status_code == 200
        h_body = hydrated.json()
        assert h_body["source"] == "persisted"
        assert h_body["interval_seconds"] == 45.0
        assert h_body["max_age_seconds"] is None
        assert h_body["runner_active"] is True


@pytest.mark.parametrize(
    ("role", "expected_status"),
    [
        ("guest", 403),
        ("viewer", 403),
        ("user", 403),
        ("team_lead", 403),
        ("finops", 403),
        ("auditor", 403),
        ("operator", 200),
        ("admin", 200),
    ],
)
def test_cluster_intake_rbac_roles(
    hermetic_api_client_module: TestClient, role: str, expected_status: int
) -> None:
    """Verify POST /v1/cluster/intake enforces CLUSTER_INTAKE_WRITE across all 8 RBAC roles."""
    resp = hermetic_api_client_module.post(
        "/v1/cluster/intake",
        json={"accepting_jobs": False, "reason": "rbac-test"},
        headers={"X-Hexaqueue-User": "alice", "X-Hexaqueue-Roles": role},
    )
    status_code = resp.status_code
    assert status_code == expected_status


@pytest.mark.parametrize(
    ("role", "expected_status"),
    [
        ("guest", 403),
        ("viewer", 403),
        ("user", 403),
        ("team_lead", 403),
        ("finops", 403),
        ("auditor", 200),
        ("operator", 200),
        ("admin", 200),
    ],
)
def test_cluster_settings_read_rbac_roles(
    hermetic_api_client_module: TestClient, role: str, expected_status: int
) -> None:
    """Verify GET /v1/cluster/settings enforces CLUSTER_SETTINGS_READ across all 8 RBAC roles."""
    resp = hermetic_api_client_module.get(
        "/v1/cluster/settings",
        headers={"X-Hexaqueue-User": "alice", "X-Hexaqueue-Roles": role},
    )
    status_code = resp.status_code
    assert status_code == expected_status


@pytest.mark.parametrize(
    ("role", "expected_status"),
    [
        ("guest", 403),
        ("viewer", 403),
        ("user", 403),
        ("team_lead", 403),
        ("finops", 403),
        ("auditor", 403),
        ("operator", 403),
        ("admin", 200),
    ],
)
def test_cluster_settings_write_rbac_roles(
    hermetic_api_client_module: TestClient, role: str, expected_status: int
) -> None:
    """Verify PUT /v1/cluster/settings/{ns} enforces CLUSTER_SETTINGS_WRITE (admin only)."""
    resp = hermetic_api_client_module.put(
        "/v1/cluster/settings/rbac-test",
        json={"values": {"key": "value"}},
        headers={"X-Hexaqueue-User": "alice", "X-Hexaqueue-Roles": role},
    )
    status_code = resp.status_code
    assert status_code == expected_status


@pytest.mark.parametrize(
    ("role", "expected_status"),
    [
        ("bot", 403),
        ("viewer", 403),
        ("user", 403),
        ("team_lead", 403),
        ("finops", 403),
        ("auditor", 200),
        ("operator", 200),
        ("admin", 200),
    ],
)
def test_cluster_infra_logs_rbac_roles(
    hermetic_api_client_module: TestClient, role: str, expected_status: int
) -> None:
    """Verify GET /v1/cluster/infra-logs enforces LOGS_READ_ANY."""
    resp = hermetic_api_client_module.get(
        "/v1/cluster/infra-logs?source=worker_journal&limit=10",
        headers={"X-Hexaqueue-User": "alice", "X-Hexaqueue-Roles": role},
    )
    status_code = resp.status_code
    assert status_code == expected_status
    if expected_status == 200:
        body = resp.json()
        assert "enabled" in body
        assert "entries" in body
