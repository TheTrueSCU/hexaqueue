"""Cluster test slice lease coordinator and worker dispatch engine.

Notes/Architectural Intent:
    Orchestrates pull-based distributed test slice execution across scale-to-zero
    compute worker pools. Manages worker node registrations, time-bounded slice
    leases with automatic heartbeat-driven renewal, OCI Pre-Authenticated Request
    (PAR) URL vending for content-addressable storage (CAS) collateral and coverage,
    and automatic re-enqueueing on worker dropouts.
"""

import asyncio
import contextlib
import os
from collections import deque
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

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
from hexaqueue_core.domain.pool import (
    AutoscalerDecision,
    InstancePoolState,
)
from hexaqueue_core.ports.logging import LogChunk
from hexaqueue_core.ports.storage import PresignedStoragePort
from hexaqueue_server.domain.lease_coordinator.autoscaling import _ScalingMixin
from hexaqueue_server.domain.lease_coordinator.leases import _LeaseExecutionMixin

_CIRCUIT_RANK: dict[str, int] = {
    "CLOSED": 0,
    "HALF_OPEN": 1,
    "OPEN": 2,
}


def _normalize_pool_ids(
    pool_id: str | None,
    pool_ids: Sequence[str] | None,
) -> list[str]:
    """Deduplicate ordered pool IDs while preserving explicit single-pool compatibility."""
    ordered: list[str] = []
    seen: set[str] = set()
    for candidate in [*(pool_ids or ()), *([pool_id] if pool_id else ())]:
        cleaned = str(candidate).strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            ordered.append(cleaned)
    return ordered


class SliceLeaseCoordinator(_ScalingMixin, _LeaseExecutionMixin):
    """Coordinates pull-based slice leasing and aggregation across cluster workers.

    Args:
        storage_port: Optional PresignedStoragePort for vending PAR upload and download links.
        collateral_service: Optional collateral service instance for download URL resolution.
        default_lease_ttl_seconds: Lease duration in seconds before reclamation watchdog triggers.

    Notes/Architectural Intent:
        Completely thread-safe and async-first using asyncio locks and conditions.
        Enables seamless scale-to-zero execution where workers pull slices, report coverage
        to cloud object storage via PARs, and terminate when queues drain.
    """

    def __init__(
        self,
        storage_port: PresignedStoragePort | None = None,
        collateral_service: Any = None,
        default_lease_ttl_seconds: int = 90,
        autoscaler: Any = None,
        pool_id: str | None = None,
        controller: Any = None,
        logger: LoggingPort | None = None,
        log_store: dict[str, list[LogChunk]] | None = None,
        pool_ids: Sequence[str] | None = None,
        accepting_jobs: bool | None = None,
        intake_pause_reason: str | None = None,
        alert_callback: Any | None = None,
    ) -> None:
        self._storage_port = storage_port
        self._collateral_service = collateral_service
        self._default_ttl = default_lease_ttl_seconds
        self._autoscaler = autoscaler
        self._pool_ids: list[str] = _normalize_pool_ids(pool_id, pool_ids)
        self._pool_id: str | None = self._pool_ids[0] if self._pool_ids else None
        self._controller = controller
        self._logger = logger
        self._log_store = log_store
        self._reconciler_task: asyncio.Task[None] | None = None
        self._reconciler_stop = False
        self._reconcile_in_progress = False
        self._reconcile_pending = False

        self._lock = CrossLoopAsyncLock()
        self._condition = CrossLoopAsyncCondition(lock=self._lock)

        # Worker tracking
        self._registered_workers: dict[str, WorkerRegistration] = {}
        self._worker_last_seen: dict[str, datetime] = {}
        self._worker_telemetry: dict[str, dict[str, Any]] = {}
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
        self._alert_callback = alert_callback

        # Queue tracking
        self._pending_tasks: deque[SliceTaskDescriptor] = deque()
        self._active_leases: dict[str, SliceLease] = {}
        self._cancelled_lease_ids: dict[str, float] = {}

        # Session completion tracking
        self._session_total_slices: dict[str, int] = {}
        self._session_reports: dict[str, list[SliceOutcomeResponse]] = {}
        self._session_events: dict[str, asyncio.Event] = {}
        self._session_leased_events: dict[str, asyncio.Event] = {}

    def set_alert_callback(self, callback: Any | None) -> None:
        """Attach an operational alert callback (e.g. NotificationDispatcher.dispatch_ops_alert)."""
        self._alert_callback = callback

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

    def set_controller(self, controller: Any) -> None:
        """Attach scheduler controller to coordinator for job lifecycle synchronizations.

        Args:
            controller: SchedulerControllerPort instance.
        """
        self._controller = controller

    @property
    def controller(self) -> Any:
        """Return the bound scheduler controller instance."""
        return self._controller

    @property
    def accepting_jobs(self) -> bool:
        """Return whether the cluster is currently accepting new jobs."""
        return self._accepting_jobs

    @property
    def intake_pause_reason(self) -> str | None:
        """Return optional operator reason when job intake is paused."""
        return self._intake_pause_reason

    def set_intake_state(self, accepting_jobs: bool, reason: str | None = None) -> None:
        """Pause or resume cluster job intake for maintenance or local-runner fallback.

        Args:
            accepting_jobs: Whether new jobs should be accepted by readiness probes.
            reason: Optional operator explanation when pausing intake.
        """
        self._accepting_jobs = bool(accepting_jobs)
        if self._accepting_jobs:
            self._intake_pause_reason = None
        else:
            cleaned = reason.strip() if isinstance(reason, str) else ""
            self._intake_pause_reason = cleaned or None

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
