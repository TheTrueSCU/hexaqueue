"""Unit tests for LeaseCoordinatorStorePort contract."""

from datetime import UTC, datetime, timedelta

import pytest

from hexaqueue_core.domain.lease import (
    SliceLease,
    SliceTaskDescriptor,
    TrustTier,
    WorkerRegistration,
)
from hexaqueue_server.adapters.storage.lease_store import (
    InMemoryLeaseCoordinatorStoreAdapter,
)
from hexaqueue_server.ports.lease_store import LeaseCoordinatorStorePort


@pytest.mark.asyncio
async def test_lease_coordinator_store_port_contract() -> None:
    """Verify LeaseCoordinatorStorePort round-trip contract with in-memory adapter."""
    store: LeaseCoordinatorStorePort = InMemoryLeaseCoordinatorStoreAdapter()
    now = datetime.now(UTC)

    reg = WorkerRegistration(
        worker_id="rjdw-01",
        ocpus=4,
        trust_tier=TrustTier.PERSONAL,
        owner_id="rjdw",
        labels={"workstation": "true", "max_jobs": "1"},
    )
    await store.save_worker(reg, now)
    workers = await store.load_workers()
    assert len(workers) == 1
    assert workers[0][0].worker_id == "rjdw-01"
    await store.delete_worker("rjdw-01")
    assert await store.load_workers() == []

    task = SliceTaskDescriptor(
        session_id="sess-1",
        slice_id="slice-1",
        owner_id="rjdw",
        test_nodeids=["t::1"],
    )
    await store.save_pending_task(task)
    pending = await store.load_pending_tasks()
    assert [t.slice_id for t in pending] == ["slice-1"]
    await store.delete_pending_task("slice-1")
    assert await store.load_pending_tasks() == []

    lease = SliceLease(
        task=task,
        worker_id="rjdw-01",
        expires_at=now + timedelta(seconds=60),
    )
    await store.save_active_lease(lease)
    leases = await store.load_active_leases()
    assert [lse.lease_id for lse in leases] == [lease.lease_id]
    await store.delete_active_lease(lease.lease_id)
    assert await store.load_active_leases() == []
