"""Tests for create_server_api_router and create_server_app factory."""

import os
from datetime import UTC, datetime, timedelta

from fastapi import FastAPI
from fastapi.testclient import TestClient

from hexaqueue_core.adapters.queue.in_memory import InMemoryJobQueueAdapter
from hexaqueue_core.domain.config import CspProvider
from hexaqueue_core.domain.pool import InstancePoolState
from hexaqueue_server.adapters.api.app import (
    create_server_app,
)
from hexaqueue_server.adapters.cloud.oci import OciInstancePoolAdapter
from hexaqueue_server.adapters.local import LocalSchedulerControllerAdapter
from hexaqueue_server.domain.autoscaler import (
    BudgetAwareInstancePoolAutoscaler,
    BudgetStrategyMode,
    CreditPacingPolicy,
)
from hexaqueue_server.domain.config import ServerConfig, ServerRole
from hexaqueue_server.domain.lease_coordinator import SliceLeaseCoordinator
from hexaqueue_server.infra.cqrs import create_hexaqueue_execution_pipeline


def test_create_server_api_router_mounts_all_subrouters() -> None:
    """Verify router assembly mounts all core endpoint paths under /v1 and /api/v1."""
    app = create_server_app()
    paths = set(app.openapi()["paths"].keys())

    assert "/v1/runs" in paths
    assert "/v1/jobs" in paths
    assert "/v1/nodes" in paths
    assert "/v1/nodes/profiles" in paths
    assert "/v1/stats" in paths
    assert "/v1/dlq" in paths
    assert "/v1/fairshare" in paths
    assert "/v1/budget/strategy" in paths

    # Dual prefix compatibility for Hexastack adapters
    assert "/api/v1/runs" in paths
    assert "/api/v1/jobs" in paths
    assert "/api/v1/nodes" in paths
    assert "/api/v1/stats" in paths
    assert "/api/v1/budget/strategy" in paths


def test_create_server_app_default_and_custom_pipeline() -> None:
    """Verify application factory initializes with default or custom pipeline."""
    # Default construction
    app_default = create_server_app()
    assert isinstance(app_default, FastAPI)

    # Custom pipeline construction
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)
    pipeline = create_hexaqueue_execution_pipeline(controller)
    app_custom = create_server_app(pipeline=pipeline)
    assert isinstance(app_custom, FastAPI)


def test_create_server_app_role_based_filtering() -> None:
    """Verify application factory mounts only role-specified interfaces."""
    gateway_app = create_server_app(config=ServerConfig(role=ServerRole.GATEWAY))
    paths = set(gateway_app.openapi()["paths"].keys())
    assert "/v1/webhooks/github" in paths
    assert "/v1/runs" in paths
    assert "/v1/nodes" not in paths
    assert "/v1/budget/balance" not in paths

    worker_app = create_server_app(config=ServerConfig(role=ServerRole.WORKER_API))
    worker_paths = set(worker_app.openapi()["paths"].keys())
    assert "/v1/nodes" in worker_paths
    assert "/v1/jobs/{job_id}/logs" in worker_paths
    assert "/v1/webhooks/github" not in worker_paths
    assert "/v1/runs" not in worker_paths

    mcp_app = create_server_app(config=ServerConfig(role=ServerRole.MCP))
    mcp_routes = [getattr(route, "path", "") for route in mcp_app.routes]
    res_mcp_mounted = any(path.startswith("/mcp") for path in mcp_routes)
    assert res_mcp_mounted is True

    all_app = create_server_app(config=ServerConfig(role=ServerRole.ALL))
    all_routes = [getattr(route, "path", "") for route in all_app.routes]
    res_all_mcp_mounted = any(path.startswith("/mcp") for path in all_routes)
    assert res_all_mcp_mounted is True


def test_create_server_app_feature_flag_disables_mcp() -> None:
    """Verify feature flag disables MCP adapter even when role enables it."""
    os.environ["HQ_INTERFACE_MCP"] = "false"
    try:
        app = create_server_app(config=ServerConfig(role=ServerRole.ALL))
        routes = [getattr(route, "path", "") for route in app.routes]
        res_mcp_mounted = any(path.startswith("/mcp") for path in routes)
        assert res_mcp_mounted is False
    finally:
        os.environ.pop("HQ_INTERFACE_MCP", None)


def test_create_server_app_dedicated_mcp_node() -> None:
    """Verify dedicated MCP node mounts MCP SSE routes with minimal REST surface."""
    app = create_server_app(config=ServerConfig(role=ServerRole.MCP))
    routes = [getattr(route, "path", "") for route in app.routes]
    assert any(path.startswith("/mcp") for path in routes)

    openapi_paths = set(app.openapi()["paths"].keys())
    assert "/v1/runs" not in openapi_paths
    assert "/v1/nodes" not in openapi_paths
    assert "/v1/webhooks/github" not in openapi_paths


def test_health_and_health_ready_capacity_circuit_breaker() -> None:
    """Verify /health and /health/ready report capacity_state and return 503 when DEGRADED."""
    app = create_server_app()
    client = TestClient(app)

    h_resp = client.get("/health")
    h_code = h_resp.status_code
    assert h_code == 200
    h_data = h_resp.json()
    assert h_data["status"] == "ok"
    assert h_data["capacity_state"] == "READY"

    r_resp = client.get("/health/ready")
    r_code = r_resp.status_code
    assert r_code == 200
    r_data = r_resp.json()
    assert r_data["ready"] is True
    assert r_data["capacity_state"] == "READY"
    assert r_data["budget_strategy"] is None

    # Attach CreditPacingPolicy and trip circuit breaker with 0 active workers -> 503 DEGRADED
    coord = app.state.container.resolve(SliceLeaseCoordinator)
    gov = OciInstancePoolAdapter()
    gov.register_mock_pool(
        InstancePoolState(
            pool_id="pool-a1",
            provider=CspProvider.OCI,
            min_nodes=0,
            max_nodes=4,
        )
    )
    pacing = CreditPacingPolicy(
        strategy=BudgetStrategyMode.LINEAR_CREDIT_PACING,
        expiry_time=datetime.now(UTC) + timedelta(days=10),
    )
    autoscaler = BudgetAwareInstancePoolAutoscaler(
        governors={"pool-a1": gov}, credit_pacing=pacing
    )
    autoscaler.trip_circuit("pool-a1", "Out of host capacity")
    coord._autoscaler = autoscaler
    coord._pool_id = "pool-a1"

    deg_resp = client.get("/health/ready")
    deg_code = deg_resp.status_code
    assert deg_code == 503
    deg_data = deg_resp.json()
    assert deg_data["ready"] is False
    assert deg_data["capacity_state"] == "DEGRADED"
    assert deg_data["pool_circuit"]["state"] == "OPEN"
    assert deg_data["budget_strategy"] == "LINEAR_CREDIT_PACING"

    # Explicit intake pause -> /health stays 200 while /health/ready returns 503 PAUSED
    coord.set_intake_state(False, reason="Baseline-only fallback")
    paused_health = client.get("/health")
    paused_health_code = paused_health.status_code
    assert paused_health_code == 200

    paused_ready = client.get("/health/ready")
    paused_ready_code = paused_ready.status_code
    assert paused_ready_code == 503
    paused_data = paused_ready.json()
    assert paused_data["accepting_jobs"] is False
    assert paused_data["capacity_state"] == "PAUSED"
    assert paused_data["intake_pause_reason"] == "Baseline-only fallback"


def test_server_api_docs_require_auth() -> None:
    """Verify /docs, /redoc, and /openapi.json are gated behind auth on the API server."""
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)
    pipeline = create_hexaqueue_execution_pipeline(controller=controller)
    app = create_server_app(pipeline=pipeline)
    client = TestClient(app)

    for path in ("/docs", "/redoc", "/openapi.json"):
        denied = client.get(path)
        denied_code = denied.status_code
        assert denied_code in (401, 403)

        allowed = client.get(path, headers={"X-Hexaqueue-User": "alice"})
        allowed_code = allowed.status_code
        assert allowed_code == 200
