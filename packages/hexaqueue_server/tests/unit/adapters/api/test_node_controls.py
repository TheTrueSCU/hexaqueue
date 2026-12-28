"""Unit tests for operator node-intervention controls and audit logging (#234)."""

from __future__ import annotations

import asyncio

from fastapi import FastAPI
from fastapi.testclient import TestClient

from hexaqueue_core.domain.rbac import AuthzContext, Role
from hexaqueue_server.adapters.api.auth import get_authz_context
from hexaqueue_server.adapters.api.node_controls import create_node_controls_router
from hexaqueue_server.adapters.storage.audit import DatabaseBoundaryAuditLoggerAdapter


def _build_client(
    ctx: AuthzContext,
    logger: DatabaseBoundaryAuditLoggerAdapter | None = None,
) -> TestClient:
    app = FastAPI()
    if logger is not None:
        app.state.audit_logger = logger
    app.include_router(create_node_controls_router(), prefix="/v1")
    app.dependency_overrides[get_authz_context] = lambda: ctx
    return TestClient(app)


def test_node_controls_lifecycle_and_audit_trail() -> None:
    """Verify cordon, uncordon, drain, and quarantine transitions emit audit records."""
    logger = DatabaseBoundaryAuditLoggerAdapter(emit_structured_log=False)
    operator_ctx = AuthzContext(
        principal_id="u-ops",
        roles=frozenset({"operator"}),
        role_mask=int(Role.OPERATOR),
        permissions=frozenset({"nodes.read", "nodes.drain"}),
    )
    client = _build_client(operator_ctx, logger)

    res0 = client.get("/v1/nodes/n-1/control-state")
    assert res0.status_code == 200
    assert res0.json() == {
        "node_id": "n-1",
        "cordoned": False,
        "draining": False,
        "quarantined": False,
    }

    res1 = client.post("/v1/nodes/n-1/cordon")
    assert res1.status_code == 200
    assert res1.json()["cordoned"] is True
    assert res1.json()["draining"] is False

    res2 = client.post("/v1/nodes/n-1/uncordon")
    assert res2.status_code == 200
    assert res2.json()["cordoned"] is False

    res3 = client.post("/v1/nodes/n-1/drain")
    assert res3.status_code == 200
    assert res3.json()["cordoned"] is True
    assert res3.json()["draining"] is True

    res4 = client.post("/v1/nodes/n-1/quarantine")
    assert res4.status_code == 200
    assert res4.json()["quarantined"] is True

    records = asyncio.run(logger.get_recent_records(limit=20))
    actions = [r.action for r in records]
    assert actions == [
        "node_cordoned",
        "node_uncordoned",
        "node_drained",
        "node_quarantined",
    ]


def test_node_controls_forbids_non_operator() -> None:
    """Verify callers lacking nodes.drain receive 403 on intervention routes."""
    user_ctx = AuthzContext(
        principal_id="u-viewer",
        roles=frozenset({"user"}),
        permissions=frozenset({"nodes.read"}),
    )
    client = _build_client(user_ctx)
    res = client.post("/v1/nodes/n-1/cordon")
    status_code = res.status_code
    assert status_code == 403
