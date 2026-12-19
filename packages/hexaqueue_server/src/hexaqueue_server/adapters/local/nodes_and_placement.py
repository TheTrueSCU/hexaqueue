"""Standalone in-process scheduler controller adapter.

Notes/Architectural Intent:
    Orchestrates job queues, DAG dependency resolution, and state roll-up
    in-process without requiring external database or cluster daemon overhead.
"""

import contextlib
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from hexaqueue_core.domain.exceptions import (
    HexaqueueError,
    QuotaExceededError,
)
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.lifecycle import (
    JobState,
    JobStatus,
    TerminalOutcome,
)
from hexaqueue_core.domain.node import (
    ComputeNodeProfile,
    NodeHealthState,
)
from hexaqueue_core.domain.retry import DeadLetterRecord
from hexaqueue_core.domain.telemetry import NodeTelemetryPulse
from hexaqueue_server.domain.memento import (
    DagRewindReport,
    PlacementSimulationItem,
    PlacementSimulationReport,
    SchedulerMemento,
)
from hexaqueue_server.domain.placement import (
    PlacementDecision,
)


class _NodesAndPlacementMixin:
    """Node registration, heartbeat recovery, placement, memento, and rewind."""

    if TYPE_CHECKING:
        _storage: Any
        _hydrated: bool
        _lock: Any
        _jobs: dict[str, Any]
        _runs: dict[str, Any]
        _dag_engines: dict[str, Any]
        _persisted_runs: dict[str, Any]
        _nodes: dict[str, Any]
        _queue: Any
        _governor: Any
        _budget_port: Any
        _collateral_service: Any
        _notification_dispatcher: Any
        _run_terminal_hook: Any
        _lease_coordinator: Any
        _dead_letters: list[Any]
        _placement_engine: Any
        _node_timeout_seconds: float
        _free_tier_enforced: bool
        _active_leader: bool

        def __getattr__(self, name: str) -> Any:
            raise NotImplementedError

    async def register_node(self, profile: ComputeNodeProfile) -> None:
        """Register a compute worker node with the central controller.

        Args:
            profile: Initial compute node profile and resource capacity.
        """
        await self._check_leadership()
        async with self._lock:
            self._nodes[profile.node_id] = profile
            await self._persist_node(profile)

    async def heartbeat_node(
        self,
        worker_id: str,
        active_job_ids: list[str] | None = None,
        cached_collateral_hashes: list[str] | None = None,
        pulse: NodeTelemetryPulse | None = None,
    ) -> ComputeNodeProfile:
        """Record a heartbeat pulse from a compute worker node.

        Args:
            worker_id: Unique worker node identifier.
            active_job_ids: Optional list of in-flight job IDs on the worker.
            cached_collateral_hashes: Optional list of CAS hashes present in node's local disk cache.
            pulse: Optional telemetry pulse emitted by the worker node.

        Returns:
            Updated ComputeNodeProfile instance.

        Raises:
            HexaqueueError: If worker_id is not registered.
        """
        await self._check_leadership()
        async with self._lock:
            if worker_id not in self._nodes:
                msg = f"Worker node '{worker_id}' is not registered"
                raise HexaqueueError(msg)

            current = self._nodes[worker_id]
            updated = current.touch_heartbeat()
            if active_job_ids is not None:
                updated = updated.model_copy(
                    update={"active_job_ids": frozenset(active_job_ids)}
                )
            if cached_collateral_hashes:
                updated = updated.model_copy(
                    update={
                        "cached_collateral_hashes": updated.cached_collateral_hashes
                        | set(cached_collateral_hashes)
                    }
                )
            self._nodes[worker_id] = updated
            await self._persist_node(updated)

            active_pulse = pulse or NodeTelemetryPulse(
                active_jobs=len(active_job_ids or []),
                cpu_utilization_pct=0.0,
                memory_total_mb=8192,
                memory_used_mb=1024,
                scratch_total_mb=10000,
                scratch_used_mb=100,
                worker_id=worker_id,
            )
            if self._storage is not None:
                await self._storage.record_telemetry_pulse(active_pulse)

            if self._cluster_monitor is not None:
                await self._cluster_monitor.record_pulse(active_pulse)

            return updated

    async def list_nodes(self) -> list[ComputeNodeProfile]:
        """Retrieve all currently registered compute worker nodes.

        Returns:
            List of ComputeNodeProfile instances.
        """
        await self._ensure_hydrated()
        async with self._lock:
            return list(self._nodes.values())

    async def evaluate_node_failures(
        self,
        timeout_unhealthy_seconds: float = 15.0,
        timeout_dead_seconds: float = 30.0,
    ) -> list[ComputeNodeProfile]:
        """Audit heartbeat recency, mark degraded nodes, and evict/recover jobs from dead nodes.

        Args:
            timeout_unhealthy_seconds: Missed pulse threshold before marking UNHEALTHY.
            timeout_dead_seconds: Missed pulse threshold before marking DEAD and evicting.

        Returns:
            List of newly declared DEAD or DRAINED ComputeNodeProfile instances.
        """
        await self._check_leadership()
        async with self._lock:
            now = datetime.now(UTC)
            dead_nodes: list[ComputeNodeProfile] = []
            for node_id, profile in list(self._nodes.items()):
                elapsed = (now - profile.last_heartbeat_at).total_seconds()
                if (
                    elapsed > timeout_dead_seconds
                    and profile.health_state != NodeHealthState.DEAD
                    and profile.health_state != NodeHealthState.DRAINED
                ):
                    dead_profile = profile.mark_dead()
                    self._nodes[node_id] = dead_profile
                    await self._recover_dead_node_jobs(
                        node_id, elapsed, timeout_dead_seconds, now
                    )
                    drained_profile = dead_profile.mark_drained()
                    self._nodes[node_id] = drained_profile
                    dead_nodes.append(drained_profile)
                elif (
                    elapsed > timeout_unhealthy_seconds
                    and profile.health_state == NodeHealthState.HEALTHY
                ):
                    self._nodes[node_id] = profile.mark_unhealthy()

            return dead_nodes

    async def _recover_dead_node_jobs(
        self,
        node_id: str,
        elapsed: float,
        timeout_dead_seconds: float,
        now: datetime,
    ) -> None:
        """Evict and automatically retry or dead-letter in-flight jobs on a dead worker."""
        in_flight = [
            j
            for j in self._jobs.values()
            if j.assigned_worker_id == node_id
            and j.state in (JobState.PROVISIONING, JobState.RUNNING, JobState.PENDING)
        ]
        for job in in_flight:
            if job.retry_count < job.retry_policy.max_retries:
                new_retry = job.retry_count + 1
                requeue_reason = (
                    f"RETRY_AUTO: Worker {node_id} died, attempt "
                    f"{new_retry}/{job.retry_policy.max_retries}"
                )
                requeued_job = job.model_copy(
                    update={
                        "assigned_worker_id": None,
                        "retry_count": new_retry,
                        "status": JobStatus(
                            reason=requeue_reason,
                            state=JobState.PENDING,
                        ),
                        "updated_at": datetime.now(UTC),
                    }
                ).with_recorded_lifecycle()
                self._jobs[job.id] = requeued_job
                await self._queue.enqueue(requeued_job)
            else:
                dlq_record = DeadLetterRecord(
                    diagnostics={
                        "elapsed_seconds": f"{elapsed:.1f}",
                        "worker_id": node_id,
                    },
                    failure_reason=(
                        f"Worker {node_id} heartbeat timeout exceeded "
                        f"({elapsed:.1f}s > {timeout_dead_seconds}s). Max retries exhausted."
                    ),
                    job_id=job.id,
                    last_worker_id=node_id,
                    retry_count=job.retry_count,
                    run_id=job.run_id,
                    timestamp=now,
                )
                self._dead_letters.append(dlq_record)
                now = datetime.now(UTC)
                failed_job = job.model_copy(
                    update={
                        "assigned_worker_id": None,
                        "status": JobStatus(
                            outcome=TerminalOutcome.FAILED,
                            reason="MAX_RETRIES_EXCEEDED_NODE_DEATH",
                            state=JobState.DONE,
                        ),
                        "completed_at": job.completed_at or now,
                        "updated_at": now,
                    }
                ).with_recorded_lifecycle()
                self._jobs[job.id] = failed_job
                if self._collateral_service and job.collateral_ids:
                    for cid in job.collateral_ids:
                        with contextlib.suppress(Exception):
                            await self._collateral_service.unpin_bundle(cid)
                if job.run_id in self._runs:
                    submission = self._runs[job.run_id]
                    dag = self._dag_engines[job.run_id]
                    await self._advance_dependents(submission, dag)
                    await self._check_and_notify_run_completion(submission)

    async def list_dead_letters(self, limit: int = 50) -> list[DeadLetterRecord]:
        """Retrieve preserved dead-lettered job failure records.

        Args:
            limit: Maximum count of dead-letter records to return.

        Returns:
            List of DeadLetterRecord entries.
        """
        async with self._lock:
            return list(self._dead_letters[-limit:])

    async def _ensure_budget_reservation(
        self, job: JobSpec
    ) -> PlacementDecision | None:
        """Reserve pre-emptive budget hold for job, blocking job if balance is exceeded."""
        if not self._budget_port or job.id in self._job_reservations:
            return None

        if self._cost_model is not None:
            provider = self._resolve_job_provider(job)
            est_credits = self._cost_model.calculate_estimated_cost(
                job.resources, provider=provider
            )
        else:
            est_credits = 10.0

        tenant_id = self._resolve_job_tenant(job)
        try:
            res_id = await self._budget_port.reserve_budget(
                tenant_id=tenant_id,
                job_id=job.id,
                estimated_credits=est_credits,
            )
            self._job_reservations[job.id] = res_id
            return None
        except QuotaExceededError:
            blocked_job = job.model_copy(
                update={
                    "status": JobStatus(
                        state=JobState.BLOCKED,
                        reason="BUDGET_EXHAUSTED",
                    ),
                    "updated_at": datetime.now(UTC),
                }
            ).with_recorded_lifecycle()
            self._jobs[job.id] = blocked_job
            return PlacementDecision(
                reason="BUDGET_EXHAUSTED",
                selected_node_id=None,
            )

    async def _resolve_collateral_hashes(
        self,
        job: JobSpec,
        collateral_hash_map: dict[str, str] | None,
    ) -> dict[str, str]:
        """Resolve collateral hashes for a job's dependencies."""
        resolved = dict(collateral_hash_map) if collateral_hash_map is not None else {}
        if not self._collateral_service or not job.collateral_ids:
            return resolved

        for cid in job.collateral_ids:
            if cid not in resolved:
                with contextlib.suppress(Exception):
                    bundle = await self._collateral_service.get_bundle(cid)
                    if bundle and bundle.sha256_checksum:
                        resolved[cid] = bundle.sha256_checksum
        return resolved

    async def _apply_placement_assignment(
        self,
        job: JobSpec,
        assigned_node_id: str,
    ) -> None:
        """Bind scheduled job to worker node and pin associated collateral bundles."""
        updated_job = job.model_copy(
            update={
                "assigned_worker_id": assigned_node_id,
                "status": JobStatus(state=JobState.PROVISIONING),
                "updated_at": datetime.now(UTC),
            }
        ).with_recorded_lifecycle()
        self._jobs[job.id] = updated_job

        if self._collateral_service and job.collateral_ids:
            for cid in job.collateral_ids:
                with contextlib.suppress(Exception):
                    await self._collateral_service.pin_bundle(cid)

        if assigned_node_id in self._nodes:
            node = self._nodes[assigned_node_id]
            self._nodes[assigned_node_id] = node.model_copy(
                update={"active_job_ids": node.active_job_ids | frozenset([job.id])}
            )

    async def schedule_placement(
        self,
        job_id: str,
        collateral_hash_map: dict[str, str] | None = None,
    ) -> PlacementDecision:
        """Evaluate and assign an optimal compute worker node for a pending job.

        Args:
            job_id: Unique job identifier.
            collateral_hash_map: Optional mapping of collateral IDs to CAS hashes.

        Returns:
            PlacementDecision containing selected node or auto-scaling burst recommendation.

        Raises:
            HexaqueueError: If job is not found or controller is in standby mode.
        """
        await self._check_leadership()
        async with self._lock:
            if job_id not in self._jobs:
                msg = f"Job with ID '{job_id}' not found"
                raise HexaqueueError(msg)

            job = self._jobs[job_id]
            budget_decision = await self._ensure_budget_reservation(job)
            if budget_decision is not None:
                return budget_decision

            resolved_hash_map = await self._resolve_collateral_hashes(
                job, collateral_hash_map
            )
            backlog_size = sum(
                1 for j in self._jobs.values() if j.state == JobState.PENDING
            )
            decision = self._placement_engine.evaluate_placement(
                job=job,
                nodes=list(self._nodes.values()),
                collateral_hash_map=resolved_hash_map if resolved_hash_map else None,
                backlog_size=backlog_size,
            )

            if decision.selected_node_id is not None:
                await self._apply_placement_assignment(job, decision.selected_node_id)

            return decision

    def create_memento(self) -> SchedulerMemento:
        """Capture an immutable snapshot of internal controller scheduling state.

        Returns:
            SchedulerMemento snapshot.
        """
        return SchedulerMemento(
            runs=dict(self._runs),
            jobs=dict(self._jobs),
            nodes=dict(self._nodes),
            job_reservations=dict(self._job_reservations),
            dead_letters=list(self._dead_letters),
            created_at=datetime.now(UTC),
        )

    def restore_memento(self, memento: SchedulerMemento) -> None:
        """Restore controller state from a captured SchedulerMemento.

        Args:
            memento: Snapshot previously returned by create_memento.
        """
        self._runs = dict(memento.runs)
        self._jobs = dict(memento.jobs)
        self._nodes = dict(memento.nodes)
        self._job_reservations = dict(memento.job_reservations)
        self._dead_letters = list(memento.dead_letters)

    async def simulate_placement(
        self,
        candidate_jobs: Sequence[JobSpec],
        collateral_hash_map: dict[str, str] | None = None,
    ) -> PlacementSimulationReport:
        """Simulate speculative placement for candidate jobs without mutating cluster state.

        Args:
            candidate_jobs: List of JobSpec instances to simulate.
            collateral_hash_map: Optional collateral hash mapping.

        Returns:
            PlacementSimulationReport containing hypothetical placement and preemption outcomes.
        """
        await self._check_leadership()
        async with self._lock:
            memento = self.create_memento()
            try:
                simulation_items: list[PlacementSimulationItem] = []
                burst_count = 0
                all_schedulable = True

                sim_nodes = {
                    nid: profile.model_copy() for nid, profile in self._nodes.items()
                }

                for job in candidate_jobs:
                    resolved_hash_map = await self._resolve_collateral_hashes(
                        job, collateral_hash_map
                    )
                    decision = self._placement_engine.evaluate_placement(
                        job=job,
                        nodes=list(sim_nodes.values()),
                        collateral_hash_map=resolved_hash_map
                        if resolved_hash_map
                        else None,
                        backlog_size=len(candidate_jobs),
                    )
                    if decision.should_burst_ephemeral:
                        burst_count += 1

                    if decision.selected_node_id is not None:
                        target_node = sim_nodes[decision.selected_node_id]
                        new_active = set(target_node.active_job_ids)
                        new_active.add(job.id)
                        sim_nodes[decision.selected_node_id] = target_node.model_copy(
                            update={"active_job_ids": frozenset(new_active)}
                        )
                        simulation_items.append(
                            PlacementSimulationItem(
                                job_id=job.id,
                                decision=decision,
                                would_preempt=[],
                                estimated_wait_seconds=0.0,
                            )
                        )
                    else:
                        all_schedulable = False
                        simulation_items.append(
                            PlacementSimulationItem(
                                job_id=job.id,
                                decision=decision,
                                would_preempt=[],
                                estimated_wait_seconds=15.0,
                            )
                        )

                return PlacementSimulationReport(
                    items=simulation_items,
                    all_schedulable=all_schedulable,
                    required_ephemeral_bursts=burst_count,
                    simulated_at=datetime.now(UTC),
                )
            finally:
                self.restore_memento(memento)

    async def rewind_run(
        self,
        run_id: str,
        target_job_ids: Sequence[str],
    ) -> DagRewindReport:
        """Rewind specified jobs and their downstream dependents, re-enqueuing ready tasks.

        Args:
            run_id: Pipeline run identifier.
            target_job_ids: Seed job IDs to reset and restart.

        Returns:
            DagRewindReport summarizing reset, re-enqueued, and unaffected tasks.

        Raises:
            HexaqueueError: If run is not found or controller is in standby mode.
        """
        await self._check_leadership()
        async with self._lock:
            if run_id not in self._runs:
                msg = f"Run with ID '{run_id}' not found"
                raise HexaqueueError(msg)

            submission = self._runs[run_id]
            dag_engine = self._dag_engines.get(run_id)
            if dag_engine is None:
                msg = f"DAG engine not found for run '{run_id}'"
                raise HexaqueueError(msg)

            if not target_job_ids:
                failed_ids = {
                    j.id
                    for j in submission.jobs
                    if self._jobs[j.id].status.outcome
                    in (TerminalOutcome.FAILED, TerminalOutcome.TIMED_OUT)
                }
                target_set = (
                    failed_ids if failed_ids else {j.id for j in submission.jobs}
                )
            else:
                target_set = set(target_job_ids)

            downstream = dag_engine.get_downstream_dependents(target_set)
            affected_ids = target_set | downstream

            rewound_jobs: list[str] = []
            re_enqueued_jobs: list[str] = []
            unaffected_jobs: list[str] = []

            for job in submission.jobs:
                if job.id in affected_ids:
                    rewound_jobs.append(job.id)
                    current_job = self._jobs[job.id]
                    updated_status = current_job.status.model_copy(
                        update={
                            "state": JobState.PENDING,
                            "outcome": None,
                            "completed_at": None,
                            "reason": "DAG Rewind",
                        }
                    )
                    updated_job = current_job.model_copy(
                        update={
                            "status": updated_status,
                            "running_at": None,
                            "completed_at": None,
                            "updated_at": datetime.now(UTC),
                            "assigned_worker_id": None,
                        }
                    )
                    self._jobs[job.id] = updated_job
                else:
                    unaffected_jobs.append(job.id)

            parent_outcomes = {
                j_id: (
                    self._jobs[j_id].status.outcome
                    if self._jobs[j_id].status.state == JobState.DONE
                    else None
                )
                for j_id in self._jobs
            }

            for job_id in rewound_jobs:
                if dag_engine.is_job_ready(job_id, parent_outcomes):
                    job_to_run = self._jobs[job_id]
                    await self._queue.enqueue(job_to_run)
                    re_enqueued_jobs.append(job_id)

            return DagRewindReport(
                run_id=run_id,
                rewound_job_ids=sorted(rewound_jobs),
                re_enqueued_job_ids=sorted(re_enqueued_jobs),
                unaffected_job_ids=sorted(unaffected_jobs),
            )
