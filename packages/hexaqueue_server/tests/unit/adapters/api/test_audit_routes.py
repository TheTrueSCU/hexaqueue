"""Unit tests for GET /v1/audit router (#234)."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import FastAPI
from fastapi.testclient import TestClient

from hexaqueue_core.domain.rbac import AuthzContext, Role
from hexaqueue_core.domain.security import BoundaryAuditRecord
from hexaqueue_server.adapters.api.audit_routes import create_server_audit_router
from hexaqueue_server.adapters.api.auth import get_authz_context
from hexaqueue_server.adapters.storage.audit import DatabaseBoundaryAuditLoggerAdapter


def _build_app(
    ctx: AuthzContext, logger: DatabaseBoundaryAuditLoggerAdapter
) -> FastAPI:
    app = FastAPI()
    app.state.audit_logger = logger
    app.include_router(create_server_audit_router())
    app.dependency_overrides[get_authz_context] = lambda: ctx
    return app


def test_list_audit_records_requires_admin_or_auditor() -> None:
    """Verify regular users receive 403 when querying GET /v1/audit."""
    logger = DatabaseBoundaryAuditLoggerAdapter(emit_structured_log=False)
    user_ctx = AuthzContext(principal_id="u-regular", roles=frozenset({"user"}))
    client = TestClient(_build_app(user_ctx, logger))

    resp = client.get("/v1/audit")
    status_code = resp.status_code
    assert status_code == 403


def test_list_audit_records_allows_auditor_and_filters() -> None:
    """Verify read-only auditor role can list and filter persisted audit records."""
    import asyncio

    logger = DatabaseBoundaryAuditLoggerAdapter(emit_structured_log=False)
    asyncio.run(
        logger.log_access(
            BoundaryAuditRecord(
                audit_id="aud-10",
                timestamp_utc=datetime(2026, 12, 28, 12, 0, tzinfo=UTC),
                action="job_cancelled",
                authorization_verdict="ALLOWED",
                caller_spiffe_id="spiffe://hexaqueue.local/user/alice",
                target_boundary="/v1/jobs/j-9/cancel",
                target_resource_id="j-9",
            )
        )
    )
    asyncio.run(
        logger.log_access(
            BoundaryAuditRecord(
                audit_id="aud-11",
                timestamp_utc=datetime(2026, 12, 28, 12, 1, tzinfo=UTC),
                action="node_drained",
                authorization_verdict="ALLOWED",
                caller_spiffe_id="spiffe://hexaqueue.local/user/ops",
                target_boundary="/v1/nodes/n-2/drain",
                target_resource_id="n-2",
            )
        )
    )
    auditor_ctx = AuthzContext(principal_id="u-auditor", roles=frozenset({"auditor"}))
    client = TestClient(_build_app(auditor_ctx, logger))

    resp = client.get("/v1/audit", params={"action": "node_drained"})
    status_code = resp.status_code
    assert status_code == 200
    items = resp.json()
    assert len(items) == 1
    assert items[0]["audit_id"] == "aud-11"


def test_list_audit_records_in_memory_fallback_filters() -> None:
    """Verify GET /v1/audit filters work against non-database audit logger adapters."""
    import asyncio

    from hexaqueue_core.adapters.security.audit import (
        InMemoryBoundaryAuditLoggerAdapter,
    )

    logger = InMemoryBoundaryAuditLoggerAdapter(emit_structured_log=False)
    asyncio.run(
        logger.log_access(
            BoundaryAuditRecord(
                audit_id="mem-1",
                timestamp_utc=datetime(2026, 12, 28, 12, 0, tzinfo=UTC),
                action="node_cordoned",
                authorization_verdict="ALLOWED",
                caller_spiffe_id="spiffe://hexaqueue.local/user/ops",
                target_boundary="/v1/nodes/n-1/cordon",
                target_resource_id="n-1",
            )
        )
    )
    admin_ctx = AuthzContext(
        principal_id="u-admin", roles=frozenset({"admin"}), role_mask=int(Role.ADMIN)
    )
    app = FastAPI()
    app.state.audit_logger = logger
    app.include_router(create_server_audit_router())
    app.dependency_overrides[get_authz_context] = lambda: admin_ctx
    client = TestClient(app)

    resp = client.get(
        "/v1/audit",
        params={
            "action": "node_cordoned",
            "verdict": "ALLOWED",
            "target_boundary": "/v1/nodes",
            "actor": "ops",
        },
    )
    assert resp.status_code == 200
    items = resp.json()
    assert len(items) == 1
    assert items[0]["audit_id"] == "mem-1"


def test_list_audit_records_missing_logger_returns_empty() -> None:
    """Verify GET /v1/audit returns an empty list when no logger is attached."""
    admin_ctx = AuthzContext(
        principal_id="u-admin", roles=frozenset({"admin"}), role_mask=int(Role.ADMIN)
    )
    app = FastAPI()
    app.include_router(create_server_audit_router())
    app.dependency_overrides[get_authz_context] = lambda: admin_ctx
    client = TestClient(app)

    resp = client.get("/v1/audit")
    assert resp.status_code == 200
    assert resp.json() == []
