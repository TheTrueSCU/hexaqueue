"""Shared runtime state base for slice lease coordinator components.

Notes/Architectural Intent:
    Centralizes all mutable state attributes, lock/condition primitives, and
    cross-cutting notification/idle helpers in a single typed base class so
    ``_ScalingMixin``, ``_LeaseExecutionMixin``, and ``SliceLeaseCoordinator``
    share one source of truth without ``TYPE_CHECKING`` attribute stubs or
    ``__getattr__`` escapes.
"""

import asyncio
import contextlib
import os
from collections import deque
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta

from hexastack_core.ports.logging import LoggingPort
from hexastack_core.ports.notification import NotificationPriority

from hexaqueue_core.domain.coordination import (
    CrossLoopAsyncCondition,
    CrossLoopAsyncLock,
)
from hexaqueue_core.domain.lease import (
    SliceLease,
    SliceOutcomeResponse,
    SliceTaskDescriptor,
    WorkerRegistration,
)
from hexaqueue_core.domain.notification import NotificationAlertCategory
from hexaqueue_core.domain.pool import AutoscalerDecision, InstancePoolState
from hexaqueue_core.ports.logging import LogChunk
from hexaqueue_core.ports.storage import PresignedStoragePort


def normalize_pool_ids(
    pool_id: str | None,
    pool_ids: Sequence[str] | None,
) -> list[str]:
    """Deduplicate ordered pool IDs while preserving single-pool compatibility.

    Args:
        pool_id: Optional legacy single pool identifier.
        pool_ids: Optional ordered sequence of pool identifiers.

    Returns:
        Deduplicated list of non-empty pool identifiers preserving order.

    Notes/Architectural Intent:
        Keeps multi-pool priority ordering deterministic while honoring older
        single-pool configuration callers.
    """
    ordered: list[str] = []
    seen: set[str] = set()
    for candidate in [*(pool_ids or ()), *([pool_id] if pool_id else ())]:
        cleaned = str(candidate).strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            ordered.append(cleaned)
    return ordered


class _CoordinatorBase:
    """Typed shared state container for ``SliceLeaseCoordinator`` and its mixins.

    Notes/Architectural Intent:
        Defines every runtime attribute once with concrete annotations so static
        type checking covers cross-mixin interactions directly with zero ``Any``.
    """

    def __init__(
        self,
        storage_port: PresignedStoragePort | None = None,
        collateral_service: object = None,
        default_lease_ttl_seconds: int = 90,
        autoscaler: object = None,
        pool_id: str | None = None,
        controller: object = None,
        logger: LoggingPort | None = None,
        log_store: dict[str, list[LogChunk]] | None = None,
        pool_ids: Sequence[str] | None = None,
        accepting_jobs: bool | None = None,
        intake_pause_reason: str | None = None,
        alert_callback: Callable[..., object] | None = None,
    ) -> None:
        self._storage_port: PresignedStoragePort | None = storage_port
        self._collateral_service: object = collateral_service
        self._default_ttl: int = default_lease_ttl_seconds
        self._autoscaler: object = autoscaler
        self._pool_ids: list[str] = normalize_pool_ids(pool_id, pool_ids)
        self._pool_id: str | None = self._pool_ids[0] if self._pool_ids else None
        self._controller: object = controller
        self._logger: LoggingPort | None = logger
        self._log_store: dict[str, list[LogChunk]] | None = log_store
        self._reconciler_task: asyncio.Task[None] | None = None
        self._reconciler_stop: bool = False
        self._reconcile_in_progress: bool = False
        self._reconcile_pending: bool = False

        self._lock: CrossLoopAsyncLock = CrossLoopAsyncLock()
        self._condition: CrossLoopAsyncCondition = CrossLoopAsyncCondition(
            lock=self._lock
        )

        # Worker tracking
        self._registered_workers: dict[str, WorkerRegistration] = {}
        self._worker_last_seen: dict[str, datetime] = {}
        self._worker_telemetry: dict[str, dict[str, object]] = {}
        self._worker_idle_since: dict[str, datetime] = {}

        # Scaling snapshot cache (#218, #289)
        self._cached_pool_states: dict[str, InstancePoolState] = {}
        self._last_autoscaler_decision: AutoscalerDecision | None = None
        self._last_autoscaler_decision_at: datetime | None = None
        self._last_pool_decisions: dict[str, AutoscalerDecision] = {}
        self._scaling_snapshot_refreshed_at: float = 0.0

        # Cluster intake pause state (#251)
        if accepting_jobs is None:
            raw_accept = (
                os.environ.get("HEXAQUEUE_ACCEPTING_JOBS", "true").strip().lower()
            )
            self._accepting_jobs: bool = raw_accept not in {"0", "false", "no", "off"}
        else:
            self._accepting_jobs = bool(accepting_jobs)
        if intake_pause_reason is None:
            raw_reason = os.environ.get("HEXAQUEUE_INTAKE_PAUSE_REASON", "").strip()
            self._intake_pause_reason: str | None = raw_reason or None
        else:
            self._intake_pause_reason = intake_pause_reason.strip() or None
        if self._accepting_jobs:
            self._intake_pause_reason = None
        self._alert_callback: Callable[..., object] | None = alert_callback

        # Queue tracking
        self._pending_tasks: deque[SliceTaskDescriptor] = deque()
        self._active_leases: dict[str, SliceLease] = {}
        self._cancelled_lease_ids: dict[str, float] = {}

        # Session completion tracking
        self._session_total_slices: dict[str, int] = {}
        self._session_reports: dict[str, list[SliceOutcomeResponse]] = {}
        self._session_events: dict[str, asyncio.Event] = {}
        self._session_leased_events: dict[str, asyncio.Event] = {}

    @property
    def pending_count(self) -> int:
        """Return the number of unleased pending slice tasks."""
        return len(self._pending_tasks)

    @property
    def active_lease_count(self) -> int:
        """Return the number of currently leased slice tasks."""
        return len(self._active_leases)

    @property
    def active_worker_count(self) -> int:
        """Return the count of workers seen within the last 60 seconds."""
        cutoff = datetime.now(UTC) - timedelta(seconds=60)
        return sum(1 for ts in self._worker_last_seen.values() if ts >= cutoff)

    @property
    def has_autoscaler(self) -> bool:
        """Return True when an autoscaler is bound with at least one pool ID."""
        return self._autoscaler is not None and bool(self._pool_ids)

    def _sync_worker_idle_state(
        self, worker_id: str, now: datetime | None = None
    ) -> None:
        """Update idle-start timestamp for ``worker_id`` based on active leases."""
        has_active = any(
            lse.worker_id == worker_id for lse in self._active_leases.values()
        )
        if has_active:
            self._worker_idle_since.pop(worker_id, None)
        else:
            self._worker_idle_since.setdefault(worker_id, now or datetime.now(UTC))

    def _emit_alert(
        self,
        category: NotificationAlertCategory,
        dedup_key: str,
        title: str,
        body: str,
        *,
        priority: NotificationPriority = NotificationPriority.HIGH,
        tags: list[str] | None = None,
    ) -> None:
        """Invoke alert callback safely without propagating notification errors."""
        if self._alert_callback is None:
            return
        with contextlib.suppress(Exception):
            self._alert_callback(
                category,
                dedup_key,
                title,
                body,
                priority=priority,
                tags=tags,
            )

    def _any_pool_half_open(self) -> bool:
        """Hook implemented by ``_ScalingMixin`` for half-open circuit detection."""
        raise NotImplementedError

    async def _reconcile_autoscaler(self) -> None:
        """Hook implemented by ``_ScalingMixin`` to trigger autoscaler reconciliation."""
        raise NotImplementedError


__all__ = [
    "normalize_pool_ids",
]
