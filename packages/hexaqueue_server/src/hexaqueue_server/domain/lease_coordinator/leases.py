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
import time
from collections import deque
from datetime import UTC, datetime, timedelta

from hexastack_core.ports.notification import NotificationPriority

from hexaqueue_core.domain.collateral import CollateralState
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.lease import (
    SliceLease,
    SliceLeaseState,
    SliceOutcomeResponse,
    SliceReportPayload,
    SliceTaskDescriptor,
    TestOutcomeRecord,
    TestSliceDispatch,
    WorkerRegistration,
)
from hexaqueue_core.domain.lifecycle import TerminalOutcome
from hexaqueue_core.domain.notification import NotificationAlertCategory
from hexaqueue_core.ports.logging import LogChunk
from hexaqueue_server.domain.lease_coordinator.state import _CoordinatorBase


class _LeaseExecutionMixin(_CoordinatorBase):
    """Worker registration, heartbeat, slice leasing, and outcome reporting mixin."""

    async def register_worker(self, reg: WorkerRegistration) -> None:
        """Register or update an active compute worker node.

        Args:
            reg: Worker registration metadata.
        """
        async with self._lock:
            self._registered_workers[reg.worker_id] = reg
            now = datetime.now(UTC)
            self._worker_last_seen[reg.worker_id] = now
            self._sync_worker_idle_state(reg.worker_id, now)
        if self._lease_store is not None:
            with contextlib.suppress(Exception):
                await self._lease_store.save_worker(reg, now)

    def get_worker_telemetry(self, worker_id: str) -> dict[str, object]:
        """Return latest reported host telemetry for a registered worker.

        Args:
            worker_id: Worker node identifier.

        Returns:
            Dictionary of latest CPU/RAM/scratch/load telemetry metrics (empty if none).
        """
        return dict(self._worker_telemetry.get(worker_id, {}))

    async def record_heartbeat(
        self,
        worker_id: str,
        active_lease_ids: list[str] | None = None,
        telemetry: dict[str, object] | None = None,
    ) -> bool:
        """Record worker pulse and automatically renew active leases.

        Args:
            worker_id: Worker node identifier.
            active_lease_ids: List of lease IDs currently executing on this worker.
            telemetry: Optional live host telemetry metrics (CPU, RAM, scratch).

        Returns:
            True if worker is registered, False otherwise.
        """
        now = datetime.now(UTC)
        async with self._lock:
            if worker_id not in self._registered_workers:
                return False
            self._worker_last_seen[worker_id] = now
            if telemetry:
                self._worker_telemetry[worker_id] = dict(telemetry)
            if active_lease_ids:
                worker = self._registered_workers.get(worker_id)
                effective_ttl = (
                    worker.lease_ttl_seconds
                    if worker is not None and worker.lease_ttl_seconds is not None
                    else self._default_ttl
                )
                for l_id in active_lease_ids:
                    if l_id in self._active_leases:
                        lease = self._active_leases[l_id]
                        if lease.worker_id == worker_id:
                            self._active_leases[l_id] = lease.renew(int(effective_ttl))
            self._sync_worker_idle_state(worker_id, now)
            worker_to_save = self._registered_workers.get(worker_id)
            renewed_leases = [
                self._active_leases[l_id]
                for l_id in (active_lease_ids or ())
                if l_id in self._active_leases
                and self._active_leases[l_id].worker_id == worker_id
            ]
        if self._lease_store is not None and worker_to_save is not None:
            with contextlib.suppress(Exception):
                await self._lease_store.save_worker(worker_to_save, now)
            for lse in renewed_leases:
                with contextlib.suppress(Exception):
                    await self._lease_store.save_active_lease(lse)
        return True

    async def _resolve_collateral_url(self, collateral_id: str | None) -> str | None:
        """Mint a fresh collateral download URL from the attached collateral service.

        Args:
            collateral_id: Optional CAS collateral bundle identifier.

        Returns:
            Download URL string if available, otherwise ``None``.

        Notes/Architectural Intent:
            Shared by enqueue and lease-grant paths so tasks waiting in queue
            beyond a PAR's TTL receive a fresh presigned URL upon worker lease.
        """
        if not collateral_id or self._collateral_service is None:
            return None
        get_url_fn = getattr(self._collateral_service, "get_download_url", None)
        if not callable(get_url_fn):
            return None
        try:
            url = await get_url_fn(collateral_id)
            return str(url) if url else None
        except Exception:
            return None

    async def enqueue_session_slices(
        self,
        session_id: str,
        slices: list[TestSliceDispatch],
        collateral_id: str | None = None,
        coverage_sources: list[str] | None = None,
        container: bool = False,
        container_image: str | None = None,
        *,
        owner_id: str | None = None,
        team_id: str | None = None,
    ) -> asyncio.Event:
        """Enqueue partitioned test slices for worker pool execution.

        Args:
            session_id: Distributed test execution session ID.
            slices: List of TestSliceDispatch specifications.
            collateral_id: Optional CAS collateral bundle ID.
            coverage_sources: Optional list of packages/directories for coverage analysis.
            container: Whether slices require container isolation.
            container_image: Container image name if containerized.
            owner_id: Optional submitting principal ID for trust-tier scheduling.
            team_id: Optional team/project scope for TEAM trust-tier scheduling.

        Returns:
            An asyncio.Event that triggers when all slices in this session complete.
        """
        # Resolve collateral download PAR once if available
        collateral_url = await self._resolve_collateral_url(collateral_id)

        tasks: list[SliceTaskDescriptor] = []
        total = len(slices)

        for s in slices:
            coverage_upload_url = None
            if coverage_sources and self._storage_port is not None:
                cov_key = f"coverage/{session_id}/{s.slice_id}.coverage"
                try:
                    coverage_upload_url = (
                        await self._storage_port.generate_presigned_upload_url(
                            key=cov_key,
                            expires_in_seconds=3600,
                        )
                    )
                except Exception:
                    coverage_upload_url = None

            descriptor = SliceTaskDescriptor(
                session_id=session_id,
                slice_id=s.slice_id,
                slice_index=s.slice_index,
                total_slices=total,
                test_nodeids=s.test_nodeids,
                collateral_id=collateral_id,
                collateral_download_url=collateral_url,
                coverage_upload_url=coverage_upload_url,
                coverage_sources=coverage_sources,
                container=container,
                container_image=container_image,
                owner_id=owner_id,
                team_id=team_id,
            )
            tasks.append(descriptor)

        completion_event = asyncio.Event()
        leased_event = asyncio.Event()

        async with self._condition:
            self._session_total_slices[session_id] = total
            self._session_reports[session_id] = []
            self._session_events[session_id] = completion_event
            self._session_leased_events[session_id] = leased_event
            for t in tasks:
                self._pending_tasks.append(t)
            self._condition.notify_all()

        if self.has_autoscaler:
            asyncio.create_task(self._reconcile_autoscaler())

        return completion_event

    async def enqueue_job(
        self,
        job: JobSpec,
        collateral_id: str | None = None,
    ) -> None:
        """Enqueue an individual JobSpec for cluster worker execution.

        Args:
            job: Candidate JobSpec to enqueue.
            collateral_id: Optional CAS collateral bundle ID transporting workspace code.

        Notes/Architectural Intent:
            Converts a DAG job specification into a pull-leasable task descriptor,
            vending presigned CAS collateral download links if available.
        """
        cid = collateral_id or (job.collateral_ids[0] if job.collateral_ids else None)
        all_cids = list(job.collateral_ids)
        if cid and cid not in all_cids:
            all_cids.insert(0, cid)
        collateral_url = await self._resolve_collateral_url(cid)

        cwd = None
        if "HEXAQUEUE_CWD" in job.env:
            cwd = job.env["HEXAQUEUE_CWD"]

        descriptor = SliceTaskDescriptor(
            session_id=job.run_id,
            slice_id=job.id,
            slice_index=0,
            total_slices=1,
            command=job.command,
            args=job.args,
            env=job.env,
            cwd=cwd,
            collateral_id=cid,
            collateral_ids=all_cids,
            collateral_download_url=collateral_url,
            container=job.container is not None,
            container_image=job.container.image if job.container else None,
            owner_id=getattr(job, "owner", None) or getattr(job, "user", None) or None,
            task_type="job",
        )

        async with self._condition:
            self._pending_tasks.append(descriptor)
            self._condition.notify_all()

        if self._lease_store is not None:
            with contextlib.suppress(Exception):
                await self._lease_store.save_pending_task(descriptor)

        if self.has_autoscaler:
            asyncio.create_task(self._reconcile_autoscaler())

    async def cancel_task(self, task_id: str) -> bool:
        """Remove queued tasks and evict active leases matching task_id or session_id.

        Args:
            task_id: Task, slice, or session identifier to cancel.

        Returns:
            True if any pending task or active lease was cancelled, False otherwise.

        Notes/Architectural Intent:
            Evicts both queued pending tasks and in-flight active leases so expired
            leases cannot be reclaimed back into PENDING after user cancellation.
            Triggers autoscaler reconciliation when cancellation drains all work.
        """
        should_reconcile = False
        async with self._condition:
            retained: deque[SliceTaskDescriptor] = deque()
            removed = False
            for t in self._pending_tasks:
                if t.slice_id == task_id or t.session_id == task_id:
                    removed = True
                else:
                    retained.append(t)
            self._pending_tasks = retained

            now_mono = time.monotonic()
            expired_cancelled = [
                lid
                for lid, recorded_at in self._cancelled_lease_ids.items()
                if now_mono - recorded_at > 3600.0
            ]
            for lid in expired_cancelled:
                self._cancelled_lease_ids.pop(lid, None)

            evicted_lease_ids = [
                l_id
                for l_id, lse in self._active_leases.items()
                if lse.task.slice_id == task_id or lse.task.session_id == task_id
            ]
            for l_id in evicted_lease_ids:
                evicted = self._active_leases.pop(l_id, None)
                self._cancelled_lease_ids[l_id] = now_mono
                if evicted is not None:
                    self._sync_worker_idle_state(evicted.worker_id)
                removed = True

            session_event = self._session_events.get(task_id)
            if session_event is not None and not session_event.is_set():
                session_event.set()

            should_reconcile = (
                removed
                and self.has_autoscaler
                and len(self._pending_tasks) == 0
                and len(self._active_leases) == 0
            )

        if should_reconcile:
            asyncio.create_task(self._reconcile_autoscaler())

        return removed

    def get_cancelled_lease_ids(self, active_lease_ids: list[str] | None) -> list[str]:
        """Return active worker lease IDs that have been cancelled by coordinator.

        Args:
            active_lease_ids: Optional list of lease IDs reported by a worker heartbeat.

        Returns:
            Subset of ``active_lease_ids`` present in the cancelled-lease tombstone map.

        Notes/Architectural Intent:
            Allows ``/worker/{worker_id}/heartbeat`` responses to push active lease
            cancellation signals to worker agents so orphaned subprocesses terminate
            promptly instead of running to completion after timeout or user cancel.
        """
        if not active_lease_ids:
            return []
        now_mono = time.monotonic()
        return [
            lid
            for lid in active_lease_ids
            if (recorded_at := self._cancelled_lease_ids.get(lid)) is not None
            and now_mono - recorded_at <= 3600.0
        ]

    async def notify_collateral_ready(self) -> None:
        """Wake waiting workers when a collateral bundle transitions to APPROVED.

        Notes/Architectural Intent:
            Tasks referencing an in-flight collateral bundle (REGISTERED, UPLOADED,
            or SCANNING) remain pending in the lease queue until approval completes.
            Notifying the condition variable lets long-polling workers lease newly
            unblocked tasks immediately without waiting for poll timeout expiry.
        """
        async with self._condition:
            self._condition.notify_all()

    async def _is_task_collateral_ready(self, task: SliceTaskDescriptor) -> bool:
        """Check whether a task's referenced collateral bundle is APPROVED.

        Args:
            task: Pending slice or job task descriptor.

        Returns:
            ``True`` if the task has no collateral, no collateral service is
            attached, or the bundle is in ``CollateralState.APPROVED``;
            ``False`` if the bundle is still pending approval.

        Notes/Architectural Intent:
            Allows multiple jobs to reference an in-flight deduplicated
            collateral bundle while keeping them pending until quarantine
            scanning approves it.
        """
        if not task.collateral_id or self._collateral_service is None:
            return True
        get_bundle_fn = getattr(self._collateral_service, "get_bundle", None)
        if not callable(get_bundle_fn):
            return True
        try:
            bundle = await get_bundle_fn(task.collateral_id)
        except Exception:
            return True
        return getattr(bundle, "state", None) == CollateralState.APPROVED

    async def _pop_first_ready_task(
        self,
        worker: WorkerRegistration | None = None,
    ) -> SliceTaskDescriptor | None:
        """Pop and return the first pending task ready and allowed for ``worker``.

        Returns:
            The earliest ready ``SliceTaskDescriptor`` in FIFO order, or
            ``None`` if the queue is empty or all queued tasks await collateral
            approval, violate ``worker``'s trust tier, or are held within the
            soft-affinity grace window for a higher-priority online idle worker.

        Notes/Architectural Intent:
            Scans ``_pending_tasks`` in order without head-of-line blocking
            ready tasks behind jobs whose collateral is still being staged or
            scanned, while enforcing PERSONAL/TEAM/SHARED trust-tier isolation
            and local soft-affinity preference order (PERSONAL -> TEAM ->
            SHARED local -> cloud).
        """
        now = datetime.now(UTC)
        for idx, candidate in enumerate(self._pending_tasks):
            if not self._is_task_allowed_for_worker(candidate, worker):
                continue
            if self._is_task_deferred_by_affinity(candidate, worker, now):
                continue
            if await self._is_task_collateral_ready(candidate):
                del self._pending_tasks[idx]
                return candidate
        return None

    async def lease_slice(
        self,
        worker_id: str,
        available_ocpus: int = 1,
        timeout_seconds: float = 0.0,
    ) -> SliceLease | None:
        """Lease a pending slice task to a requesting worker.

        Args:
            worker_id: Requesting worker node identifier.
            available_ocpus: Number of free OCPUs on the worker.
            timeout_seconds: Maximum seconds to wait for a slice to be enqueued.

        Returns:
            A SliceLease instance if a slice was granted, or None if queue is empty.
        """
        deadline = datetime.now(UTC) + timedelta(seconds=max(0.0, timeout_seconds))
        await self.reclaim_expired_leases()

        async with self._condition:
            worker = self._registered_workers.get(worker_id)
            task: SliceTaskDescriptor | None = None
            while (task := await self._pop_first_ready_task(worker)) is None:
                if timeout_seconds <= 0.0:
                    return None
                remaining = (deadline - datetime.now(UTC)).total_seconds()
                if remaining <= 0.0:
                    return None
                wait_cap = min(remaining, 0.25) if self._pending_tasks else remaining
                try:
                    await asyncio.wait_for(self._condition.wait(), timeout=wait_cap)
                except TimeoutError:
                    if not self._pending_tasks or datetime.now(UTC) >= deadline:
                        return None

            now = datetime.now(UTC)
            effective_ttl = (
                worker.lease_ttl_seconds
                if worker is not None and worker.lease_ttl_seconds is not None
                else self._default_ttl
            )
            lease = SliceLease(
                task=task,
                worker_id=worker_id,
                state=SliceLeaseState.LEASED,
                leased_at=now,
                expires_at=now + timedelta(seconds=effective_ttl),
                last_heartbeat_at=now,
            )
            self._active_leases[lease.lease_id] = lease
            self._worker_last_seen[worker_id] = now
            self._worker_idle_since.pop(worker_id, None)
            leased_ev = self._session_leased_events.get(task.session_id)
            if leased_ev is not None and not leased_ev.is_set():
                leased_ev.set()

        lease, task = await self._refresh_lease_presigned_urls(lease, task)

        await self._persist_lease_grant(task.slice_id, lease)

        if task.task_type == "job":
            await self._mark_job_running(task.slice_id, worker_id)

        return lease

    async def _refresh_lease_presigned_urls(
        self, lease: SliceLease, task: SliceTaskDescriptor
    ) -> tuple[SliceLease, SliceTaskDescriptor]:
        """Refresh short-lived collateral download and coverage upload URLs at lease grant."""
        task_updates: dict[str, str] = {}
        if self._storage_port is not None:
            storage_csp = getattr(self._storage_port, "storage_provider", None)
            if isinstance(storage_csp, str) and storage_csp.strip():
                task_updates["storage_provider"] = storage_csp.strip().lower()
            storage_reg = getattr(self._storage_port, "storage_region", None)
            if isinstance(storage_reg, str) and storage_reg.strip():
                task_updates["storage_region"] = storage_reg.strip().lower()
        if task.collateral_id and self._collateral_service is not None:
            fresh_url = await self._resolve_collateral_url(task.collateral_id)
            if fresh_url:
                task_updates["collateral_download_url"] = fresh_url
        if task.coverage_sources and self._storage_port is not None:
            cov_key = f"coverage/{task.session_id}/{task.slice_id}.coverage"
            with contextlib.suppress(Exception):
                fresh_cov_url = await self._storage_port.generate_presigned_upload_url(
                    key=cov_key,
                    expires_in_seconds=3600,
                )
                if fresh_cov_url:
                    task_updates["coverage_upload_url"] = fresh_cov_url
        if task_updates:
            task = task.model_copy(update=task_updates)
            lease = lease.model_copy(update={"task": task})
            async with self._condition:
                if lease.lease_id in self._active_leases:
                    self._active_leases[lease.lease_id] = lease
        return lease, task

    async def _mark_job_running(self, job_id: str, worker_id: str) -> None:
        """Notify the scheduler controller when a job slice begins execution."""
        if self._controller is None:
            return
        mark_running = getattr(self._controller, "mark_job_running", None)
        if callable(mark_running):
            with contextlib.suppress(Exception):
                await mark_running(job_id=job_id, worker_id=worker_id)

    @staticmethod
    def _format_failure_reason(report: SliceReportPayload) -> str | None:
        """Build a concise failure reason including stderr/stdout tail on non-zero exit."""
        reason = report.error_message
        if report.exit_code == 0:
            return reason
        if not reason:
            reason = f"Command failed with exit code {report.exit_code}"
        stdout_tail = report.stdout or (
            str(report.outcomes[0].get("stdout") or "") if report.outcomes else ""
        )
        stderr_tail = report.stderr or (
            str(report.outcomes[0].get("stderr") or "") if report.outcomes else ""
        )
        parts: list[str] = [reason]
        if stdout_tail.strip():
            parts.append(f"stdout: {stdout_tail.strip()[-800:]}")
        if stderr_tail.strip():
            parts.append(f"stderr: {stderr_tail.strip()[-400:]}")
        return "\n".join(parts)

    async def append_log_chunks(self, job_id: str, chunks: list[LogChunk]) -> int:
        """Append incremental log chunks for a job into the shared log store.

        Args:
            job_id: Target job identifier.
            chunks: Ordered list of LogChunk entries to append.

        Returns:
            Total number of stored chunks for ``job_id`` after appending.
        """
        if self._log_store is None or not chunks:
            return 0
        async with self._lock:
            buf = self._log_store.setdefault(job_id, [])
            buf.extend(chunks)
            if len(buf) > 2000:
                del buf[: len(buf) - 2000]
            return len(buf)

    def _populate_fallback_logs(self, report: SliceReportPayload) -> None:
        """Store terminal stdout/stderr chunks if no incremental logs were streamed."""
        if self._log_store is None or self._log_store.get(report.slice_id):
            return
        fallback_chunks: list[LogChunk] = []
        now_ts = datetime.now(UTC)
        if report.stdout:
            fallback_chunks.append(
                LogChunk(
                    job_id=report.slice_id,
                    stream="stdout",
                    content=report.stdout,
                    offset=0,
                    timestamp=now_ts,
                )
            )
        if report.stderr:
            fallback_chunks.append(
                LogChunk(
                    job_id=report.slice_id,
                    stream="stderr",
                    content=report.stderr,
                    offset=len(fallback_chunks),
                    timestamp=now_ts,
                )
            )
        if fallback_chunks:
            self._log_store[report.slice_id] = fallback_chunks

    async def report_slice_outcome(self, report: SliceReportPayload) -> bool:
        """Process worker slice outcome report and record completed telemetry.

        Args:
            report: SliceReportPayload sent by worker node.

        Returns:
            True if report was accepted, False if lease was missing or revoked.
        """
        async with self._lock:
            lease = self._active_leases.pop(report.lease_id, None)
            if lease is None:
                return False
            self._sync_worker_idle_state(lease.worker_id)

            self._populate_fallback_logs(report)

            session_id = lease.task.session_id
            is_pass = report.exit_code == 0
            default_outcome = "passed" if is_pass else "failed"

            outcomes = [
                TestOutcomeRecord(
                    nodeid=str(o.get("nodeid", "unknown")),
                    outcome=str(o.get("outcome", default_outcome)),
                    duration_seconds=float(
                        str(o.get("duration_seconds", o.get("duration", 0.0)))
                    ),
                    stdout=str(o.get("stdout") or report.stdout),
                    stderr=str(o.get("stderr") or report.stderr),
                    longrepr=(
                        str(o["longrepr"])
                        if o.get("longrepr") is not None
                        else report.error_message
                    ),
                )
                for o in report.outcomes
            ]
            if not outcomes:
                outcomes = [
                    TestOutcomeRecord(
                        nodeid=nid,
                        outcome=default_outcome,
                        duration_seconds=report.duration_seconds,
                        stdout=report.stdout,
                        stderr=report.stderr,
                        longrepr=report.error_message,
                    )
                    for nid in lease.task.test_nodeids
                ]

            cov_data = report.coverage_data
            if cov_data is None and report.coverage_object_key:
                cov_data = {"coverage_object_key": report.coverage_object_key}

            outcome_resp = SliceOutcomeResponse(
                slice_id=report.slice_id,
                slice_index=lease.task.slice_index,
                worker_id=report.worker_id,
                provider="oci_worker_pool",
                is_free_tier=True,
                coverage_data=cov_data,
                outcomes=outcomes,
                duration_seconds=report.duration_seconds,
            )

            reports = self._session_reports.setdefault(session_id, [])
            reports.append(outcome_resp)

            total = self._session_total_slices.get(session_id, 0)
            if len(reports) >= total:
                event = self._session_events.get(session_id)
                if event is not None and not event.is_set():
                    event.set()
                if self.has_autoscaler and (
                    (len(self._pending_tasks) == 0 and len(self._active_leases) == 0)
                    or (len(self._pending_tasks) > 0 and self._any_pool_half_open())
                ):
                    asyncio.create_task(self._reconcile_autoscaler())

        if self._lease_store is not None:
            with contextlib.suppress(Exception):
                await self._lease_store.delete_active_lease(report.lease_id)

        if lease.task.task_type == "job" and self._controller is not None:
            update_outcome = getattr(self._controller, "update_job_outcome", None)
            if callable(update_outcome):
                terminal_outcome = (
                    TerminalOutcome.COMPLETED
                    if report.exit_code == 0
                    else TerminalOutcome.FAILED
                )
                reason = self._format_failure_reason(report)
                with contextlib.suppress(Exception):
                    await update_outcome(
                        job_id=lease.task.slice_id,
                        outcome=terminal_outcome,
                        reason=reason,
                        walltime_seconds=report.duration_seconds,
                    )

        return True

    async def reclaim_expired_leases(self) -> list[str]:
        """Scan active leases, reclaim any that timed out, and re-enqueue slices.

        Returns:
            List of reclaimed lease IDs.
        """
        reclaimed: list[str] = []
        reclaimed_job_ids: list[str] = []
        reclaimed_tasks: list[SliceTaskDescriptor] = []
        async with self._condition:
            now = datetime.now(UTC)
            expired_ids = [
                l_id
                for l_id, lse in self._active_leases.items()
                if now > lse.expires_at
            ]
            for l_id in expired_ids:
                lease = self._active_leases.pop(l_id)
                self._sync_worker_idle_state(lease.worker_id, now)
                reclaimed.append(l_id)
                reclaimed_tasks.append(lease.task)
                if lease.task.task_type == "job":
                    reclaimed_job_ids.append(lease.task.slice_id)
                # Re-enqueue at the front of the queue
                self._pending_tasks.appendleft(lease.task)
            if reclaimed:
                self._condition.notify_all()

        if reclaimed and self._lease_store is not None:
            for l_id in reclaimed:
                with contextlib.suppress(Exception):
                    await self._lease_store.delete_active_lease(l_id)
            for task in reclaimed_tasks:
                with contextlib.suppress(Exception):
                    await self._lease_store.save_pending_task(task)

        if reclaimed_job_ids and self._controller is not None:
            mark_pending = getattr(self._controller, "mark_job_pending", None)
            if callable(mark_pending):
                for job_id in reclaimed_job_ids:
                    with contextlib.suppress(Exception):
                        await mark_pending(
                            job_id=job_id,
                            reason="Lease expired; reclaimed for re-execution",
                        )

        if reclaimed:
            sample = ", ".join(reclaimed[:20])
            if len(reclaimed) > 20:
                sample = f"{sample} ... and {len(reclaimed) - 20} more"
            self._emit_alert(
                NotificationAlertCategory.OPS_CRITICAL,
                "leases-reclaimed",
                f"[Hexaqueue] {len(reclaimed)} Expired Lease(s) Reclaimed",
                f"Reclaimed expired leases: {sample}",
                priority=NotificationPriority.HIGH,
                tags=["leases", "workers", "hexaqueue"],
            )

        return reclaimed

    async def get_session_reports(
        self,
        session_id: str,
    ) -> list[SliceOutcomeResponse]:
        """Retrieve collected outcome reports for a session.

        Args:
            session_id: Session identifier.

        Returns:
            List of completed SliceOutcomeResponse objects.
        """
        async with self._lock:
            return list(self._session_reports.get(session_id, []))
