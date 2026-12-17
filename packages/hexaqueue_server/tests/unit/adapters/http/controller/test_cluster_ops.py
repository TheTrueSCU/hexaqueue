"""Unit tests for _HttpClusterOpsMixin on HttpSchedulerControllerAdapter."""

import httpx
import pytest

from hexaqueue_core.domain.collateral import CollateralGcSettingsStatus
from hexaqueue_core.domain.node import ComputeNodeProfile
from hexaqueue_core.domain.notification import (
    NotificationAlertCategory,
    NotificationRoutingConfig,
    UserNotificationPreferences,
)
from hexaqueue_core.domain.pool import ClusterScalingSnapshot
from hexaqueue_server.adapters.http.controller import HttpSchedulerControllerAdapter


def _build_mock_adapter() -> HttpSchedulerControllerAdapter:
    """Create HttpSchedulerControllerAdapter backed by a hermetic MockTransport."""

    def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/nodes/profiles":
            return httpx.Response(200, json={"nodes": [], "total_nodes": 0})
        if path == "/v1/nodes" and request.method == "GET":
            return httpx.Response(200, json=[])
        if path.startswith("/v1/nodes") and request.method == "POST":
            return httpx.Response(
                200, json=ComputeNodeProfile(node_id="n1").model_dump(mode="json")
            )
        if path == "/v1/nodes/pulses":
            return httpx.Response(200, json=[])
        if path in ("/v1/cluster/scaling", "/v1/cluster/scaling/reconcile"):
            return httpx.Response(
                200,
                json=ClusterScalingSnapshot(
                    accepting_jobs=True, active_workers=0
                ).model_dump(mode="json"),
            )
        if path == "/v1/dlq":
            return httpx.Response(200, json={"records": [], "total_count": 0})
        if path == "/v1/cluster/notifications":
            return httpx.Response(
                200,
                json=NotificationRoutingConfig().model_dump(mode="json"),
            )
        if path == "/v1/cluster/notifications/preferences":
            return httpx.Response(
                200,
                json=UserNotificationPreferences(user_id="alice").model_dump(
                    mode="json"
                ),
            )
        if path == "/v1/cluster/notifications/test":
            return httpx.Response(200, json={"sent": True})
        if path == "/v1/collateral/gc":
            return httpx.Response(
                200,
                json=CollateralGcSettingsStatus().model_dump(mode="json"),
            )
        if path == "/v1/cluster/infra-logs":
            return httpx.Response(
                200,
                json={"entries": [], "enabled": False},
            )
        if path == "/v1/runs/r1/rewind":
            return httpx.Response(
                200,
                json={
                    "run_id": "r1",
                    "rewound_job_ids": ["j1"],
                    "re_enqueued_job_ids": ["j1"],
                    "unaffected_job_ids": [],
                },
            )
        return httpx.Response(200, json={})

    return HttpSchedulerControllerAdapter(
        base_url="http://test:8000",
        transport=httpx.MockTransport(_handler),
    )


@pytest.mark.asyncio
async def test_http_cluster_ops_roundtrips() -> None:
    """Verify cluster, notification, GC, and infra-log HTTP client methods."""
    adapter = _build_mock_adapter()

    await adapter.register_node(ComputeNodeProfile(node_id="n1"))
    await adapter.heartbeat_node("n1")
    nodes = await adapter.list_nodes()
    assert nodes == []
    pulses = await adapter.list_node_pulses()
    assert pulses == []

    scaling = await adapter.get_cluster_scaling()
    assert scaling.accepting_jobs is True
    reconciled = await adapter.reconcile_capacity()
    assert reconciled.accepting_jobs is True

    dlq = await adapter.list_dead_letters()
    assert dlq == []

    notif = await adapter.get_notification_settings()
    assert isinstance(notif, NotificationRoutingConfig)
    updated_notif = await adapter.update_notification_settings(
        NotificationRoutingConfig()
    )
    assert isinstance(updated_notif, NotificationRoutingConfig)

    prefs = await adapter.get_user_notification_preferences()
    assert isinstance(prefs, UserNotificationPreferences)
    updated_prefs = await adapter.update_user_notification_preferences(
        UserNotificationPreferences(user_id="alice")
    )
    assert isinstance(updated_prefs, UserNotificationPreferences)

    test_res = await adapter.send_test_notification(
        NotificationAlertCategory.OPS_INFO,
        message="hi",
    )
    assert test_res == {"sent": True}

    gc_cfg = await adapter.get_collateral_gc_config()
    assert isinstance(gc_cfg, CollateralGcSettingsStatus)
    updated_gc = await adapter.update_collateral_gc_config({"enabled": True})
    assert isinstance(updated_gc, CollateralGcSettingsStatus)

    infra = await adapter.get_infra_logs(limit=10)
    assert infra.enabled is False

    rewound = await adapter.rewind_run("r1", ["j1"])
    assert rewound.run_id == "r1"
