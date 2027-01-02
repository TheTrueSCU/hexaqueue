"""Unit tests for _LeaseExecutionMixin and lease persistence invariants."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import create_engine

from hexaqueue_core.domain.lease import (
    SliceLease,
    SliceTaskDescriptor,
    WorkerRegistration,
)
from hexaqueue_server.adapters.storage.audit import DatabaseBoundaryAuditLoggerAdapter
from hexaqueue_server.adapters.storage.lease_store import (
    DatabaseLeaseCoordinatorStoreAdapter,
    InMemoryLeaseCoordinatorStoreAdapter,
)
from hexaqueue_server.adapters.storage.settings import DatabaseClusterSettingsAdapter
from hexaqueue_server.domain.lease_coordinator.coordinator import SliceLeaseCoordinator
from hexaqueue_server.domain.lease_coordinator.leases import _LeaseExecutionMixin


def test_lease_execution_mixin_exposes_methods() -> None:
    """Verify _LeaseExecutionMixin exposes lease_slice."""
    assert hasattr(_LeaseExecutionMixin, "lease_slice")


@pytest.mark.asyncio
async def test_reclaim_expired_leases_deletes_from_lease_store() -> None:
    """Verify expired leases are deleted and re-queued tasks are persisted on reclaim."""
    store = AsyncMock()
    coord = _LeaseExecutionMixin(lease_store=store)
    expired_task = SliceTaskDescriptor(
        slice_id="slice-expired-1",
        session_id="sess-1",
        slice_index=0,
        total_slices=1,
    )
    expired_lease = SliceLease(
        lease_id="lse-expired-1",
        worker_id="worker-dead",
        task=expired_task,
        expires_at=datetime.now(UTC) - timedelta(seconds=30),
    )
    coord._active_leases[expired_lease.lease_id] = expired_lease

    reclaimed = await coord.reclaim_expired_leases()

    assert reclaimed == ["lse-expired-1"]
    store.delete_active_lease.assert_awaited_once_with("lse-expired-1")
    store.save_pending_task.assert_awaited_once_with(expired_task)
    requeued = len(coord._pending_tasks)
    assert requeued == 1


@pytest.mark.asyncio
async def test_reclaim_expired_leases_caps_alert_sample() -> None:
    """Verify reclaim alert body truncates lease IDs when > 20 leases expire."""
    store = AsyncMock()
    alerts: list[str] = []
    coord = _LeaseExecutionMixin(lease_store=store)
    now = datetime.now(UTC)
    for i in range(25):
        task = SliceTaskDescriptor(
            slice_id=f"slice-exp-{i}",
            session_id="sess-cap",
            slice_index=i,
            total_slices=25,
        )
        coord._active_leases[f"lse-exp-{i}"] = SliceLease(
            lease_id=f"lse-exp-{i}",
            worker_id="worker-dead",
            task=task,
            expires_at=now - timedelta(seconds=10),
        )

    with patch.object(
        coord,
        "_emit_alert",
        side_effect=lambda _c, _k, _t, body, **_kw: alerts.append(body),
    ):
        reclaimed = await coord.reclaim_expired_leases()

    assert len(reclaimed) == 25
    assert len(alerts) == 1
    assert "... and 5 more" in alerts[0]


@pytest.mark.asyncio
async def test_hydrate_prunes_expired_leases_and_stale_workers() -> None:
    """Verify startup hydration drops expired leases and stale workers holding only expired leases."""
    store = InMemoryLeaseCoordinatorStoreAdapter()
    now = datetime.now(UTC)
    stale_worker = WorkerRegistration(worker_id="w-stale", hostname="h1")
    live_worker = WorkerRegistration(worker_id="w-live", hostname="h2")
    await store.save_worker(stale_worker, now - timedelta(hours=5))
    await store.save_worker(live_worker, now - timedelta(hours=5))

    expired_lease = SliceLease(
        lease_id="lse-old",
        worker_id="w-stale",
        task=SliceTaskDescriptor(
            slice_id="slice-old", session_id="s1", slice_index=0, total_slices=1
        ),
        expires_at=now - timedelta(minutes=5),
    )
    live_lease = SliceLease(
        lease_id="lse-live",
        worker_id="w-live",
        task=SliceTaskDescriptor(
            slice_id="slice-live", session_id="s2", slice_index=0, total_slices=1
        ),
        expires_at=now + timedelta(minutes=10),
    )
    await store.save_active_lease(expired_lease)
    await store.save_active_lease(live_lease)

    coord = SliceLeaseCoordinator(lease_store=store)
    counts = await coord.hydrate_from_store()

    assert counts == {"workers": 1, "active_leases": 1, "pending_tasks": 0}
    remaining_leases = [lse.lease_id for lse in await store.load_active_leases()]
    remaining_workers = [reg.worker_id for reg, _ in await store.load_workers()]
    assert remaining_leases == ["lse-live"]
    assert remaining_workers == ["w-live"]


@pytest.mark.asyncio
async def test_shutdown_deletes_drained_leases_and_pending_tasks() -> None:
    """Verify shutdown removes drained pending tasks and active leases from lease_store."""
    store = InMemoryLeaseCoordinatorStoreAdapter()
    pending_task = SliceTaskDescriptor(
        slice_id="slice-pend", session_id="s1", slice_index=0, total_slices=1
    )
    active_lease = SliceLease(
        lease_id="lse-act",
        worker_id="w1",
        task=SliceTaskDescriptor(
            slice_id="slice-act", session_id="s2", slice_index=0, total_slices=1
        ),
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    await store.save_pending_task(pending_task)
    await store.save_active_lease(active_lease)

    coord = SliceLeaseCoordinator(lease_store=store)
    coord._pending_tasks.append(pending_task)
    coord._active_leases[active_lease.lease_id] = active_lease

    drained = await coord.shutdown()

    assert drained == 2
    assert await store.load_pending_tasks() == []
    assert await store.load_active_leases() == []


def test_storage_adapters_expose_close() -> None:
    """Verify SQLAlchemy-backed adapters dispose cleanly via close()."""
    lease_store = DatabaseLeaseCoordinatorStoreAdapter(
        create_engine("sqlite:///:memory:")
    )
    settings = DatabaseClusterSettingsAdapter("sqlite:///:memory:")
    audit = DatabaseBoundaryAuditLoggerAdapter("sqlite:///:memory:")

    lease_store.close()
    settings.close()
    audit.close()
