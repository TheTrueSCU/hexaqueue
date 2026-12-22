"""Unit tests for DatabaseLeaseCoordinatorStoreAdapter using SQLite."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine

from hexaqueue_core.domain.lease import (
    SliceLease,
    SliceTaskDescriptor,
    TrustTier,
    WorkerRegistration,
)
from hexaqueue_server.adapters.storage.lease_store import (
    DatabaseLeaseCoordinatorStoreAdapter,
)


@pytest.mark.asyncio
async def test_database_lease_coordinator_store_round_trip(tmp_path: object) -> None:
    """Verify workers, active leases, and pending tasks persist across store instances."""
    db_path = f"{tmp_path}/lease_store.sqlite3"
    engine1 = create_engine(f"sqlite:///{db_path}")
    store1 = DatabaseLeaseCoordinatorStoreAdapter(engine=engine1)

    now = datetime.now(UTC)
    reg = WorkerRegistration(
        worker_id="rjdw-01",
        ocpus=4,
        trust_tier=TrustTier.PERSONAL,
        owner_id="rjdw",
        labels={"workstation": "true", "max_jobs": "2"},
    )
    task_old = SliceTaskDescriptor(
        session_id="sess-1",
        slice_id="slice-old",
        owner_id="rjdw",
        created_at=now - timedelta(seconds=10),
        test_nodeids=["t::old"],
    )
    task_new = SliceTaskDescriptor(
        session_id="sess-1",
        slice_id="slice-new",
        owner_id="rjdw",
        created_at=now,
        test_nodeids=["t::new"],
    )
    lease = SliceLease(
        task=task_old,
        worker_id="rjdw-01",
        leased_at=now,
        expires_at=now + timedelta(seconds=90),
    )

    await store1.save_worker(reg, now)
    await store1.save_pending_task(task_new)
    await store1.save_pending_task(task_old)
    await store1.save_active_lease(lease)
    engine1.dispose()

    # Simulate controller restart with fresh SQLAlchemy engine
    engine2 = create_engine(f"sqlite:///{db_path}")
    store2 = DatabaseLeaseCoordinatorStoreAdapter(engine=engine2)

    workers = await store2.load_workers()
    assert len(workers) == 1
    assert workers[0][0].worker_id == "rjdw-01"
    assert workers[0][0].owner_id == "rjdw"
    assert workers[0][0].trust_tier == TrustTier.PERSONAL
    assert workers[0][0].labels["max_jobs"] == "2"

    pending = await store2.load_pending_tasks()
    assert [t.slice_id for t in pending] == ["slice-old", "slice-new"]

    leases = await store2.load_active_leases()
    assert len(leases) == 1
    assert leases[0].lease_id == lease.lease_id
    assert leases[0].worker_id == "rjdw-01"

    await store2.delete_active_lease(lease.lease_id)
    await store2.delete_pending_task("slice-old")
    await store2.delete_worker("rjdw-01")
    assert await store2.load_workers() == []
    assert await store2.load_active_leases() == []
    assert [t.slice_id for t in await store2.load_pending_tasks()] == ["slice-new"]
    engine2.dispose()
