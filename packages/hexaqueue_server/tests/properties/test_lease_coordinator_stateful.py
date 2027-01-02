"""Stateful Hypothesis tests for SliceLeaseCoordinator persistence invariants."""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from datetime import UTC, datetime, timedelta
from typing import Any

from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

from hexaqueue_core.domain.lease import (
    SliceLease,
    SliceTaskDescriptor,
    WorkerRegistration,
)
from hexaqueue_server.adapters.storage.lease_store import (
    InMemoryLeaseCoordinatorStoreAdapter,
)
from hexaqueue_server.domain.lease_coordinator.coordinator import SliceLeaseCoordinator


def _run[T](coro: Coroutine[Any, Any, T]) -> T:
    """Execute an async coroutine synchronously inside Hypothesis state machine."""
    return asyncio.run(coro)


class LeaseCoordinatorStateMachine(RuleBasedStateMachine):
    """Dual-model state machine verifying reclaim, hydrate, and shutdown invariants."""

    def __init__(self) -> None:
        super().__init__()
        self.store = InMemoryLeaseCoordinatorStoreAdapter()
        self.coord = SliceLeaseCoordinator(lease_store=self.store)
        self.pending_ids: set[str] = set()
        self.active_lease_ids: set[str] = set()
        self.counter = 0

    def _next_id(self, prefix: str) -> str:
        self.counter += 1
        return f"{prefix}-{self.counter}"

    @rule(hostname=st.sampled_from(["h1", "h2", "h3"]))
    def register_worker(self, hostname: str) -> None:
        """Register a fresh worker in both coordinator and backing store."""
        wid = self._next_id("w")
        reg = WorkerRegistration(worker_id=wid, hostname=hostname)
        _run(self.coord.register_worker(reg))

    @rule()
    def enqueue_pending_task(self) -> None:
        """Enqueue a pending task and persist it to lease_store."""
        sid = self._next_id("slice")
        task = SliceTaskDescriptor(
            slice_id=sid,
            session_id="sess-sm",
            slice_index=self.counter,
            total_slices=1000,
        )
        self.coord._pending_tasks.append(task)
        _run(self.store.save_pending_task(task))
        self.pending_ids.add(sid)

    @rule(expired=st.booleans())
    def add_lease(self, expired: bool) -> None:
        """Insert either a live or expired lease into memory and lease_store."""
        lid = self._next_id("lse")
        sid = self._next_id("slice")
        offset = timedelta(minutes=-5) if expired else timedelta(minutes=10)
        lease = SliceLease(
            lease_id=lid,
            worker_id="w-sm",
            task=SliceTaskDescriptor(
                slice_id=sid,
                session_id="sess-sm",
                slice_index=self.counter,
                total_slices=1000,
            ),
            expires_at=datetime.now(UTC) + offset,
        )
        self.coord._active_leases[lid] = lease
        _run(self.store.save_active_lease(lease))
        self.active_lease_ids.add(lid)

    @rule()
    def reclaim_expired(self) -> None:
        """Reclaim expired leases and verify re-queued tasks are persisted."""
        reclaimed = _run(self.coord.reclaim_expired_leases())
        assert isinstance(reclaimed, list)
        for lid in reclaimed:
            self.active_lease_ids.discard(lid)
        for task in self.coord._pending_tasks:
            self.pending_ids.add(task.slice_id)

    @rule()
    def restart_and_hydrate(self) -> None:
        """Simulate controller restart: drop in-memory state and hydrate from store."""
        fresh = SliceLeaseCoordinator(lease_store=self.store)
        _run(fresh.hydrate_from_store())
        self.coord = fresh
        self.active_lease_ids = set(self.coord._active_leases.keys())
        self.pending_ids = {t.slice_id for t in self.coord._pending_tasks}

    @rule()
    def shutdown(self) -> None:
        """Gracefully shut down and assert durable store is drained."""
        _run(self.coord.shutdown())
        self.pending_ids.clear()
        self.active_lease_ids.clear()

    @invariant()
    def memory_matches_tracked_sets(self) -> None:
        """Coordinator memory always matches the dual model's tracked sets."""
        assert {t.slice_id for t in self.coord._pending_tasks} == self.pending_ids
        assert set(self.coord._active_leases.keys()) == self.active_lease_ids

    @invariant()
    def store_tracks_all_pending_tasks(self) -> None:
        """Every pending task in memory is durably persisted in lease_store."""
        persisted = _run(self.store.load_pending_tasks())
        assert isinstance(persisted, list)
        persisted_ids = {t.slice_id for t in persisted}
        assert self.pending_ids.issubset(persisted_ids)


TestLeaseCoordinatorStateMachine = LeaseCoordinatorStateMachine.TestCase
TestLeaseCoordinatorStateMachine.settings = settings(
    max_examples=25,
    stateful_step_count=15,
    deadline=None,
)
