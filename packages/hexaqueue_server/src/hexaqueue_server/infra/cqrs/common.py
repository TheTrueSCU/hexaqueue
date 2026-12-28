"""Common synchronization utilities, permission validators, and base service for CQRS.

Notes/Architectural Intent:
    Provides thread-safe coroutine execution bridging synchronous CQRS buses to
    asynchronous controllers, tenancy-aware job ownership extraction, and base
    service state declarations.
"""

import asyncio
import concurrent.futures
import contextvars
import threading
from collections.abc import Coroutine
from typing import Any

from hexaqueue_collateral.ports.service import CollateralServicePort
from hexaqueue_core.domain.exceptions import PermissionDeniedError
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.ports.budget import BudgetAccountingPort
from hexaqueue_core.ports.logging import LogChunk
from hexaqueue_core.ports.storage import PresignedStoragePort
from hexaqueue_monitor.ports.monitor import ClusterMonitorPort
from hexaqueue_server.ports.controller import SchedulerControllerPort
from hexaqueue_worker.domain.telemetry import NodeTelemetryPulse

_bg_loop_lock = threading.Lock()
_bg_loop: asyncio.AbstractEventLoop | None = None
_bg_thread: threading.Thread | None = None


def _get_bg_loop() -> asyncio.AbstractEventLoop:
    """Return the shared daemon event loop used by ``run_coro_sync``."""
    global _bg_loop, _bg_thread
    with _bg_loop_lock:
        if _bg_loop is None or _bg_loop.is_closed():
            ready = threading.Event()

            def _runner() -> None:
                global _bg_loop
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                _bg_loop = loop
                ready.set()
                loop.run_forever()

            _bg_thread = threading.Thread(
                target=_runner,
                name="hexaqueue-cqrs-loop",
                daemon=True,
            )
            _bg_thread.start()
            ready.wait()
        if _bg_loop is None:
            raise RuntimeError("Failed to start background CQRS event loop")
        return _bg_loop


def run_coro_sync[T](coro: Coroutine[Any, Any, T]) -> T:
    """Execute an asynchronous coroutine synchronously, handling running loops safely.

    Args:
        coro: The coroutine to execute.

    Returns:
        The evaluated result of the coroutine.

    Notes/Architectural Intent:
        Prevents 'Event loop is already running' deadlocks by scheduling on a
        single shared daemon event-loop thread (preserving ``contextvars``) when
        called from within an active asyncio loop. Reusing one loop avoids
        per-call thread/loop churn and lets adapters cache persistent clients.
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    if not loop.is_running():
        return loop.run_until_complete(coro)

    bg_loop = _get_bg_loop()
    ctx = contextvars.copy_context()
    future: concurrent.futures.Future[T] = concurrent.futures.Future()

    def _schedule() -> None:
        task = bg_loop.create_task(coro, context=ctx)

        def _on_done(done_task: asyncio.Task[T]) -> None:
            if done_task.cancelled():
                future.cancel()
                return
            exc = done_task.exception()
            if exc is not None:
                future.set_exception(exc)
            else:
                future.set_result(done_task.result())

        task.add_done_callback(_on_done)

    bg_loop.call_soon_threadsafe(_schedule)
    return future.result()


def _extract_job_owner(job: JobSpec) -> str:
    """Extract owner identity from job tags or environment variables.

    Args:
        job: Target job specification.

    Returns:
        Resolved owner identity string.
    """
    if getattr(job, "owner", "default") != "default":
        return job.owner
    for tag in job.tags:
        if tag.startswith("owner:"):
            return tag.split(":", 1)[1]
    if getattr(job, "user", "default") != "default":
        return job.user
    return job.env.get("HEXAQUEUE_OWNER", "default")


def _check_job_mutation_permission(
    job: JobSpec, user_id: str, elevate: bool, action_name: str
) -> None:
    """Verify that the user is authorized to mutate a target job.

    Args:
        job: Target job specification.
        user_id: Identity of the actor requesting mutation.
        elevate: Whether explicit administrative elevation was asserted.
        action_name: Human-readable action for error message.

    Raises:
        PermissionDeniedError: If unauthorized cross-tenant mutation is attempted.
    """
    owner = _extract_job_owner(job)
    if owner != user_id and not elevate:
        msg = (
            f"Permission denied: You are not the owner of job '{job.id}' (owned by '{owner}'). "
            f"To {action_name} this job, explicit administrative elevation (--admin / elevate=true) is required."
        )
        raise PermissionDeniedError(msg)


class BaseCqrsService:
    """Base class declaring shared state and dependencies for domain CQRS mixins.

    Notes/Architectural Intent:
        Establishes explicit type annotations for controller, storage port, and
        telemetry registries inherited by modular domain handlers.
    """

    budget_port: BudgetAccountingPort
    cluster_monitor: ClusterMonitorPort
    collateral_service: CollateralServicePort
    controller: SchedulerControllerPort
    log_artifacts: dict[str, dict[str, Any]]
    log_store: dict[str, list[LogChunk]]
    nodes: list[NodeTelemetryPulse]
    storage_port: PresignedStoragePort


__all__ = [
    "_check_job_mutation_permission",
    "_extract_job_owner",
    "BaseCqrsService",
    "run_coro_sync",
]
