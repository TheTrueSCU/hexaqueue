"""Standalone in-process scheduler controller adapter.

Notes/Architectural Intent:
    Orchestrates job queues, DAG dependency resolution, and state roll-up
    in-process without requiring external database or cluster daemon overhead.
"""

import contextlib
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from hexaqueue_collateral.ports.service import CollateralServicePort
from hexaqueue_core.domain.config import CspProvider, ExecutionMode
from hexaqueue_core.domain.coordination import CrossLoopAsyncLock
from hexaqueue_core.domain.dag import JobDagEngine, TriggerCondition
from hexaqueue_core.domain.exceptions import (
    FreeTierLimitExceededError,
    HexaqueueError,
    QuotaExceededError,
)
from hexaqueue_core.domain.freetier import FreeTierGovernor
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.lifecycle import (
    JobState,
    JobStatus,
    RunOutcome,
    RunState,
    TerminalOutcome,
    compute_run_outcome,
    compute_run_state,
)
from hexaqueue_core.domain.node import (
    ComputeNodeProfile,
    NodeHealthState,
)
from hexaqueue_core.domain.notification import (
    NotificationTrigger,
    map_lifecycle_to_trigger,
)
from hexaqueue_core.domain.retry import DeadLetterRecord
from hexaqueue_core.domain.run import RunSpec
from hexaqueue_core.domain.telemetry import NodeTelemetryPulse
from hexaqueue_core.infra.notification import NotificationDispatcher
from hexaqueue_core.ports.budget import BudgetAccountingPort, CostRateModelPort
from hexaqueue_core.ports.coordination import LeaderElectionPort
from hexaqueue_core.ports.queue import JobQueuePort
from hexaqueue_monitor.ports.monitor import ClusterMonitorPort
from hexaqueue_server.domain.memento import (
    DagRewindReport,
    PlacementSimulationItem,
    PlacementSimulationReport,
    SchedulerMemento,
)
from hexaqueue_server.domain.models import RunStatusReport, RunSubmission
from hexaqueue_server.domain.placement import (
    PlacementDecision,
    WarmCachePlacementEngine,
)
from hexaqueue_server.ports.controller import SchedulerControllerPort
from hexaqueue_server.ports.storage import SchedulerStoragePort


def _resolve_run_owner(run_spec: Any) -> str:
    """Resolve run owner from RunSpec.owner or legacy `owner:` tag."""
    if getattr(run_spec, "owner", "default") != "default":
        return str(run_spec.owner)
    for tag in getattr(run_spec, "tags", ()):
        if tag.startswith("owner:"):
            return str(tag.split(":", 1)[1])
    return "default"


class LocalSchedulerControllerAdapter(SchedulerControllerPort):
    """In-process scheduler controller implementation."""

    def __init__(
        self,
        queue: JobQueuePort,
        notification_dispatcher: NotificationDispatcher | None = None,
        governor: FreeTierGovernor | None = None,
        mode: ExecutionMode = ExecutionMode.DEVELOPMENT,
        leader_election: LeaderElectionPort | None = None,
        controller_id: str = "controller-main",
        placement_engine: WarmCachePlacementEngine | None = None,
        collateral_service: CollateralServicePort | None = None,
        budget_port: BudgetAccountingPort | None = None,
        cost_model: CostRateModelPort | None = None,
        cluster_monitor: ClusterMonitorPort | None = None,
        lease_coordinator: Any = None,
        storage: SchedulerStoragePort | None = None,
    ) -> None:
        """Initialize controller with task queue and optional notification dispatcher.

        Args:
            queue: Underlying JobQueuePort implementation (e.g. InMemoryJobQueueAdapter).
            notification_dispatcher: Optional NotificationDispatcher for cluster lifecycle alerts.
            governor: Optional FreeTierGovernor for zero-cost resource clamping.
            mode: Cluster execution mode (e.g. ExecutionMode.FREE_TIER).
            leader_election: Optional LeaderElectionPort for HA active/standby leases.
            controller_id: Unique identifier of this controller instance.
            placement_engine: Optional WarmCachePlacementEngine for warm cache aware scheduling.
            collateral_service: Optional CollateralServicePort for automated collateral pinning/unpinning.
            budget_port: Optional BudgetAccountingPort for two-phase budget reservation holds.
            cost_model: Optional CostRateModelPort for translating job resource requirements to credit estimates.
            cluster_monitor: Optional ClusterMonitorPort for hardware telemetry pulses.
            lease_coordinator: Optional SliceLeaseCoordinator for unified cluster pull-leasing.
            storage: Optional SchedulerStoragePort for durable run, job, node, and telemetry persistence.

        Notes/Architectural Intent:
            When operating under Free-Tier Safety Mode (`mode == ExecutionMode.FREE_TIER`
            or when a governor is provided), any candidate job requesting non-zero GPUs,
            excessive CPUs/RAM, or non-free cloud regions is immediately clamped and
            transitioned to BLOCKED with reason 'FREE_TIER_CAPACITY_EXCEEDED'.
        """
        self._queue = queue
        self._dispatcher = notification_dispatcher or NotificationDispatcher()
        if governor is not None and mode == ExecutionMode.DEVELOPMENT:
            self._mode = ExecutionMode.FREE_TIER
        else:
            self._mode = mode
        self._governor = governor or (
            FreeTierGovernor() if self._mode == ExecutionMode.FREE_TIER else None
        )
        self._leader_election = leader_election
        self._controller_id = controller_id
        self._is_active_leader = leader_election is None
        if self._leader_election is not None:
            self._leader_election.on_elected(self._handle_leader_elected)
            self._leader_election.on_deposed(self._handle_leader_deposed)
        self._placement_engine = placement_engine or WarmCachePlacementEngine()
        self._collateral_service = collateral_service
        self._budget_port = budget_port
        self._cost_model = cost_model
        self._cluster_monitor = cluster_monitor
        self._lease_coordinator = lease_coordinator
        self._on_run_terminal: Callable[[str, str], Awaitable[Any]] | None = None
        self._storage = storage
        self._hydrated = storage is None
        self._persisted_runs: dict[str, RunStatusReport] = {}
        self._job_reservations: dict[str, str] = {}
        self._runs: dict[str, RunSubmission] = {}
        self._jobs: dict[str, JobSpec] = {}
        self._dag_engines: dict[str, JobDagEngine] = {}
        self._nodes: dict[str, ComputeNodeProfile] = {}
        self._dead_letters: list[DeadLetterRecord] = []
        self._lock = CrossLoopAsyncLock()

    def set_lease_coordinator(self, coordinator: Any) -> None:
        """Attach or update the cluster SliceLeaseCoordinator."""
        self._lease_coordinator = coordinator

    def set_run_terminal_hook(self, hook: Callable[[str, str], Awaitable[Any]]) -> None:
        """Attach an async callback invoked when a run reaches a terminal state."""
        self._on_run_terminal = hook

    @property
    def is_active_leader(self) -> bool:
        """Return whether this controller is currently in active leader mode."""
        return self._is_active_leader

    def _handle_leader_elected(self, candidate_id: str) -> None:
        """Transition controller to active leader mode when elected."""
        if candidate_id == self._controller_id:
            self._is_active_leader = True

    def _handle_leader_deposed(self, candidate_id: str) -> None:
        """Transition controller to warm-standby follower mode when deposed."""
        if candidate_id == self._controller_id:
            self._is_active_leader = False

    def has_job(self, job_id: str) -> bool:
        """Check if job_id is registered in this controller."""
        return job_id in self._jobs

    async def hydrate_from_storage(self) -> None:
        """Hydrate in-memory controller state from durable storage if configured."""
        if self._storage is None or self._hydrated:
            return
        async with self._lock:
            if self._hydrated:
                return
            runs = await self._storage.list_runs(limit=1000)
            jobs = await self._storage.list_jobs(limit=1000)
            nodes = await self._storage.list_nodes(limit=1000)

            jobs_by_run: dict[str, list[JobSpec]] = {}
            for job in jobs:
                if job.id not in self._jobs:
                    self._jobs[job.id] = job
                jobs_by_run.setdefault(job.run_id, []).append(job)

            for run in runs:
                run_id = run.id or run.run_id
                if run_id in self._runs:
                    continue
                run_jobs = jobs_by_run.get(run_id, [])
                if run_jobs:
                    self._runs[run_id] = RunSubmission(
                        run_spec=RunSpec(
                            id=run_id,
                            name=run.name or run_id,
                            created_at=run.created_at,
                        ),
                        jobs=run_jobs,
                        dependencies=run.dependencies,
                    )
                    self._dag_engines.setdefault(run_id, JobDagEngine())
                else:
                    self._persisted_runs[run_id] = run

            for node in nodes:
                if node.node_id not in self._nodes:
                    self._nodes[node.node_id] = node

            await self._reconcile_orphaned_jobs_unlocked()
            self._hydrated = True

    async def _cancel_orphaned_job_unlocked(self, job: JobSpec, reason: str) -> None:
        """Transition a single orphaned job to DONE/CANCELLED and release its holds."""
        with contextlib.suppress(Exception):
            await self._queue.remove(job.id)
        now = datetime.now(UTC)
        cancelled_job = job.model_copy(
            update={
                "status": JobStatus(
                    state=JobState.DONE,
                    outcome=TerminalOutcome.CANCELLED,
                    reason=reason,
                ),
                "completed_at": job.completed_at or now,
                "updated_at": now,
            }
        ).with_recorded_lifecycle()
        self._jobs[job.id] = cancelled_job
        for cid in job.collateral_ids:
            if self._collateral_service is not None:
                with contextlib.suppress(Exception):
                    await self._collateral_service.unpin_bundle(cid)
        await self._settle_or_release_job_budget(
            job_id=job.id,
            outcome=TerminalOutcome.CANCELLED,
            walltime_seconds=0.0,
        )

    async def _persist_affected_orphan_runs_unlocked(
        self, affected_runs: set[str]
    ) -> None:
        """Flush reconciled job and run status updates back to durable storage."""
        for run_id in affected_runs:
            if run_id in self._runs:
                await self._persist_run_unlocked(run_id)
                continue
            if self._storage is None:
                continue
            for job in self._jobs.values():
                if job.run_id == run_id:
                    await self._storage.record_job(job)

    async def _reconcile_persisted_runs_unlocked(self) -> int:
        """Transition stranded non-terminal persisted run summaries to CANCELLED."""
        reconciled = 0
        for run_id, report in list(self._persisted_runs.items()):
            if report.state == RunState.DONE:
                continue
            reconciled_report = report.model_copy(
                update={
                    "state": RunState.DONE,
                    "outcome": RunOutcome.CANCELLED,
                    "status": RunOutcome.CANCELLED.value,
                    "pending_jobs": 0,
                    "running_jobs": 0,
                    "updated_at": datetime.now(UTC),
                }
            )
            self._persisted_runs[run_id] = reconciled_report
            if self._storage is not None:
                await self._storage.record_run(reconciled_report)
            reconciled += 1
        return reconciled

    async def _reconcile_orphaned_jobs_unlocked(self) -> int:
        """Transition stranded non-terminal jobs/runs to CANCELLED after restart.

        Notes/Architectural Intent:
            Called with ``self._lock`` held during ``hydrate_from_storage()``. Any
            non-terminal persisted job lacking an active slice or lease in the in-memory
            ``SliceLeaseCoordinator`` was stranded by an ungraceful exit or restart and
            must be reconciled to ``DONE/CANCELLED`` so ghost backlog entries do not linger.
        """
        reconciled_count = 0
        affected_runs: set[str] = set()
        reason = "Orphaned by controller restart"
        has_tracked_fn = getattr(self._lease_coordinator, "has_tracked_task", None)

        for job in list(self._jobs.values()):
            if job.state == JobState.DONE:
                continue
            if callable(has_tracked_fn) and has_tracked_fn(job.id):
                continue
            await self._cancel_orphaned_job_unlocked(job, reason)
            affected_runs.add(job.run_id)
            reconciled_count += 1

        await self._persist_affected_orphan_runs_unlocked(affected_runs)
        reconciled_count += await self._reconcile_persisted_runs_unlocked()
        return reconciled_count

    async def _ensure_hydrated(self) -> None:
        """Lazily hydrate state from storage on first async controller operation."""
        if not self._hydrated and self._storage is not None:
            await self.hydrate_from_storage()

    async def _persist_job(self, job: JobSpec) -> None:
        """Write-through a job record to durable storage when configured."""
        enriched = job.with_recorded_lifecycle()
        if enriched is not job and job.id in self._jobs:
            self._jobs[job.id] = enriched
        if self._storage is not None:
            await self._storage.record_job(enriched)

    async def _persist_node(self, node: ComputeNodeProfile) -> None:
        """Write-through a compute node profile to durable storage when configured."""
        if self._storage is not None:
            await self._storage.record_node(node)

    async def _persist_run_unlocked(self, run_id: str) -> None:
        """Persist current run status report and its jobs (caller holds self._lock)."""
        if self._storage is None or run_id not in self._runs:
            return
        submission = self._runs[run_id]
        for job in submission.jobs:
            current_job = self._jobs.get(job.id)
            if current_job is not None:
                await self._storage.record_job(current_job)
        report = self._build_run_status_unlocked(run_id)
        await self._storage.record_run(report)

    async def _check_leadership(self) -> None:
        """Verify that this controller holds active leadership before mutating state.

        Raises:
            HexaqueueError: If controller is in standby mode without a valid lease.
        """
        if self._leader_election is not None:
            is_leader = await self._leader_election.is_leader(self._controller_id)
            if not is_leader:
                msg = (
                    f"Controller '{self._controller_id}' is operating in standby mode "
                    "and cannot accept mutations without holding the leader lease"
                )
                raise HexaqueueError(msg)

    async def submit_run(self, submission: RunSubmission) -> RunStatusReport:
        """Submit a DAG pipeline run for scheduling."""
        await self._check_leadership()
        await self._ensure_hydrated()
        run_id = submission.run_spec.id

        async with self._lock:
            existing_sub = self._runs.get(run_id)
            if existing_sub is not None and not run_id.startswith("github-action-"):
                msg = f"Run with ID '{run_id}' is already registered"
                raise HexaqueueError(msg)

            for job in submission.jobs:
                if job.id in self._jobs:
                    msg = f"Job ID '{job.id}' is already registered in another run"
                    raise HexaqueueError(msg)

            if existing_sub is not None:
                merged_deps = {k: list(v) for k, v in existing_sub.dependencies.items()}
                for child_id, parents in submission.dependencies.items():
                    merged_deps[child_id] = list(
                        dict.fromkeys([*merged_deps.get(child_id, []), *parents])
                    )
                merged_sub = existing_sub.model_copy(
                    update={
                        "jobs": [*existing_sub.jobs, *submission.jobs],
                        "dependencies": merged_deps,
                    }
                )
                dag = self._dag_engines[run_id]
                for child_id, parents in submission.dependencies.items():
                    for parent_id in parents:
                        dag.add_dependency(
                            child_job_id=child_id,
                            parent_job_id=parent_id,
                            condition=TriggerCondition.AFTER_OK,
                        )
                dag.validate_and_topological_sort({j.id for j in merged_sub.jobs})
                self._runs[run_id] = merged_sub
                await self._enqueue_initial_jobs(submission, dag)
                await self._persist_run_unlocked(run_id)
            else:
                # Build and validate DAG
                dag = JobDagEngine()
                for child_id, parents in submission.dependencies.items():
                    for parent_id in parents:
                        dag.add_dependency(
                            child_job_id=child_id,
                            parent_job_id=parent_id,
                            condition=TriggerCondition.AFTER_OK,
                        )

                all_job_ids = {j.id for j in submission.jobs}
                # Throws DependencyCycleError if cyclic
                dag.validate_and_topological_sort(all_job_ids)

                self._runs[run_id] = submission
                self._dag_engines[run_id] = dag

                # Register jobs and enqueue root jobs (no prerequisites)
                await self._enqueue_initial_jobs(submission, dag)
                await self._persist_run_unlocked(run_id)

        if existing_sub is None:
            await self._dispatcher.async_dispatch_run_event(
                submission.run_spec, NotificationTrigger.SUBMITTED
            )

        return await self.get_run_status(run_id)

    def _evaluate_free_tier_violations(self, jobs: Sequence[JobSpec]) -> dict[str, str]:
        """Check all candidate jobs against free-tier constraints if active."""
        if self._mode != ExecutionMode.FREE_TIER or self._governor is None:
            return {}

        violations: dict[str, str] = {}
        for job in jobs:
            reason = self._check_free_tier_violation(job)
            if reason:
                violations[job.id] = reason
        return violations

    def _check_free_tier_violation(self, job: JobSpec) -> str | None:
        """Evaluate whether an individual job violates free-tier constraints."""
        if not self._governor:
            return None
        try:
            self._governor.validate_job_resource_request(job)
            region = self._extract_job_region(job)
            self._governor.validate_region_placement(region)
        except FreeTierLimitExceededError as exc:
            return f"FREE_TIER_CAPACITY_EXCEEDED: {exc}"
        return None

    @staticmethod
    def _extract_job_region(job: JobSpec) -> str | None:
        """Extract cloud region identifier from job tags if present."""
        for tag in job.tags:
            if tag.startswith("region:"):
                return tag.split(":", 1)[1]
        return None

    @staticmethod
    def _resolve_job_tenant(job: JobSpec) -> str:
        """Resolve tenant or project account identifier for a job."""
        for tag in job.tags:
            if tag.startswith("tenant:"):
                return tag.split(":", 1)[1]
        if getattr(job, "user", "default") != "default":
            return job.user
        return job.env.get("HEXAQUEUE_TENANT", "default")

    @staticmethod
    def _resolve_job_provider(job: JobSpec) -> CspProvider:
        """Resolve CSP provider from job tags or default to LOCAL."""
        for tag in job.tags:
            if tag.startswith("provider:"):
                p_val = tag.split(":", 1)[1].upper()
                try:
                    return CspProvider(p_val)
                except ValueError:
                    pass
        return CspProvider.LOCAL

    async def _settle_or_release_job_budget(
        self,
        job_id: str,
        outcome: TerminalOutcome,
        walltime_seconds: float | None = None,
        consumed_credits: float | None = None,
    ) -> None:
        """Handle two-phase budget settlement or unspent hold release on job termination."""
        if not self._budget_port or job_id not in self._job_reservations:
            return

        res_id = self._job_reservations[job_id]
        job_spec = self._jobs.get(job_id)
        if consumed_credits is not None:
            actual_credits = consumed_credits
        elif (
            self._cost_model is not None
            and job_spec is not None
            and walltime_seconds is not None
            and walltime_seconds > 0.0
            and hasattr(self._cost_model, "calculate_actual_cost")
        ):
            provider = self._resolve_job_provider(job_spec)
            actual_credits = self._cost_model.calculate_actual_cost(
                walltime_seconds=walltime_seconds,
                cpus=job_spec.resources.cpus,
                ram_mb=job_spec.resources.ram_mb,
                gpus=job_spec.resources.gpus,
                provider=provider,
            )
        else:
            actual_credits = 0.0

        if outcome == TerminalOutcome.PREEMPTED:
            with contextlib.suppress(Exception):
                await self._budget_port.settle_segment(res_id, actual_credits)
        elif outcome == TerminalOutcome.CANCELLED:
            if (
                walltime_seconds is not None
                and walltime_seconds > 0.0
                and actual_credits > 0.0
            ):
                with contextlib.suppress(Exception):
                    await self._budget_port.settle_budget(res_id, actual_credits)
            else:
                with contextlib.suppress(Exception):
                    await self._budget_port.release_budget(res_id)
            del self._job_reservations[job_id]
        else:
            with contextlib.suppress(Exception):
                await self._budget_port.settle_budget(res_id, actual_credits)
            del self._job_reservations[job_id]

    async def _enqueue_initial_jobs(
        self,
        submission: RunSubmission,
        dag: JobDagEngine,
    ) -> None:
        """Evaluate initial readiness or free-tier clamping, enqueuing root tasks."""
        blocked_reasons = self._evaluate_free_tier_violations(submission.jobs)

        for job in submission.jobs:
            if job.id in blocked_reasons:
                self._jobs[job.id] = job.model_copy(
                    update={
                        "status": JobStatus(
                            state=JobState.BLOCKED,
                            reason=blocked_reasons[job.id],
                        ),
                        "updated_at": datetime.now(UTC),
                    }
                ).with_recorded_lifecycle()
                continue

            self._jobs[job.id] = job
            is_ready = dag.is_job_ready(job.id, {})
            if is_ready:
                pending_job = job.model_copy(
                    update={
                        "status": JobStatus(state=JobState.PENDING),
                        "updated_at": datetime.now(UTC),
                    }
                ).with_recorded_lifecycle()
                self._jobs[job.id] = pending_job
                await self._queue.enqueue(pending_job)
                if self._lease_coordinator is not None:
                    await self._lease_coordinator.enqueue_job(pending_job)

        if blocked_reasons:
            await self._advance_dependents(submission, dag)
            await self._check_and_notify_run_completion(submission)

    def _build_run_status_unlocked(self, run_id: str) -> RunStatusReport:
        """Build aggregated RunStatusReport for a run (caller holds self._lock)."""
        submission = self._runs[run_id]
        run_jobs = [self._jobs[j.id] for j in submission.jobs]

        job_states = [j.state for j in run_jobs]
        run_state = compute_run_state(job_states)

        job_outcomes = [j.outcome for j in run_jobs if j.outcome is not None]
        if run_state == RunState.DONE:
            run_outcome = compute_run_outcome(job_outcomes)
        elif run_state == RunState.BLOCKED:
            run_outcome = RunOutcome.FAILED
        else:
            run_outcome = None

        completed = sum(1 for j in run_jobs if j.outcome == TerminalOutcome.COMPLETED)
        failed = sum(
            1
            for j in run_jobs
            if j.outcome in (TerminalOutcome.FAILED, TerminalOutcome.TIMED_OUT)
            or j.state == JobState.BLOCKED
        )
        running = sum(
            1
            for j in run_jobs
            if j.state in (JobState.PROVISIONING, JobState.RUNNING, JobState.CLEANUP)
        )
        pending = sum(
            1 for j in run_jobs if j.state in (JobState.SUBMITTED, JobState.PENDING)
        )

        free_tier_active = self._mode == ExecutionMode.FREE_TIER
        burn_report = None
        if free_tier_active and self._governor is not None:
            active_jobs = [
                j
                for j in self._jobs.values()
                if j.state
                in (JobState.RUNNING, JobState.PROVISIONING, JobState.PENDING)
            ]
            burn_report = self._governor.compute_burn_meter(active_jobs)

        resolved_owner = _resolve_run_owner(submission.run_spec)

        return RunStatusReport(
            burn_report=burn_report,
            completed_jobs=completed,
            created_at=submission.run_spec.created_at,
            dependencies=dict(submission.dependencies),
            failed_jobs=failed,
            free_tier_active=free_tier_active,
            name=submission.run_spec.name,
            outcome=run_outcome,
            owner=resolved_owner,
            pending_jobs=pending,
            run_id=run_id,
            running_jobs=running,
            state=run_state,
            total_jobs=len(run_jobs),
        )

    async def list_runs(self) -> list[RunStatusReport]:
        """Retrieve status reports for all registered pipeline runs."""
        await self._ensure_hydrated()
        async with self._lock:
            reports = [self._build_run_status_unlocked(run_id) for run_id in self._runs]
            for run_id, persisted in self._persisted_runs.items():
                if run_id not in self._runs:
                    reports.append(persisted)
            reports.sort(key=lambda r: r.created_at, reverse=True)
            return reports

    async def get_run_status(self, run_id: str) -> RunStatusReport:
        """Retrieve aggregated run status."""
        await self._ensure_hydrated()
        async with self._lock:
            if run_id in self._runs:
                return self._build_run_status_unlocked(run_id)
            if run_id in self._persisted_runs:
                return self._persisted_runs[run_id]
            msg = f"Run with ID '{run_id}' not found"
            raise HexaqueueError(msg)

    async def get_job(self, job_id: str) -> JobSpec:
        """Retrieve current metadata and status for an individual job."""
        await self._ensure_hydrated()
        async with self._lock:
            if job_id not in self._jobs:
                msg = f"Job with ID '{job_id}' not found"
                raise HexaqueueError(msg)
            return self._jobs[job_id]

    async def list_jobs(self) -> list[JobSpec]:
        """Retrieve all currently registered jobs across runs."""
        await self._ensure_hydrated()
        async with self._lock:
            return list(self._jobs.values())

    async def mark_job_running(self, job_id: str, worker_id: str) -> None:
        """Transition a leased job from PENDING to RUNNING and assign worker_id.

        Args:
            job_id: Unique job identifier.
            worker_id: Worker node identifier holding the lease.
        """
        await self._ensure_hydrated()
        async with self._lock:
            current_job = self._jobs.get(job_id)
            if current_job is None or current_job.state == JobState.DONE:
                return
            await self._queue.remove(job_id)
            now = datetime.now(UTC)
            deadline_at = current_job.deadline_at
            if deadline_at is None and current_job.timeout_seconds is not None:
                deadline_at = now + timedelta(seconds=current_job.timeout_seconds)
            running_job = current_job.model_copy(
                update={
                    "assigned_worker_id": worker_id,
                    "deadline_at": deadline_at,
                    "status": JobStatus(state=JobState.RUNNING),
                    "running_at": current_job.running_at or now,
                    "updated_at": now,
                }
            ).with_recorded_lifecycle()
            self._jobs[job_id] = running_job
            await self._persist_job(running_job)
            await self._persist_run_unlocked(running_job.run_id)

    async def mark_job_pending(self, job_id: str, reason: str | None = None) -> None:
        """Transition a reclaimed job back from RUNNING to PENDING.

        Args:
            job_id: Unique job identifier.
            reason: Optional reclamation reason.
        """
        await self._ensure_hydrated()
        async with self._lock:
            current_job = self._jobs.get(job_id)
            if current_job is None or current_job.state == JobState.DONE:
                return
            now = datetime.now(UTC)
            pending_job = current_job.model_copy(
                update={
                    "assigned_worker_id": None,
                    "status": JobStatus(state=JobState.PENDING, reason=reason),
                    "updated_at": now,
                }
            ).with_recorded_lifecycle()
            self._jobs[job_id] = pending_job
            await self._queue.enqueue(pending_job)
            await self._persist_job(pending_job)
            await self._persist_run_unlocked(pending_job.run_id)

    async def update_job_outcome(
        self,
        job_id: str,
        outcome: TerminalOutcome,
        reason: str | None = None,
        walltime_seconds: float | None = None,
        consumed_credits: float | None = None,
    ) -> None:
        """Record terminal outcome and advance eligible downstream dependents."""
        await self._check_leadership()
        async with self._lock:
            if job_id not in self._jobs:
                msg = f"Job with ID '{job_id}' not found"
                raise HexaqueueError(msg)

            current_job = self._jobs[job_id]
            run_id = current_job.run_id

            # Update job to terminal state
            now = datetime.now(UTC)
            terminal_job = current_job.model_copy(
                update={
                    "status": JobStatus(
                        state=JobState.DONE,
                        outcome=outcome,
                        reason=reason,
                    ),
                    "completed_at": current_job.completed_at or now,
                    "updated_at": now,
                }
            ).with_recorded_lifecycle()
            self._jobs[job_id] = terminal_job

            # Unpin collateral bundles upon job completion
            if self._collateral_service and current_job.collateral_ids:
                for cid in current_job.collateral_ids:
                    with contextlib.suppress(Exception):
                        await self._collateral_service.unpin_bundle(cid)

            # Settle or release budget reservation
            await self._settle_or_release_job_budget(
                job_id=job_id,
                outcome=outcome,
                walltime_seconds=walltime_seconds,
                consumed_credits=consumed_credits,
            )

            # Dispatch job-level notification
            job_trigger = map_lifecycle_to_trigger(JobState.DONE, outcome)
            if job_trigger:
                await self._dispatcher.async_dispatch_job_event(
                    terminal_job,
                    job_trigger,
                    details={"reason": reason},
                )

            # Evaluate downstream dependents and check run completion
            if run_id in self._runs:
                submission = self._runs[run_id]
                dag = self._dag_engines[run_id]
                await self._advance_dependents(submission, dag)
                await self._check_and_notify_run_completion(submission)
                await self._persist_run_unlocked(run_id)
            else:
                await self._persist_job(terminal_job)

    async def _advance_dependents(
        self,
        submission: RunSubmission,
        dag: JobDagEngine,
    ) -> None:
        """Evaluate DAG readiness and advance dependent tasks."""
        outcomes: dict[str, TerminalOutcome | None] = {}
        for j in submission.jobs:
            job = self._jobs[j.id]
            if job.state == JobState.BLOCKED:
                outcomes[j.id] = TerminalOutcome.FAILED
            else:
                outcomes[j.id] = job.outcome

        changed = True
        while changed:
            changed = False
            for job_spec in submission.jobs:
                j_id = job_spec.id
                stored = self._jobs[j_id]
                if stored.state != JobState.SUBMITTED:
                    continue

                if dag.is_job_ready(j_id, outcomes):
                    ready_job = stored.model_copy(
                        update={
                            "status": JobStatus(state=JobState.PENDING),
                            "updated_at": datetime.now(UTC),
                        }
                    ).with_recorded_lifecycle()
                    self._jobs[j_id] = ready_job
                    await self._queue.enqueue(ready_job)
                    if self._lease_coordinator is not None:
                        await self._lease_coordinator.enqueue_job(ready_job)
                elif dag.is_job_blocked(j_id, outcomes):
                    blocked_job = stored.model_copy(
                        update={
                            "status": JobStatus(
                                state=JobState.BLOCKED,
                                reason="Upstream prerequisite task failed",
                            ),
                            "updated_at": datetime.now(UTC),
                        }
                    ).with_recorded_lifecycle()
                    self._jobs[j_id] = blocked_job
                    outcomes[j_id] = TerminalOutcome.FAILED
                    changed = True

    async def _check_and_notify_run_completion(
        self,
        submission: RunSubmission,
    ) -> None:
        """Check if all jobs in the run reached terminal state and dispatch run notification."""
        run_jobs = [self._jobs[j.id] for j in submission.jobs]
        run_state = compute_run_state([j.state for j in run_jobs])
        if run_state not in (RunState.DONE, RunState.BLOCKED):
            return

        job_outcomes = [j.outcome for j in run_jobs if j.outcome is not None]
        run_outcome = compute_run_outcome(job_outcomes)
        if self._on_run_terminal is not None and run_outcome is not None:
            with contextlib.suppress(Exception):
                await self._on_run_terminal(submission.run_spec.id, run_outcome.value)
        trigger = map_lifecycle_to_trigger(run_state, run_outcome)
        if trigger:
            completed_cnt = sum(
                1 for j in run_jobs if j.outcome == TerminalOutcome.COMPLETED
            )
            failed_cnt = sum(
                1
                for j in run_jobs
                if j.outcome in (TerminalOutcome.FAILED, TerminalOutcome.TIMED_OUT)
            )
            await self._dispatcher.async_dispatch_run_event(
                submission.run_spec,
                trigger,
                details={
                    "completed_jobs": completed_cnt,
                    "failed_jobs": failed_cnt,
                },
            )

    async def _cancel_single_job_unlocked(
        self, job_id: str, *, reason: str
    ) -> JobSpec | None:
        """Cancel one non-terminal job, unpin collateral, and settle budget (caller holds _lock)."""
        current = self._jobs[job_id]
        if current.state == JobState.DONE:
            return None
        await self._queue.remove(job_id)
        now = datetime.now(UTC)
        cancelled_job = current.model_copy(
            update={
                "status": JobStatus(
                    state=JobState.DONE,
                    outcome=TerminalOutcome.CANCELLED,
                    reason=reason,
                ),
                "completed_at": current.completed_at or now,
                "updated_at": now,
            }
        ).with_recorded_lifecycle()
        self._jobs[job_id] = cancelled_job
        if self._collateral_service and current.collateral_ids:
            for cid in current.collateral_ids:
                with contextlib.suppress(Exception):
                    await self._collateral_service.unpin_bundle(cid)
        await self._settle_or_release_job_budget(
            job_id=job_id,
            outcome=TerminalOutcome.CANCELLED,
            walltime_seconds=(
                0.0
                if current.state
                in (
                    JobState.PENDING,
                    JobState.PROVISIONING,
                    JobState.SUBMITTED,
                )
                else 1.0
            ),
        )
        await self._dispatcher.async_dispatch_job_event(
            cancelled_job, NotificationTrigger.CANCELLED
        )
        return cancelled_job

    async def cancel_run(self, run_id: str) -> RunStatusReport:
        """Cancel run and all active / pending jobs."""
        await self._check_leadership()
        await self._ensure_hydrated()
        async with self._lock:
            if run_id not in self._runs:
                msg = f"Run with ID '{run_id}' not found"
                raise HexaqueueError(msg)

            submission = self._runs[run_id]
            for job in submission.jobs:
                await self._cancel_single_job_unlocked(
                    job.id, reason="Run cancelled by user request"
                )

            await self._dispatcher.async_dispatch_run_event(
                submission.run_spec, NotificationTrigger.CANCELLED
            )
            await self._persist_run_unlocked(run_id)

        if self._lease_coordinator is not None:
            await self._lease_coordinator.cancel_task(run_id)

        return await self.get_run_status(run_id)

    async def cancel_group(
        self, run_id: str, group_path: Sequence[str]
    ) -> RunStatusReport:
        """Cancel all non-terminal jobs within a run matching a group_path prefix.

        Args:
            run_id: Pipeline run identifier containing the target group.
            group_path: Hierarchical group path segments from outermost to innermost.

        Returns:
            Updated RunStatusReport reflecting cancelled subtree jobs.

        Raises:
            HexaqueueError: If group_path is invalid, run is missing, or no jobs match.
        """
        raw_segments = tuple(group_path)
        if not raw_segments:
            msg = "group_path must contain at least one segment"
            raise HexaqueueError(msg)
        cleaned: list[str] = []
        for seg in raw_segments:
            stripped = str(seg).strip()
            if not stripped or stripped in (".", "..") or "/" in seg or "\\" in seg:
                msg = f"Invalid group_path segment {seg!r}"
                raise HexaqueueError(msg)
            cleaned.append(stripped)
        prefix = tuple(cleaned)

        await self._check_leadership()
        await self._ensure_hydrated()
        cancelled_ids: list[str] = []
        async with self._lock:
            if run_id not in self._runs:
                msg = f"Run with ID '{run_id}' not found"
                raise HexaqueueError(msg)

            submission = self._runs[run_id]
            matched_jobs = [
                self._jobs[j.id]
                for j in submission.jobs
                if self._jobs[j.id].group_path[: len(prefix)] == prefix
            ]
            if not matched_jobs:
                msg = (
                    f"No jobs matching group path '{'/'.join(prefix)}' "
                    f"in run '{run_id}'"
                )
                raise HexaqueueError(msg)

            reason = f"Group '{'/'.join(prefix)}' cancelled by user request"
            for mjob in matched_jobs:
                res = await self._cancel_single_job_unlocked(mjob.id, reason=reason)
                if res is not None:
                    cancelled_ids.append(mjob.id)

            dag = self._dag_engines.get(run_id)
            if dag is not None:
                await self._advance_dependents(submission, dag)
            await self._check_and_notify_run_completion(submission)
            await self._persist_run_unlocked(run_id)

        if self._lease_coordinator is not None:
            for jid in cancelled_ids:
                await self._lease_coordinator.cancel_task(jid)

        return await self.get_run_status(run_id)

    async def cancel_job(self, job_id: str, *, cascade: bool = False) -> JobSpec:
        """Cancel an individual job and optionally its transitive downstream dependents.

        Args:
            job_id: Identifier of the job to cancel.
            cascade: If True, also cancel transitive downstream DAG dependents.

        Returns:
            Updated JobSpec with CANCELLED terminal outcome.

        Raises:
            HexaqueueError: If job is not registered.
        """
        await self._check_leadership()
        await self._ensure_hydrated()
        cancelled_ids: list[str] = []
        async with self._lock:
            if job_id not in self._jobs:
                msg = f"Job with ID '{job_id}' not found"
                raise HexaqueueError(msg)

            current = self._jobs[job_id]
            submission = self._runs.get(current.run_id)
            dag = self._dag_engines.get(current.run_id)

            targets: list[tuple[str, str]] = [(job_id, "Job cancelled by user request")]
            if cascade and dag is not None:
                downstream = dag.get_downstream_dependents({job_id})
                cascade_reason = f"Cancelled via cascade from upstream job '{job_id}'"
                for dep_id in sorted(downstream):
                    if dep_id in self._jobs:
                        targets.append((dep_id, cascade_reason))

            for tid, reason in targets:
                cancelled = await self._cancel_single_job_unlocked(tid, reason=reason)
                if cancelled is not None:
                    cancelled_ids.append(tid)

            if cancelled_ids:
                if submission and dag:
                    await self._advance_dependents(submission, dag)
                    await self._check_and_notify_run_completion(submission)
                    await self._persist_run_unlocked(current.run_id)
                else:
                    await self._persist_job(self._jobs[job_id])

            result_job = self._jobs[job_id]

        if self._lease_coordinator is not None:
            for tid in cancelled_ids or [job_id]:
                await self._lease_coordinator.cancel_task(tid)

        return result_job

    async def hold_job(self, job_id: str) -> JobSpec:
        """Place an administrative hold on a pending job.

        Args:
            job_id: Identifier of the job to hold.

        Returns:
            Updated JobSpec transitioned to BLOCKED state.

        Raises:
            HexaqueueError: If job is not registered.
        """
        await self._check_leadership()
        await self._ensure_hydrated()
        async with self._lock:
            if job_id not in self._jobs:
                msg = f"Job with ID '{job_id}' not found"
                raise HexaqueueError(msg)

            current = self._jobs[job_id]
            if current.state == JobState.PENDING:
                await self._queue.remove(job_id)
                held_job = current.model_copy(
                    update={
                        "status": JobStatus(
                            state=JobState.BLOCKED,
                            reason="Administratively held",
                        ),
                        "updated_at": datetime.now(UTC),
                    }
                ).with_recorded_lifecycle()
                self._jobs[job_id] = held_job
                await self._persist_job(held_job)
                await self._persist_run_unlocked(held_job.run_id)

            return self._jobs[job_id]

    async def release_job(self, job_id: str) -> JobSpec:
        """Release an administrative hold on a blocked job and re-enqueue it.

        Args:
            job_id: Identifier of the job to release.

        Returns:
            Updated JobSpec transitioned back to PENDING state.

        Raises:
            HexaqueueError: If job is not registered.
        """
        await self._check_leadership()
        await self._ensure_hydrated()
        async with self._lock:
            if job_id not in self._jobs:
                msg = f"Job with ID '{job_id}' not found"
                raise HexaqueueError(msg)

            current = self._jobs[job_id]
            if (
                current.state == JobState.BLOCKED
                and current.status.reason == "Administratively held"
            ):
                released_job = current.model_copy(
                    update={
                        "status": JobStatus(
                            state=JobState.PENDING,
                            reason=None,
                        ),
                        "updated_at": datetime.now(UTC),
                    }
                ).with_recorded_lifecycle()
                self._jobs[job_id] = released_job
                await self._queue.enqueue(released_job)
                await self._persist_job(released_job)
                await self._persist_run_unlocked(released_job.run_id)

            return self._jobs[job_id]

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


__all__ = [
    "LocalSchedulerControllerAdapter",
]
