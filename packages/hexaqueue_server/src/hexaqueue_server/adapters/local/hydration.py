"""Standalone in-process scheduler controller adapter.

Notes/Architectural Intent:
    Orchestrates job queues, DAG dependency resolution, and state roll-up
    in-process without requiring external database or cluster daemon overhead.
"""

import contextlib
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from hexaqueue_core.domain.config import CspProvider, ExecutionMode
from hexaqueue_core.domain.cqrs import ClusterStatsReport
from hexaqueue_core.domain.dag import JobDagEngine, TriggerCondition
from hexaqueue_core.domain.exceptions import (
    FreeTierLimitExceededError,
    HexaqueueError,
)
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
)
from hexaqueue_core.domain.notification import (
    NotificationTrigger,
)
from hexaqueue_core.domain.run import RunSpec
from hexaqueue_server.adapters.local.state import _LocalControllerBase
from hexaqueue_server.domain.models import RunStatusReport, RunSubmission


def _resolve_run_owner(run_spec: Any) -> str:
    """Resolve run owner from RunSpec.owner or legacy `owner:` tag."""
    if getattr(run_spec, "owner", "default") != "default":
        return str(run_spec.owner)
    for tag in getattr(run_spec, "tags", ()):
        if tag.startswith("owner:"):
            return str(tag.split(":", 1)[1])
    return "default"


class _HydrationAndRunsMixin(_LocalControllerBase):
    """Storage hydration, run submission, budget settlement, and run/job queries."""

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
                            owner=run.owner or "default",
                            tags=list(run.tags),
                            notifications=list(run.notifications),
                            fail_fast=run.fail_fast,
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

            for run_id, submission in self._runs.items():
                run_jobs = [self._jobs[j.id] for j in submission.jobs]
                r_state = compute_run_state([j.state for j in run_jobs])
                if r_state in (RunState.DONE, RunState.BLOCKED):
                    r_outcomes = [j.outcome for j in run_jobs if j.outcome is not None]
                    r_outcome = compute_run_outcome(r_outcomes)
                    self._notified_terminal_runs[run_id] = (
                        r_state.value,
                        r_outcome.value if r_outcome is not None else None,
                    )

            self._suppress_terminal_notifications = True
            try:
                await self._reconcile_orphaned_jobs_unlocked()
            finally:
                self._suppress_terminal_notifications = False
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
                merged_run_spec = existing_sub.run_spec
                if (
                    submission.run_spec.fail_fast
                    and not existing_sub.run_spec.fail_fast
                ):
                    merged_run_spec = existing_sub.run_spec.model_copy(
                        update={"fail_fast": True}
                    )
                merged_sub = existing_sub.model_copy(
                    update={
                        "run_spec": merged_run_spec,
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
            submitted_run_spec = submission.run_spec.model_copy(
                update={"jobs": [self._jobs[j.id] for j in submission.jobs]}
            )
            await self._dispatcher.async_dispatch_run_event(
                submitted_run_spec, NotificationTrigger.SUBMITTED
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
            fail_fast=submission.run_spec.fail_fast,
            free_tier_active=free_tier_active,
            name=submission.run_spec.name,
            notifications=list(submission.run_spec.notifications),
            outcome=run_outcome,
            owner=resolved_owner,
            pending_jobs=pending,
            run_id=run_id,
            running_jobs=running,
            state=run_state,
            tags=list(submission.run_spec.tags),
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

    async def get_queue_stats(self) -> ClusterStatsReport:
        """Compute aggregate cluster queue statistics without copying job lists.

        Returns:
            Aggregated ``ClusterStatsReport`` using storage ``get_job_counts()``
            when available prior to full hydration, or fast in-memory aggregation.
        """
        get_counts = getattr(self._storage, "get_job_counts", None)
        if not self._hydrated and callable(get_counts):
            counts = await get_counts()
            total_runs = int(counts.get("total_runs", 0))
            total_jobs = int(counts.get("total_jobs", 0))
            running = int(counts.get("running_jobs", 0))
            pending = int(counts.get("pending_jobs", 0))
            blocked = int(counts.get("blocked_jobs", 0))
            completed = int(counts.get("completed_jobs", 0))
            failed = int(counts.get("failed_jobs", 0))
            list_pulses = getattr(self, "list_node_pulses", None)
            worker_ids = (
                {p.worker_id for p in await list_pulses()}
                if callable(list_pulses)
                else set(self._nodes.keys())
            )
        else:
            await self._ensure_hydrated()
            async with self._lock:
                jobs = list(self._jobs.values())
                worker_ids = set(self._nodes.keys())
            list_pulses = getattr(self, "list_node_pulses", None)
            if callable(list_pulses):
                worker_ids.update(p.worker_id for p in await list_pulses())
            total_runs = len({j.run_id for j in jobs})
            total_jobs = len(jobs)
            running = sum(1 for j in jobs if j.state == JobState.RUNNING)
            pending = sum(
                1
                for j in jobs
                if j.state
                in (JobState.PENDING, JobState.PROVISIONING, JobState.SUBMITTED)
            )
            blocked = sum(1 for j in jobs if j.state == JobState.BLOCKED)
            completed = sum(
                1
                for j in jobs
                if j.state == JobState.DONE and j.outcome == TerminalOutcome.COMPLETED
            )
            failed = sum(
                1
                for j in jobs
                if j.state == JobState.DONE
                and j.outcome
                in (
                    TerminalOutcome.FAILED,
                    TerminalOutcome.CANCELLED,
                    TerminalOutcome.TIMED_OUT,
                    TerminalOutcome.PREEMPTED,
                )
            )

        coord = getattr(self, "_lease_coordinator", None)
        if coord is not None and hasattr(coord, "list_active_workers"):
            for reg, _, _ in coord.list_active_workers():
                worker_ids.add(reg.worker_id)

        return ClusterStatsReport(
            total_runs=total_runs,
            total_jobs=total_jobs,
            running_jobs=running,
            pending_jobs=pending,
            blocked_jobs=blocked,
            completed_jobs=completed,
            failed_jobs=failed,
            active_workers=len(worker_ids),
        )
