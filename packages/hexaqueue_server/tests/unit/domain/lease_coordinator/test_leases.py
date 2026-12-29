"""Unit tests for _LeaseExecutionMixin."""

from collections import deque
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from hexaqueue_core.domain.lease import SliceLease, SliceTaskDescriptor
from hexaqueue_server.domain.lease_coordinator.leases import _LeaseExecutionMixin
from hexaqueue_server.domain.lease_coordinator.state import CrossLoopAsyncCondition


def test_lease_execution_mixin_exposes_methods() -> None:
    """Verify _LeaseExecutionMixin exposes lease_slice."""
    assert hasattr(_LeaseExecutionMixin, "lease_slice")


@pytest.mark.asyncio
async def test_reclaim_expired_leases_deletes_from_lease_store() -> None:
    """Verify expired leases are deleted from the backing lease store on reclaim."""
    store = AsyncMock()

    class _DummyCoordinator(_LeaseExecutionMixin):
        def __init__(self) -> None:
            self._condition = CrossLoopAsyncCondition()
            self._active_leases: dict[str, SliceLease] = {}
            self._pending_tasks: deque[SliceTaskDescriptor] = deque()
            self._controller = None
            self._lease_store = store
            self._workers = {}
            self._alerts: list[tuple[object, ...]] = []

        def _sync_worker_idle_state(
            self, worker_id: str, now: datetime | None = None
        ) -> None:
            _ = (worker_id, now)

        def _emit_alert(self, *args: object, **kwargs: object) -> None:
            _ = kwargs
            self._alerts.append(args)

    coord = _DummyCoordinator()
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
    requeued = len(coord._pending_tasks)
    assert requeued == 1
