"""Standalone in-process scheduler controller adapter.

Notes/Architectural Intent:
    Orchestrates job queues, DAG dependency resolution, and state roll-up
    in-process without requiring external database or cluster daemon overhead.
"""

import contextlib
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from hexaqueue_core.domain.dag import JobDagEngine
from hexaqueue_core.domain.exceptions import (
    HexaqueueError,
)
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.lifecycle import (
    JobState,
    JobStatus,
    RunState,
    TerminalOutcome,
    compute_run_outcome,
    compute_run_state,
)
from hexaqueue_core.domain.notification import (
    NotificationTrigger,
    map_lifecycle_to_trigger,
)
from hexaqueue_server.adapters.local.state import _LocalControllerBase
from hexaqueue_server.domain.models import RunStatusReport, RunSubmission


class _JobLifecycleMixin(_LocalControllerBase):
    """Job state transitions, dependency advancement, cancel, hold, and release."""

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
        fail_fast_run_id: str | None = None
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

            # Evaluate downstream dependents, fail-fast cancellation, and check run completion
            if run_id in self._runs:
                submission = self._runs[run_id]
                dag = self._dag_engines[run_id]
                if submission.run_spec.fail_fast and outcome in (
                    TerminalOutcome.FAILED,
                    TerminalOutcome.TIMED_OUT,
                ):
                    await self._fail_fast_cancel_run_unlocked(
                        submission, trigger_job_id=job_id
                    )
                    fail_fast_run_id = run_id
                else:
                    await self._advance_dependents(submission, dag)
                await self._check_and_notify_run_completion(submission)
                await self._persist_run_unlocked(run_id)
            else:
                await self._persist_job(terminal_job)

        if fail_fast_run_id is not None and self._lease_coordinator is not None:
            await self._lease_coordinator.cancel_task(fail_fast_run_id)

    async def _fail_fast_cancel_run_unlocked(
        self,
        submission: RunSubmission,
        *,
        trigger_job_id: str,
    ) -> None:
        """Cancel all remaining non-terminal jobs in a fail-fast run (caller holds _lock)."""
        reason = f"Cancelled due to fail-fast after job '{trigger_job_id}' failed"
        for job in submission.jobs:
            await self._cancel_single_job_unlocked(job.id, reason=reason)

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

    @staticmethod
    def _latest_attempt_jobs(run_jobs: list[JobSpec]) -> list[JobSpec]:
        """Collapse retried job records to the latest attempt per logical job."""
        import re

        attempt_re = re.compile(r"-(?:attempt|retry)-(\d+)$")
        latest: dict[
            tuple[str, str, tuple[str, ...]], tuple[tuple[int, int, float], JobSpec]
        ] = {}
        for job in run_jobs:
            match = attempt_re.search(job.id)
            canonical_id = job.id[: match.start()] if match else job.id
            suffix_attempt = int(match.group(1)) if match else 0
            explicit_attempt = int(getattr(job, "attempt_number", 1) or 1)
            attempt_num = max(explicit_attempt, suffix_attempt)
            key = (canonical_id, job.name, tuple(getattr(job, "group_path", ()) or ()))
            rank = (
                attempt_num,
                int(getattr(job, "retry_count", 0) or 0),
                job.updated_at.timestamp() if job.updated_at else 0.0,
            )
            existing = latest.get(key)
            if existing is None or rank >= existing[0]:
                latest[key] = (rank, job)
        return [entry[1] for entry in latest.values()]

    async def _check_and_notify_run_completion(
        self,
        submission: RunSubmission,
    ) -> None:
        """Check if all jobs in the run reached terminal state and dispatch run notification."""
        run_jobs = [self._jobs[j.id] for j in submission.jobs]
        effective_jobs = self._latest_attempt_jobs(run_jobs)
        run_state = compute_run_state([j.state for j in effective_jobs])
        if run_state not in (RunState.DONE, RunState.BLOCKED):
            return

        job_outcomes = [j.outcome for j in effective_jobs if j.outcome is not None]
        run_outcome = compute_run_outcome(job_outcomes)
        outcome_val = run_outcome.value if run_outcome is not None else None
        terminal_key = (run_state.value, outcome_val)
        run_id = submission.run_spec.id
        if self._suppress_terminal_notifications:
            self._notified_terminal_runs[run_id] = terminal_key
            return
        if self._notified_terminal_runs.get(run_id) == terminal_key:
            return
        self._notified_terminal_runs[run_id] = terminal_key
        if self._on_run_terminal is not None and run_outcome is not None:
            with contextlib.suppress(Exception):
                await self._on_run_terminal(run_id, run_outcome.value)
        trigger = map_lifecycle_to_trigger(run_state, run_outcome)
        if trigger:
            completed_cnt = sum(
                1 for j in effective_jobs if j.outcome == TerminalOutcome.COMPLETED
            )
            failed_cnt = sum(
                1
                for j in effective_jobs
                if j.outcome in (TerminalOutcome.FAILED, TerminalOutcome.TIMED_OUT)
            )
            effective_run_spec = submission.run_spec.model_copy(
                update={"jobs": effective_jobs}
            )
            details: dict[str, object] = {
                "total_jobs": len(effective_jobs),
                "completed_jobs": completed_cnt,
                "failed_jobs": failed_cnt,
                "run_state": run_state.value,
                "run_outcome": outcome_val,
            }
            await self._dispatcher.async_dispatch_run_event(
                effective_run_spec,
                trigger,
                details=details,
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

            cancelled_run_spec = submission.run_spec.model_copy(
                update={"jobs": [self._jobs[j.id] for j in submission.jobs]}
            )
            await self._dispatcher.async_dispatch_run_event(
                cancelled_run_spec, NotificationTrigger.CANCELLED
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

    async def _reset_job_for_rerun_unlocked(
        self,
        job: JobSpec,
        *,
        state: JobState,
        reason: str,
        increment_retry: bool = True,
    ) -> JobSpec:
        """Clone job spec with reset execution state and re-pinned collateral."""
        updated = job.model_copy(
            update={
                "status": JobStatus(
                    state=state,
                    outcome=None,
                    reason=reason,
                ),
                "attempt_number": job.attempt_number + (1 if increment_retry else 0),
                "retry_count": job.retry_count + (1 if increment_retry else 0),
                "running_at": None,
                "completed_at": None,
                "assigned_worker_id": None,
                "updated_at": datetime.now(UTC),
            }
        ).with_recorded_lifecycle()
        self._jobs[job.id] = updated
        if self._collateral_service and updated.collateral_ids:
            for cid in updated.collateral_ids:
                with contextlib.suppress(Exception):
                    await self._collateral_service.pin_bundle(cid)
        return updated

    async def rerun_job(self, job_id: str) -> JobSpec:
        """Re-enqueue an individual terminal or blocked job.

        Args:
            job_id: Identifier of the job to rerun.

        Returns:
            Updated JobSpec reset to PENDING with incremented ``retry_count``.

        Raises:
            HexaqueueError: If job is not found or is currently active/non-terminal.
        """
        await self._check_leadership()
        await self._ensure_hydrated()
        run_id: str | None = None
        async with self._lock:
            if job_id not in self._jobs:
                msg = f"Job with ID '{job_id}' not found"
                raise HexaqueueError(msg)

            current = self._jobs[job_id]
            if current.state not in (JobState.DONE, JobState.BLOCKED):
                msg = (
                    f"Job '{job_id}' is in non-terminal state '{current.state}' "
                    "and cannot be rerun"
                )
                raise HexaqueueError(msg)

            rerun = await self._reset_job_for_rerun_unlocked(
                current,
                state=JobState.PENDING,
                reason="Job rerun requested",
            )
            await self._queue.enqueue(rerun)
            if self._lease_coordinator is not None:
                await self._lease_coordinator.enqueue_job(rerun)

            run_id = current.run_id
            if run_id in self._runs:
                dag = self._dag_engines.get(run_id)
                if dag is not None:
                    downstream = dag.get_downstream_dependents({job_id})
                    for dep_id in downstream:
                        dep = self._jobs.get(dep_id)
                        if dep is not None and dep.state == JobState.BLOCKED:
                            await self._reset_job_for_rerun_unlocked(
                                dep,
                                state=JobState.SUBMITTED,
                                reason=f"Reset downstream of rerun job '{job_id}'",
                                increment_retry=False,
                            )
                await self._persist_run_unlocked(run_id)
                await self._persist_job(rerun)
            else:
                await self._persist_job(rerun)

        if run_id is not None and self._on_run_retried is not None:
            with contextlib.suppress(Exception):
                await self._on_run_retried(run_id)

        return rerun

    def _select_rerun_targets_unlocked(
        self,
        run_id: str,
        submission: RunSubmission,
        *,
        failed_only: bool,
    ) -> set[str]:
        """Select job IDs eligible for rerun within a run (caller holds _lock)."""
        if failed_only:
            return {
                j.id
                for j in submission.jobs
                if self._jobs[j.id].state == JobState.BLOCKED
                or (
                    self._jobs[j.id].state == JobState.DONE
                    and self._jobs[j.id].outcome
                    in (
                        TerminalOutcome.FAILED,
                        TerminalOutcome.TIMED_OUT,
                        TerminalOutcome.CANCELLED,
                    )
                )
            }
        for j in submission.jobs:
            cur = self._jobs[j.id]
            if cur.state not in (JobState.DONE, JobState.BLOCKED):
                msg = (
                    f"Run '{run_id}' has active job '{j.id}' in state "
                    f"'{cur.state}' and cannot be fully rerun"
                )
                raise HexaqueueError(msg)
        return {j.id for j in submission.jobs}

    async def _re_enqueue_rerun_targets_unlocked(
        self,
        submission: RunSubmission,
        dag: JobDagEngine | None,
        target_ids: set[str],
    ) -> None:
        """Reset and re-enqueue targeted jobs and any blocked/terminal DAG dependents."""
        if dag is not None:
            affected_ids = target_ids | dag.get_downstream_dependents(target_ids)
            for j in submission.jobs:
                cur = self._jobs[j.id]
                if j.id in affected_ids and cur.state in (
                    JobState.DONE,
                    JobState.BLOCKED,
                ):
                    await self._reset_job_for_rerun_unlocked(
                        cur,
                        state=JobState.SUBMITTED,
                        reason="Run rerun requested",
                        increment_retry=j.id in target_ids,
                    )
            await self._advance_dependents(submission, dag)
            return

        for j in submission.jobs:
            if j.id in target_ids:
                rerun = await self._reset_job_for_rerun_unlocked(
                    self._jobs[j.id],
                    state=JobState.PENDING,
                    reason="Run rerun requested",
                )
                await self._queue.enqueue(rerun)
                if self._lease_coordinator is not None:
                    await self._lease_coordinator.enqueue_job(rerun)

    async def rerun_run(
        self,
        run_id: str,
        *,
        failed_only: bool = False,
    ) -> RunStatusReport:
        """Re-enqueue jobs within an existing pipeline run.

        Args:
            run_id: Pipeline run identifier.
            failed_only: When True, rerun only failed/timed-out/cancelled/blocked jobs.

        Returns:
            Updated RunStatusReport reflecting re-enqueued jobs.

        Raises:
            HexaqueueError: If run is not found or has active jobs during full rerun.
        """
        await self._check_leadership()
        await self._ensure_hydrated()
        retried = False
        async with self._lock:
            if run_id not in self._runs:
                msg = f"Run with ID '{run_id}' not found"
                raise HexaqueueError(msg)

            submission = self._runs[run_id]
            target_ids = self._select_rerun_targets_unlocked(
                run_id, submission, failed_only=failed_only
            )
            if target_ids:
                retried = True
                await self._re_enqueue_rerun_targets_unlocked(
                    submission, self._dag_engines.get(run_id), target_ids
                )
                await self._persist_run_unlocked(run_id)

        if retried and self._on_run_retried is not None:
            with contextlib.suppress(Exception):
                await self._on_run_retried(run_id)

        return await self.get_run_status(run_id)
