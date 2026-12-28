"""Unit tests for DatabaseBoundaryAuditLoggerAdapter (#234)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from hexaqueue_core.domain.security import BoundaryAuditRecord
from hexaqueue_server.adapters.storage.audit import (
    DatabaseBoundaryAuditLoggerAdapter,
    create_boundary_audit_logger,
)


@pytest.fixture
def sync_engine():
    """Create an in-memory SQLite engine for hermetic audit store tests."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        echo=False,
    )
    yield engine
    engine.dispose()


@pytest.mark.anyio
async def test_durable_audit_logger_persists_and_filters(sync_engine) -> None:
    """Verify records persist durably, survive new adapter instances, and filter cleanly.

    Args:
        sync_engine: In-memory SQLite engine fixture.

    Returns:
        None.
    """
    base_time = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    writer = DatabaseBoundaryAuditLoggerAdapter(
        engine=sync_engine,
        emit_structured_log=False,
    )
    r1 = BoundaryAuditRecord(
        audit_id="aud-1",
        timestamp_utc=base_time,
        action="job_cancelled",
        authorization_verdict="ALLOWED",
        caller_spiffe_id="spiffe://hexaqueue.local/user/alice",
        target_boundary="/v1/jobs/j-1/cancel",
        target_resource_id="j-1",
        status_code=200,
    )
    r2 = BoundaryAuditRecord(
        audit_id="aud-2",
        timestamp_utc=base_time + timedelta(seconds=10),
        action="node_cordoned",
        authorization_verdict="DENIED",
        caller_spiffe_id="spiffe://hexaqueue.local/user/bob",
        target_boundary="/v1/nodes/n-1/cordon",
        target_resource_id="n-1",
        status_code=403,
    )
    await writer.log_access(r1)
    await writer.log_access(r2)

    # Read from a brand-new adapter instance sharing only the engine.
    reader = DatabaseBoundaryAuditLoggerAdapter(
        engine=sync_engine,
        emit_structured_log=False,
    )
    recent = await reader.get_recent_records(limit=10)
    recent_ids = [r.audit_id for r in recent]
    assert recent_ids == ["aud-1", "aud-2"]

    denied = await reader.query_records(verdict="DENIED")
    denied_ids = [r.audit_id for r in denied]
    assert denied_ids == ["aud-2"]

    by_action = await reader.query_records(action="job_cancelled")
    action_ids = [r.audit_id for r in by_action]
    assert action_ids == ["aud-1"]

    by_actor = await reader.query_records(actor="bob")
    actor_ids = [r.audit_id for r in by_actor]
    assert actor_ids == ["aud-2"]

    by_boundary = await reader.query_records(target_boundary="/v1/jobs")
    boundary_ids = [r.audit_id for r in by_boundary]
    assert boundary_ids == ["aud-1"]


def test_create_boundary_audit_logger_fallback_sqlite() -> None:
    """Verify default factory returns a durable adapter without env config."""
    logger = create_boundary_audit_logger(emit_structured_log=False)
    is_durable = isinstance(logger, DatabaseBoundaryAuditLoggerAdapter)
    assert is_durable is True


@pytest.mark.anyio
async def test_durable_audit_logger_concurrent_writes_thread_safe(sync_engine) -> None:
    """Verify concurrent log_access calls serialize safely on StaticPool SQLite."""
    import asyncio

    logger = DatabaseBoundaryAuditLoggerAdapter(
        engine=sync_engine,
        emit_structured_log=False,
    )
    base_time = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    records = [
        BoundaryAuditRecord(
            audit_id=f"conc-{i}",
            timestamp_utc=base_time + timedelta(milliseconds=i),
            action="POST",
            authorization_verdict="ALLOWED",
            target_boundary="/v1/collateral/stage",
            target_resource_id="/v1/collateral/stage",
            status_code=200,
        )
        for i in range(25)
    ]
    await asyncio.gather(*(logger.log_access(r) for r in records))
    stored = await logger.get_recent_records(limit=100)
    stored_count = len(stored)
    assert stored_count == 25
