"""Unit tests for operator job priority-bump and force-requeue controls (#234)."""

from __future__ import annotations

import asyncio

from fastapi import FastAPI
from fastapi.testclient import TestClient

from hexaqueue_core.domain.rbac import AuthzContext, Role
from hexaqueue_server.adapters.api.auth import get_authz_context
from hexaqueue_server.adapters.api.job_controls import create_job_controls_router
from hexaqueue_server.adapters.storage.audit import DatabaseBoundaryAuditLoggerAdapter


def _build_client(
    ctx: AuthzContext,
    logger: DatabaseBoundaryAuditLoggerAdapter | None = None,
) -> TestClient:
    app = FastAPI()
    if logger is not None:
        app.state.audit_logger = logger
    app.include_router(create_job_controls_router(), prefix="/v1")
    app.dependency_overrides[get_authz_context] = lambda: ctx
    return TestClient(app)


def test_job_controls_priority_bump_and_force_requeue() -> None:
    """Verify operators can bump priority and force-requeue with audit trail entries."""
    logger = DatabaseBoundaryAuditLoggerAdapter(emit_structured_log=False)
    operator_ctx = AuthzContext(
        principal_id="u-ops",
        roles=frozenset({"operator"}),
        role_mask=int(Role.OPERATOR),
        permissions=frozenset({"jobs.manage.any"}),
    )
    client = _build_client(operator_ctx, logger)

    res_prio = client.post(
        "/v1/jobs/j-42/priority",
        json={"priority": 10, "reason": "incident mitigation"},
    )
    assert res_prio.status_code == 200
    assert res_prio.json()["priority"] == 10

    res_requeue = client.post("/v1/jobs/j-42/force-requeue")
    assert res_requeue.status_code == 200
    assert res_requeue.json()["requeued"] is True

    records = asyncio.run(logger.get_recent_records(limit=10))
    actions = [r.action for r in records]
    assert actions == ["job_priority_bumped", "job_force_requeued"]


def test_job_controls_forbids_non_operator() -> None:
    """Verify callers lacking jobs.manage.any receive 403."""
    user_ctx = AuthzContext(
        principal_id="u-user",
        roles=frozenset({"user"}),
        permissions=frozenset({"jobs.read.own"}),
    )
    client = _build_client(user_ctx)
    res_prio = client.post("/v1/jobs/j-42/priority", json={"priority": 5})
    assert res_prio.status_code == 403
    res_requeue = client.post("/v1/jobs/j-42/force-requeue")
    assert res_requeue.status_code == 403
