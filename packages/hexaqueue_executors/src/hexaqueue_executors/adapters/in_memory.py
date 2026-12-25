"""Hermetic in-memory executor transport backed by a bounded ThreadPoolExecutor."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor

from hexaqueue_executors.domain.models import (
    ExecutorTaskRequest,
    ExecutorTaskResult,
    ExecutorTaskState,
)
from hexaqueue_executors.ports.executor import ExecutorTransportPort


class InMemoryExecutorTransport(ExecutorTransportPort):
    """In-process ``ExecutorTransportPort`` for local dev and hermetic testing.

    Notes/Architectural Intent:
        Executes callables in a local ``ThreadPoolExecutor`` while faithfully
        mirroring JSON result round-tripping, exception metadata propagation,
        and cancellation state transitions.
    """

    def __init__(self, *, max_workers: int | None = None) -> None:
        """Initialize the in-memory transport.

        Args:
            max_workers: Maximum concurrent worker threads.
        """
        self._pool = ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="hexaqueue-inmem",
        )
        self._lock = threading.Lock()
        self._futures: dict[str, Future[object]] = {}
        self._results: dict[str, ExecutorTaskResult] = {}

    def submit_task(
        self,
        request: ExecutorTaskRequest,
        fn: Callable[..., object],
        args: tuple[object, ...],
        kwargs: dict[str, object],
    ) -> str:
        """Schedule callable execution and track its lifecycle state.

        Args:
            request: Task metadata envelope.
            fn: Callable to execute.
            args: Positional arguments.
            kwargs: Keyword arguments.

        Returns:
            Assigned ``task_id``.
        """
        task_id = request.task_id

        def _run() -> object:
            return fn(*args, **kwargs)

        def _on_done(fut: Future[object]) -> None:
            if fut.cancelled():
                snapshot = ExecutorTaskResult(
                    task_id=task_id,
                    state=ExecutorTaskState.CANCELLED,
                )
            else:
                exc = fut.exception()
                if exc is not None:
                    snapshot = ExecutorTaskResult(
                        task_id=task_id,
                        state=ExecutorTaskState.FAILED,
                        error_type=type(exc).__name__,
                        error_message=str(exc),
                    )
                else:
                    value = fut.result()
                    snapshot = ExecutorTaskResult(
                        task_id=task_id,
                        state=ExecutorTaskState.COMPLETED,
                        result_json=json.dumps(value).encode("utf-8"),
                    )
            with self._lock:
                self._results[task_id] = snapshot

        with self._lock:
            self._results[task_id] = ExecutorTaskResult(
                task_id=task_id,
                state=ExecutorTaskState.PENDING,
            )
            fut = self._pool.submit(_run)
            self._futures[task_id] = fut
        fut.add_done_callback(_on_done)
        return task_id

    def poll_task(self, task_id: str) -> ExecutorTaskResult:
        """Return the latest recorded state snapshot for ``task_id``."""
        with self._lock:
            if task_id not in self._results:
                raise KeyError(f"Unknown executor task_id: '{task_id}'")
            return self._results[task_id]

    def cancel_task(self, task_id: str) -> bool:
        """Cancel a queued task if it has not yet begun execution."""
        with self._lock:
            fut = self._futures.get(task_id)
            if fut is None:
                return False
            cancelled = fut.cancel()
            if cancelled:
                self._results[task_id] = ExecutorTaskResult(
                    task_id=task_id,
                    state=ExecutorTaskState.CANCELLED,
                )
            return cancelled

    def close(self, *, wait: bool = True, cancel_pending: bool = False) -> None:
        """Shut down the underlying worker pool."""
        self._pool.shutdown(wait=wait, cancel_futures=cancel_pending)


__all__ = [
    "InMemoryExecutorTransport",
]
