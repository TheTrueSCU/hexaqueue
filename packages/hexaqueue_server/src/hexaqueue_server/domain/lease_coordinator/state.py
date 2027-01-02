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
    TrustTier,
    WorkerRegistration,
)
from hexaqueue_core.domain.notification import NotificationAlertCategory
from hexaqueue_core.domain.pool import AutoscalerDecision, InstancePoolState
from hexaqueue_core.ports.logging import LogChunk
from hexaqueue_core.ports.storage import PresignedStoragePort
from hexaqueue_server.ports.lease_store import LeaseCoordinatorStorePort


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
        local_affinity_window_seconds: float | None = None,
        lease_store: LeaseCoordinatorStorePort | None = None,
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
        self._lease_store: LeaseCoordinatorStorePort | None = lease_store

        # Local trust-tier soft-affinity grace window (#381)
        if local_affinity_window_seconds is None:
            raw_window = os.environ.get(
                "HEXAQUEUE_LOCAL_AFFINITY_WINDOW_SECONDS", "2.0"
            ).strip()
            try:
                resolved_window = float(raw_window) if raw_window else 2.0
            except ValueError:
                resolved_window = 2.0
            self._local_affinity_window_seconds: float = max(0.0, resolved_window)
        else:
            self._local_affinity_window_seconds = max(
                0.0, float(local_affinity_window_seconds)
            )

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

    async def _persist_lease_grant(self, slice_id: str, lease: SliceLease) -> None:
        """Persist task transition from pending to active lease when store is bound."""
        if self._lease_store is None:
            return
        with contextlib.suppress(Exception):
            await self._lease_store.delete_pending_task(slice_id)
        with contextlib.suppress(Exception):
            await self._lease_store.save_active_lease(lease)

    async def deregister_worker(self, worker_id: str) -> bool:
        """Gracefully remove a registered worker and persist the deletion.

        Args:
            worker_id: Unique worker identifier to remove.

        Returns:
            True if the worker was registered and removed, False otherwise.
        """
        async with self._lock:
            removed = self._registered_workers.pop(worker_id, None) is not None
            self._worker_last_seen.pop(worker_id, None)
            self._worker_idle_since.pop(worker_id, None)
            self._worker_telemetry.pop(worker_id, None)
        if self._lease_store is not None:
            with contextlib.suppress(Exception):
                await self._lease_store.delete_worker(worker_id)
        return removed

    async def hydrate_from_store(self) -> dict[str, int]:
        """Restore persisted workers, active leases, and pending tasks on startup.

        Returns:
            Dictionary with counts of hydrated ``workers``, ``active_leases``,
            and ``pending_tasks``.

        Notes/Architectural Intent:
            Prunes workers whose ``last_heartbeat_at`` exceeds
            ``HEXAQUEUE_STALE_WORKER_TTL_SECONDS`` (default 3600s; ``<= 0``
            disables pruning) unless they hold an active lease, preventing
            ungracefully disconnected ephemeral workers from accumulating
            indefinitely in ``HEXAQUEUE_LEASE_WORKERS``.
        """
        if self._lease_store is None:
            return {"workers": 0, "active_leases": 0, "pending_tasks": 0}
        workers = await self._lease_store.load_workers()
        leases = await self._lease_store.load_active_leases()
        tasks = await self._lease_store.load_pending_tasks()
        raw_ttl = os.environ.get("HEXAQUEUE_STALE_WORKER_TTL_SECONDS", "3600").strip()
        try:
            stale_ttl = float(raw_ttl) if raw_ttl else 3600.0
        except ValueError:
            stale_ttl = 3600.0
        now = datetime.now(UTC)
        live_leases: list[SliceLease] = []
        expired_lease_ids: list[str] = []
        for lease in leases:
            if lease.expires_at > now:
                live_leases.append(lease)
            else:
                expired_lease_ids.append(lease.lease_id)
        leased_worker_ids = {lease.worker_id for lease in live_leases}
        active_workers: list[tuple[WorkerRegistration, datetime]] = []
        pruned_worker_ids: list[str] = []
        for reg, last_seen in workers:
            age_seconds = (now - last_seen).total_seconds()
            if (
                stale_ttl > 0
                and age_seconds > stale_ttl
                and reg.worker_id not in leased_worker_ids
            ):
                pruned_worker_ids.append(reg.worker_id)
            else:
                active_workers.append((reg, last_seen))
        async with self._condition:
            for reg, last_seen in active_workers:
                self._registered_workers[reg.worker_id] = reg
                self._worker_last_seen[reg.worker_id] = last_seen
            for lease in live_leases:
                self._active_leases[lease.lease_id] = lease
            existing_slice_ids = {t.slice_id for t in self._pending_tasks}
            for task in tasks:
                if task.slice_id not in existing_slice_ids:
                    self._pending_tasks.append(task)
                    existing_slice_ids.add(task.slice_id)
            for reg, last_seen in active_workers:
                self._sync_worker_idle_state(reg.worker_id, last_seen)
            if self._pending_tasks:
                self._condition.notify_all()
        for worker_id in pruned_worker_ids:
            with contextlib.suppress(Exception):
                await self._lease_store.delete_worker(worker_id)
        for lease_id in expired_lease_ids:
            with contextlib.suppress(Exception):
                await self._lease_store.delete_active_lease(lease_id)
        return {
            "workers": len(active_workers),
            "active_leases": len(live_leases),
            "pending_tasks": len(tasks),
        }

    def _is_task_allowed_for_worker(
        self,
        task: SliceTaskDescriptor,
        worker: WorkerRegistration | None,
    ) -> bool:
        """Enforce PERSONAL/TEAM/SHARED node trust-tier scheduling boundaries."""
        if worker is None or worker.trust_tier == TrustTier.SHARED:
            return True
        if worker.trust_tier == TrustTier.PERSONAL:
            return bool(
                worker.owner_id and task.owner_id and task.owner_id == worker.owner_id
            )
        if worker.trust_tier == TrustTier.TEAM:
            return bool(
                worker.team_id and task.team_id and task.team_id == worker.team_id
            )
        return False

    @staticmethod
    def _worker_affinity_rank(worker: WorkerRegistration | None) -> int:
        """Return dispatch preference rank (lower is preferred).

        Preference order:
            0: PERSONAL worker
            1: TEAM worker
            2: SHARED local workstation worker
            3: SHARED cloud worker (or unregistered fallback)
        """
        if worker is None:
            return 3
        if worker.trust_tier == TrustTier.PERSONAL:
            return 0
        if worker.trust_tier == TrustTier.TEAM:
            return 1
        if str(worker.labels.get("workstation", "")).strip().lower() == "true":
            return 2
        return 3

    def _is_worker_online(self, worker_id: str, now: datetime) -> bool:
        """Return True if ``worker_id`` was seen within the last 60 seconds."""
        last_seen = self._worker_last_seen.get(worker_id)
        if last_seen is None:
            return False
        return (now - last_seen) <= timedelta(seconds=60)

    def _worker_has_free_capacity(self, worker: WorkerRegistration) -> bool:
        """Return True if ``worker`` has fewer active leases than its capacity."""
        active_count = sum(
            1
            for lse in self._active_leases.values()
            if lse.worker_id == worker.worker_id
        )
        raw_max_jobs = worker.labels.get("max_jobs")
        max_capacity: int | None = None
        if raw_max_jobs is not None:
            try:
                parsed = int(str(raw_max_jobs).strip())
                if parsed >= 1:
                    max_capacity = parsed
            except ValueError:
                max_capacity = None
        if max_capacity is None:
            is_workstation = (
                str(worker.labels.get("workstation", "")).strip().lower() == "true"
            )
            max_capacity = 1 if is_workstation else max(1, worker.ocpus)
        return active_count < max_capacity

    def _is_task_deferred_by_affinity(
        self,
        task: SliceTaskDescriptor,
        worker: WorkerRegistration | None,
        now: datetime,
    ) -> bool:
        """Return True when ``task`` should be held for a higher-priority online idle worker."""
        window = self._local_affinity_window_seconds
        if window <= 0.0:
            return False
        worker_rank = self._worker_affinity_rank(worker)
        if worker_rank <= 0:
            return False
        age_seconds = (now - task.created_at).total_seconds()
        if age_seconds >= window:
            return False

        requesting_id = worker.worker_id if worker is not None else None
        for other_id, other in self._registered_workers.items():
            if other_id == requesting_id:
                continue
            if self._worker_affinity_rank(other) >= worker_rank:
                continue
            if not self._is_worker_online(other_id, now):
                continue
            if not self._is_task_allowed_for_worker(task, other):
                continue
            if self._worker_has_free_capacity(other):
                return True
        return False


__all__ = [
    "normalize_pool_ids",
]
