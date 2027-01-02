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
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from hexaqueue_core.domain.lease import (
    WorkerRegistration,
)
from hexaqueue_core.domain.lifecycle import TerminalOutcome
from hexaqueue_core.domain.pool import (
    AutoscalerDecision,
    ClusterScalingSnapshot,
    InstancePoolState,
)
from hexaqueue_server.domain.lease_coordinator.state import _CoordinatorBase

_CIRCUIT_RANK: dict[str, int] = {
    "CLOSED": 0,
    "HALF_OPEN": 1,
    "OPEN": 2,
}


def _merge_priority_circuits(
    pool_circuits: dict[str, dict[str, object]],
) -> dict[str, object]:
    """Return the healthiest circuit breaker summary across ordered fallback pools."""
    if not pool_circuits:
        return {
            "state": "CLOSED",
            "reason": None,
            "retry_after_seconds": 0.0,
            "trip_count": 0,
        }
    return min(
        pool_circuits.values(),
        key=lambda c: (
            _CIRCUIT_RANK.get(str(c.get("state", "CLOSED")).upper(), 0),
            float(str(c.get("retry_after_seconds", 0.0))),
        ),
    )


class _ScalingMixin(_CoordinatorBase):
    """Autoscaler reconciliation, pool readiness, and scaling snapshot mixin."""

    def get_worker_ttl_metadata(
        self, worker_id: str, now: datetime | None = None
    ) -> dict[str, object]:
        """Compute worker classification, idle scale-down TTL, and heartbeat expiry.

        Args:
            worker_id: Registered worker node identifier.
            now: Optional UTC timestamp override for deterministic evaluation.

        Returns:
            Dictionary with ``worker_kind``, ``idle_since``, ``scale_down_at``,
            ``idle_ttl_seconds``, and ``heartbeat_ttl_seconds``.
        """
        current = now or datetime.now(UTC)
        reg = self._registered_workers.get(worker_id)
        labels = reg.labels if reg is not None else {}
        lowered = worker_id.lower()
        is_baseline = (
            labels.get("worker_kind") == "baseline"
            or lowered.startswith("baseline-")
            or "-baseline-" in lowered
        )
        worker_kind = "baseline" if is_baseline else "burst"

        last_seen = self._worker_last_seen.get(
            worker_id, reg.registered_at if reg is not None else current
        )
        elapsed_hb = max(0.0, (current - last_seen).total_seconds())
        heartbeat_ttl_seconds = round(max(0.0, 60.0 - elapsed_hb), 1)

        active_leases = sum(
            1 for lse in self._active_leases.values() if lse.worker_id == worker_id
        )
        idle_ttl_seconds: int | None = None
        if worker_kind == "burst":
            raw_label_ttl = labels.get("idle_ttl_seconds")
            if raw_label_ttl is not None and str(raw_label_ttl).isdigit():
                idle_ttl_seconds = int(raw_label_ttl)
            elif self._cached_pool_states:
                first_state = next(iter(self._cached_pool_states.values()))
                idle_ttl_seconds = first_state.idle_drain_seconds
            elif self.has_autoscaler:
                idle_ttl_seconds = 300

        idle_since: datetime | None = None
        scale_down_at: datetime | None = None
        if active_leases == 0 and worker_kind == "burst":
            idle_since = self._worker_idle_since.get(worker_id, last_seen)
            if idle_ttl_seconds is not None:
                scale_down_at = idle_since + timedelta(seconds=idle_ttl_seconds)

        return {
            "worker_kind": worker_kind,
            "idle_since": idle_since,
            "scale_down_at": scale_down_at,
            "idle_ttl_seconds": idle_ttl_seconds,
            "heartbeat_ttl_seconds": heartbeat_ttl_seconds,
        }

    def list_active_workers(
        self, max_age_seconds: float = 60.0
    ) -> list[tuple[WorkerRegistration, int, datetime]]:
        """Return registered workers seen recently along with active lease counts.

        Args:
            max_age_seconds: Maximum age in seconds since last worker heartbeat.

        Returns:
            List of ``(WorkerRegistration, active_lease_count, last_seen)`` tuples.
        """
        cutoff = datetime.now(UTC) - timedelta(seconds=max_age_seconds)
        lease_counts: dict[str, int] = {}
        for lease in self._active_leases.values():
            lease_counts[lease.worker_id] = lease_counts.get(lease.worker_id, 0) + 1

        workers: list[tuple[WorkerRegistration, int, datetime]] = []
        for worker_id, reg in self._registered_workers.items():
            last_seen = self._worker_last_seen.get(worker_id, reg.registered_at)
            if last_seen >= cutoff:
                workers.append((reg, lease_counts.get(worker_id, 0), last_seen))
        return workers

    @property
    def autoscaler(self) -> object:
        """Return the attached instance pool autoscaler, if configured."""
        return self._autoscaler

    def _effective_pool_ids(self) -> list[str]:
        """Return ordered active pool IDs, honoring direct ``_pool_id`` overrides."""
        if self._pool_ids:
            if self._pool_id and self._pool_id not in self._pool_ids:
                return [self._pool_id, *self._pool_ids]
            return list(self._pool_ids)
        return [self._pool_id] if self._pool_id else []

    @property
    def has_autoscaler(self) -> bool:
        """Return whether an instance pool autoscaler is registered."""
        return self._autoscaler is not None and bool(self._effective_pool_ids())

    def get_capacity_readiness(self) -> dict[str, object]:
        """Evaluate current worker and burst-pool capacity readiness.

        Returns:
            Dictionary containing ``capacity_state`` (``"READY"``, ``"SCALING"``,
            or ``"DEGRADED"``), ``ready`` boolean, ``active_workers``,
            ``pending_slices``, ``active_leases``, ``pool_id``, ``pool_ids``,
            ``pool_circuit``, ``pool_circuits``, and ``budget_strategy``.
        """
        active_workers = self.active_worker_count
        pending = self.pending_count
        active = self.active_lease_count
        pool_ids = self._effective_pool_ids()
        pool_circuits: dict[str, dict[str, object]] = {}
        get_status = (
            getattr(self._autoscaler, "get_pool_circuit_status", None)
            if self._autoscaler is not None
            else None
        )
        if callable(get_status):
            for pid in pool_ids:
                status = get_status(pid)
                if isinstance(status, dict):
                    pool_circuits[pid] = status

        if (
            self._pool_id is not None
            and len(pool_circuits) == 1
            and self._pool_id in pool_circuits
        ):
            circuit_info = pool_circuits[self._pool_id]
        else:
            circuit_info = _merge_priority_circuits(pool_circuits)

        pacing = (
            getattr(self._autoscaler, "credit_pacing", None)
            if self._autoscaler is not None
            else None
        )
        budget_strategy = pacing.strategy.value if pacing is not None else None

        if not self._accepting_jobs:
            capacity_state = "PAUSED"
            is_ready = False
        elif active_workers > 0:
            capacity_state = "READY"
            is_ready = True
        elif circuit_info.get("state") == "OPEN":
            capacity_state = "DEGRADED"
            is_ready = False
        elif self.has_autoscaler:
            capacity_state = "SCALING" if pending > 0 else "READY"
            is_ready = True
        else:
            capacity_state = "DEGRADED" if pending > 0 else "READY"
            is_ready = pending == 0

        return {
            "accepting_jobs": self._accepting_jobs,
            "intake_pause_reason": self._intake_pause_reason,
            "capacity_state": capacity_state,
            "ready": is_ready,
            "active_workers": active_workers,
            "pending_slices": pending,
            "active_leases": active,
            "pool_id": self._pool_id,
            "pool_ids": pool_ids,
            "pool_circuit": circuit_info,
            "pool_circuits": pool_circuits,
            "budget_strategy": budget_strategy,
        }

    def _log_autoscaler_decision(
        self,
        decision: object,
        pending: int,
        active: int,
    ) -> None:
        """Emit structured info log when an autoscaler decision takes an action."""
        if (
            self._logger is not None
            and isinstance(decision, AutoscalerDecision)
            and decision.action != "NOOP"
        ):
            pid = decision.pool_id
            self._logger.info(
                f"Autoscaler decision for pool {pid}",
                extra={
                    "pool_id": pid,
                    "action": decision.action,
                    "current_nodes": decision.current_nodes,
                    "target_nodes": decision.target_nodes,
                    "pending_jobs": pending,
                    "running_jobs": active,
                    "reason": decision.reason,
                },
            )

    def _any_pool_half_open(self) -> bool:
        """Return True if any configured burst pool circuit is in HALF_OPEN state."""
        if self._autoscaler is None:
            return False
        get_status = getattr(self._autoscaler, "get_pool_circuit_status", None)
        if not callable(get_status):
            return False
        pool_ids = self._effective_pool_ids()
        return any(
            isinstance(status := get_status(pid), dict)
            and str(status.get("state", "CLOSED")).upper() == "HALF_OPEN"
            for pid in pool_ids
        )

    def _needs_periodic_reconcile(self) -> bool:
        """Return True when pending backlog, active scale-up, or non-CLOSED circuits need checks."""
        if len(self._pending_tasks) > 0:
            return True
        if self._autoscaler is None:
            return False
        pool_ids = self._effective_pool_ids()
        has_work = getattr(self._autoscaler, "has_active_reconciliation_work", None)
        if callable(has_work):
            return bool(has_work(pool_ids))
        started_map = getattr(self._autoscaler, "_scale_up_started_at", {})
        if isinstance(started_map, dict) and any(
            pid in started_map for pid in pool_ids
        ):
            return True
        get_status = getattr(self._autoscaler, "get_pool_circuit_status", None)
        if callable(get_status):
            return any(
                isinstance(status := get_status(pid), dict)
                and status.get("state") != "CLOSED"
                for pid in pool_ids
            )
        return False

    def start_reconciler(self, interval_seconds: float | None = None) -> None:
        """Start the background autoscaler reconciliation loop if not already running.

        Args:
            interval_seconds: Optional poll interval override in seconds (useful in tests).

        Notes/Architectural Intent:
            Periodically reconciles ``OPEN -> HALF_OPEN`` circuit recovery and stalled
            ``SCALING`` instance pools even when no new slices or webhooks arrive (#219).
        """
        if self._reconciler_task is not None and not self._reconciler_task.done():
            return
        if interval_seconds is not None:
            interval = max(0.01, float(interval_seconds))
        else:
            raw = os.environ.get(
                "HEXAQUEUE_AUTOSCALER_RECONCILE_INTERVAL_SECONDS", "30.0"
            ).strip()
            try:
                interval = max(1.0, float(raw))
            except ValueError:
                interval = 30.0
        self._reconciler_stop = False

        async def _reconcile_loop() -> None:
            while not self._reconciler_stop:
                try:
                    await asyncio.sleep(interval)
                except asyncio.CancelledError:
                    break
                if self._reconciler_stop:
                    break
                if self.has_autoscaler and self._needs_periodic_reconcile():
                    await self._reconcile_autoscaler()

        self._reconciler_task = asyncio.create_task(_reconcile_loop())

    async def stop_reconciler(self) -> None:
        """Stop the background autoscaler reconciliation loop cleanly."""
        self._reconciler_stop = True
        task = self._reconciler_task
        self._reconciler_task = None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def reconcile_capacity(self) -> None:
        """Trigger immediate autoscaler pool reconciliation for current backlog.

        Notes/Architectural Intent:
            Invoked by live control-plane endpoints (such as ``PUT /v1/budget/strategy``)
            after updating runtime pacing policies so burst-pool ceilings take effect
            immediately without waiting for the next queue enqueue or lease event.
        """
        await self._reconcile_autoscaler()

    def get_session_leased_event(self, session_id: str) -> asyncio.Event | None:
        """Return the event that triggers when the first slice of a session is leased."""
        return self._session_leased_events.get(session_id)

    def has_tracked_task(self, task_id: str) -> bool:
        """Return True if task_id matches any pending task or active lease.

        Args:
            task_id: Job, slice, or session identifier to check.

        Returns:
            True when the task is actively queued or leased in coordinator memory.

        Notes/Architectural Intent:
            Allows durable storage hydration to distinguish orphaned non-terminal
            records left behind by an ungraceful restart from live work in memory.
        """
        if any(
            t.slice_id == task_id or t.session_id == task_id
            for t in self._pending_tasks
        ):
            return True
        return any(
            lse.task.slice_id == task_id or lse.task.session_id == task_id
            for lse in self._active_leases.values()
        )

    async def _delete_drained_store_entries(
        self,
        pending_slice_ids: Sequence[str],
        lease_ids: Sequence[str],
    ) -> None:
        """Remove drained pending tasks and active leases from ``_lease_store``."""
        if self._lease_store is None:
            return
        for slice_id in pending_slice_ids:
            with contextlib.suppress(Exception):
                await self._lease_store.delete_pending_task(slice_id)
        for l_id in lease_ids:
            with contextlib.suppress(Exception):
                await self._lease_store.delete_active_lease(l_id)

    async def shutdown(self, reason: str = "Controller shutting down") -> int:
        """Stop background reconcilers, evict queued/active slices, and flush cancellations.

        Args:
            reason: Human-readable cancellation reason persisted on drained jobs.

        Returns:
            Total count of pending tasks and active leases drained during shutdown.

        Notes/Architectural Intent:
            Stops the periodic reconciler loop, records evicted leases in the cancelled
            tombstone map so workers terminate child subprocesses on next heartbeat,
            unblocks waiting session callers, and flushes CANCELLED job outcomes to
            durable storage before closing database connections.
        """
        await self.stop_reconciler()
        pending_job_ids: list[str] = []
        active_job_ids: list[str] = []
        drained_pending_slice_ids: list[str] = []
        drained_lease_ids: list[str] = []
        now_mono = time.monotonic()

        async with self._condition:
            pending_cnt = len(self._pending_tasks)
            for t in self._pending_tasks:
                drained_pending_slice_ids.append(t.slice_id)
                if t.task_type == "job":
                    pending_job_ids.append(t.slice_id)
            self._pending_tasks.clear()

            active_cnt = len(self._active_leases)
            for l_id, lse in list(self._active_leases.items()):
                drained_lease_ids.append(l_id)
                self._cancelled_lease_ids[l_id] = now_mono
                if lse.task.task_type == "job":
                    active_job_ids.append(lse.task.slice_id)
            self._active_leases.clear()

            for event in self._session_events.values():
                if not event.is_set():
                    event.set()
            for leased_event in self._session_leased_events.values():
                if not leased_event.is_set():
                    leased_event.set()

        await self._delete_drained_store_entries(
            drained_pending_slice_ids, drained_lease_ids
        )

        if self._controller is not None:
            update_outcome = getattr(self._controller, "update_job_outcome", None)
            if callable(update_outcome):
                for jid in pending_job_ids:
                    with contextlib.suppress(Exception):
                        await update_outcome(
                            job_id=jid,
                            outcome=TerminalOutcome.CANCELLED,
                            reason=reason,
                            walltime_seconds=0.0,
                        )
                for jid in active_job_ids:
                    with contextlib.suppress(Exception):
                        await update_outcome(
                            job_id=jid,
                            outcome=TerminalOutcome.CANCELLED,
                            reason=reason,
                            walltime_seconds=1.0,
                        )

        return pending_cnt + active_cnt

    async def _reconcile_autoscaler(self) -> None:
        """Coalesce concurrent autoscaler reconciliation triggers into single-flight runs."""
        if self._reconcile_in_progress:
            self._reconcile_pending = True
            return
        self._reconcile_in_progress = True
        try:
            while True:
                self._reconcile_pending = False
                await self._run_reconcile_once()
                if not self._reconcile_pending:
                    break
        finally:
            self._reconcile_in_progress = False

    def _record_last_decision(self, decision: object) -> None:
        """Cache the latest AutoscalerDecision for dashboard scaling snapshots."""
        if isinstance(decision, AutoscalerDecision):
            self._last_autoscaler_decision = decision
            self._last_autoscaler_decision_at = datetime.now(UTC)
            self._last_pool_decisions[decision.pool_id] = decision

    async def _refresh_cached_pool_states(self, pool_ids: Sequence[str]) -> None:
        """Refresh cached InstancePoolState snapshots from registered governors."""
        governors = getattr(self._autoscaler, "_governors", None)
        if not isinstance(governors, dict):
            return
        for pid in pool_ids:
            gov = governors.get(pid)
            if gov is not None and hasattr(gov, "get_pool_state"):
                with contextlib.suppress(Exception):
                    state = await gov.get_pool_state(pid)
                    if isinstance(state, InstancePoolState):
                        self._cached_pool_states[pid] = state
        self._scaling_snapshot_refreshed_at = time.time()

    def _resolve_scale_up_and_cap(
        self,
        pool_ids: Sequence[str],
        cached_state: InstancePoolState | None,
        pool_states: dict[str, InstancePoolState] | None = None,
    ) -> tuple[float | None, float, int | None]:
        """Extract active scale-up start epoch, grace threshold, and budget node cap."""
        if self._autoscaler is None:
            return None, 180.0, None
        grace_seconds = float(
            getattr(self._autoscaler, "_scale_up_grace_seconds", 180.0)
        )
        scale_up_started: float | None = None
        started_map = getattr(self._autoscaler, "_scale_up_started_at", {})
        if isinstance(started_map, dict):
            active_starts = [
                float(started_map[pid]) for pid in pool_ids if pid in started_map
            ]
            if active_starts:
                scale_up_started = min(active_starts)
        recommended_max: int | None = None
        pacing = getattr(self._autoscaler, "credit_pacing", None)
        if pacing is not None and hasattr(pacing, "recommended_max_nodes"):
            hard_ceiling = max(
                (s.max_nodes for s in (pool_states or {}).values()),
                default=(cached_state.max_nodes if cached_state is not None else 10),
            )
            recommended_max = int(pacing.recommended_max_nodes(hard_ceiling))
        return scale_up_started, grace_seconds, recommended_max

    @staticmethod
    def _resolve_scaling_labels(
        circuit_state: str,
        scale_up_started: float | None,
        elapsed: float | None,
        grace_seconds: float,
        cached_state: InstancePoolState | None,
        pool_states: dict[str, InstancePoolState] | None = None,
    ) -> tuple[str, str | None]:
        """Compute normalized ``(scaling_status, csp_lifecycle_state)`` labels."""
        states = list((pool_states or {}).values())
        if not states and cached_state is not None:
            states = [cached_state]
        has_state = bool(states)
        total_desired = sum(s.desired_nodes for s in states)
        total_ready = sum(s.ready_nodes for s in states)

        if circuit_state == "OPEN":
            scaling_status = "DEGRADED"
        elif scale_up_started is not None:
            scaling_status = (
                "STALLED" if (elapsed or 0.0) >= grace_seconds else "SCALING_UP"
            )
        elif has_state and total_desired > total_ready:
            scaling_status = "SCALING_UP"
        elif has_state and total_ready > 0:
            scaling_status = "READY"
        else:
            scaling_status = "IDLE"

        if not has_state:
            return scaling_status, None
        if circuit_state == "OPEN":
            return scaling_status, "CIRCUIT_OPEN"
        if total_desired > total_ready:
            return scaling_status, "SCALING"
        if total_ready > 0:
            return scaling_status, "ACTIVE"
        return scaling_status, "IDLE"

    def _ordered_pool_states(
        self, pool_ids: Sequence[str]
    ) -> dict[str, InstancePoolState]:
        """Return cached InstancePoolState entries ordered by ``pool_ids`` priority."""
        ordered: dict[str, InstancePoolState] = {}
        for pid in pool_ids:
            if pid in self._cached_pool_states:
                ordered[pid] = self._cached_pool_states[pid]
        for pid, state in self._cached_pool_states.items():
            if pid not in ordered:
                ordered[pid] = state
        return ordered

    async def get_scaling_snapshot(
        self, *, refresh_ttl_seconds: float = 20.0
    ) -> ClusterScalingSnapshot:
        """Return cached burst-pool scaling, autoscaler decision, and circuit state.

        Args:
            refresh_ttl_seconds: Low-frequency CSP pool-state refresh TTL in seconds
                when ``desired_nodes > 0`` or ``pending_slices > 0``.

        Returns:
            Populated ``ClusterScalingSnapshot`` instance.

        Notes/Architectural Intent:
            Serves 2s dashboard polling from in-memory reconciliation state and
            rate-limits CSP ``get_pool_state`` probes to ``refresh_ttl_seconds``.
        """
        pool_ids = self._effective_pool_ids()
        readiness = self.get_capacity_readiness()
        pending = int(str(readiness["pending_slices"]))
        primary_id = self._pool_id or (pool_ids[0] if pool_ids else None)
        pool_states = self._ordered_pool_states(pool_ids)
        cached_state = pool_states.get(primary_id) if primary_id else None
        any_desired = any(s.desired_nodes > 0 for s in pool_states.values())
        missing_pool_state = any(
            pid not in self._cached_pool_states for pid in pool_ids
        )
        now_ts = time.time()
        needs_refresh = (
            self.has_autoscaler
            and (any_desired or pending > 0 or missing_pool_state)
            and (now_ts - self._scaling_snapshot_refreshed_at >= refresh_ttl_seconds)
        )
        if needs_refresh:
            await self._refresh_cached_pool_states(pool_ids)
            pool_states = self._ordered_pool_states(pool_ids)
            cached_state = pool_states.get(primary_id) if primary_id else None

        scale_up_started, grace_seconds, recommended_max = (
            self._resolve_scale_up_and_cap(pool_ids, cached_state, pool_states)
        )
        elapsed = (
            round(max(0.0, now_ts - scale_up_started), 1)
            if scale_up_started is not None
            else None
        )
        raw_circuit = readiness.get("pool_circuit")
        pool_circuit = dict(raw_circuit) if isinstance(raw_circuit, dict) else {}
        circuit_state = str(pool_circuit.get("state", "CLOSED")).upper()
        scaling_status, csp_state = self._resolve_scaling_labels(
            circuit_state,
            scale_up_started,
            elapsed,
            grace_seconds,
            cached_state,
            pool_states,
        )
        raw_reason = readiness.get("intake_pause_reason")
        raw_circuits = readiness.get("pool_circuits")
        pool_circuits = dict(raw_circuits) if isinstance(raw_circuits, dict) else {}
        raw_strategy = readiness.get("budget_strategy")

        return ClusterScalingSnapshot(
            accepting_jobs=bool(readiness.get("accepting_jobs", True)),
            intake_pause_reason=str(raw_reason) if raw_reason is not None else None,
            pool_id=primary_id,
            pool_ids=pool_ids,
            pool_state=cached_state,
            pool_states=pool_states,
            pool_decisions=dict(self._last_pool_decisions),
            csp_lifecycle_state=csp_state,
            scale_up_started_at=scale_up_started,
            scale_up_elapsed_seconds=elapsed,
            scale_up_grace_seconds=grace_seconds,
            scaling_status=scaling_status,
            last_decision=self._last_autoscaler_decision,
            last_decision_at=self._last_autoscaler_decision_at,
            pool_circuit=pool_circuit,
            pool_circuits=pool_circuits,
            budget_strategy=str(raw_strategy) if raw_strategy is not None else None,
            recommended_max_nodes=recommended_max,
            pending_slices=pending,
            active_leases=int(str(readiness["active_leases"])),
            active_workers=int(str(readiness["active_workers"])),
        )

    async def _run_reconcile_once(self) -> None:
        """Execute a single autoscaler reconciliation pass for pending slices and leases."""
        pool_ids = self._effective_pool_ids()
        if self._autoscaler is None or not pool_ids:
            return
        try:
            pending = len(self._pending_tasks)
            active = len(self._active_leases)
            reconcile_priority = getattr(
                self._autoscaler, "reconcile_priority_pools", None
            )
            if len(pool_ids) > 1 and callable(reconcile_priority):
                decisions = await reconcile_priority(
                    pool_ids=pool_ids,
                    pending_jobs=pending,
                    running_jobs=active,
                )
                if isinstance(decisions, list):
                    for decision in decisions:
                        self._log_autoscaler_decision(decision, pending, active)
                        if isinstance(decision, AutoscalerDecision) and (
                            decision.action != "NOOP"
                            or decision.pool_id not in self._last_pool_decisions
                        ):
                            self._last_pool_decisions[decision.pool_id] = decision
                        if (
                            getattr(decision, "action", "NOOP") != "NOOP"
                            or self._last_autoscaler_decision is None
                        ):
                            self._record_last_decision(decision)
                await self._refresh_cached_pool_states(pool_ids)
                return

            primary_id = pool_ids[0]
            reconcile_pool = getattr(self._autoscaler, "reconcile_pool", None)
            if callable(reconcile_pool):
                decision = await reconcile_pool(
                    pool_id=primary_id,
                    pending_jobs=pending,
                    running_jobs=active,
                )
                self._log_autoscaler_decision(decision, pending, active)
                self._record_last_decision(decision)
            await self._refresh_cached_pool_states(pool_ids)
        except Exception as err:
            if self._logger is not None:
                self._logger.error(
                    f"Autoscaler reconciliation failed for pool {self._pool_id}",
                    extra={"pool_id": self._pool_id, "pool_ids": pool_ids},
                    exc=err,
                )
