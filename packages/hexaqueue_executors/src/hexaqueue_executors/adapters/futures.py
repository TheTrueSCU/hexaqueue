"""PEP 3148 concurrent.futures.Executor backed by Hexaqueue."""

from __future__ import annotations

import builtins
import json
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import Executor, Future
from typing import Any

from hexaqueue_executors.adapters.http import HttpExecutorTransport
from hexaqueue_executors.domain.models import (
    ExecutorConfig,
    ExecutorError,
    ExecutorTaskRequest,
    ExecutorTaskState,
)
from hexaqueue_executors.ports.executor import ExecutorTransportPort

_BUILTIN_EXCEPTIONS: dict[str, type[Exception]] = {
    name: obj
    for name, obj in vars(builtins).items()
    if isinstance(obj, type) and issubclass(obj, Exception)
}


def _reconstruct_exception(
    error_type: str | None, error_message: str | None
) -> Exception:
    """Reconstruct a safe Python exception instance from wire metadata."""
    msg = error_message or "Remote Hexaqueue task failed."
    exc_cls = _BUILTIN_EXCEPTIONS.get(error_type or "")
    if exc_cls is not None:
        try:
            return exc_cls(msg)
        except Exception:
            return ExecutorError(f"{error_type or 'RemoteError'}: {msg}")
    return ExecutorError(f"{error_type or 'RemoteError'}: {msg}")


class HexaqueueExecutor(Executor):
    """Drop-in ``concurrent.futures.Executor`` implementation for Hexaqueue.

    Notes/Architectural Intent:
        Implements PEP 3148 (``submit``, ``map``, ``shutdown``) with remote
        cancellation forwarding and safe JSON result/exception round-tripping
        (zero network ``pickle``). Compatible with stdlib ``asyncio``,
        ``tqdm.contrib.concurrent``, and any library accepting an ``Executor``.
    """

    def __init__(
        self,
        cluster_url: str = "http://localhost:8000",
        *,
        pool: str | None = None,
        team_id: str | None = None,
        max_workers: int | None = None,
        poll_interval_seconds: float = 0.05,
        transport: ExecutorTransportPort | None = None,
        close_transport: bool = True,
    ) -> None:
        """Initialize the executor.

        Args:
            cluster_url: Base URL of the Hexaqueue controller.
            pool: Optional compute pool name.
            team_id: Optional team identifier for ``TEAM``-scoped execution.
            max_workers: Optional concurrency hint.
            poll_interval_seconds: Polling cadence for remote task status.
            transport: Optional custom ``ExecutorTransportPort`` (defaults to HTTP).
            close_transport: Whether ``shutdown()`` should close the transport.
        """
        self._config = ExecutorConfig(
            cluster_url=cluster_url,
            pool=pool,
            team_id=team_id,
            max_workers=max_workers,
            poll_interval_seconds=poll_interval_seconds,
        )
        self._transport = transport or HttpExecutorTransport(self._config)
        self._close_transport = close_transport
        self._lock = threading.Lock()
        self._shutdown = False
        self._pollers: list[threading.Thread] = []
        self._active: dict[str, Future[Any]] = {}

    def submit(
        self,
        fn: Callable[..., Any],
        /,
        *args: Any,
        **kwargs: Any,
    ) -> Future[Any]:
        """Submit a callable for execution on Hexaqueue.

        Args:
            fn: Callable to execute.
            *args: Positional arguments (JSON-serializable for remote HTTP transport).
            **kwargs: Keyword arguments (JSON-serializable for remote HTTP transport).

        Returns:
            ``concurrent.futures.Future`` representing the pending task result.

        Raises:
            RuntimeError: If called after ``shutdown()``.
        """
        with self._lock:
            if self._shutdown:
                raise RuntimeError("cannot schedule new futures after shutdown")

            task_id = f"hqx-{uuid.uuid4().hex[:12]}"
            payload_json = json.dumps(
                {"args": args, "kwargs": kwargs},
                default=repr,
            ).encode("utf-8")
            callable_name = f"{getattr(fn, '__module__', '')}.{getattr(fn, '__qualname__', repr(fn))}".strip(
                "."
            )
            request = ExecutorTaskRequest(
                task_id=task_id,
                callable_name=callable_name,
                payload_json=payload_json,
                pool=self._config.pool,
                team_id=self._config.team_id,
            )

            future: Future[Any] = Future()
            self._active[task_id] = future

        remote_id = self._transport.submit_task(request, fn, args, kwargs)
        poller = threading.Thread(
            target=self._poll_task,
            args=(task_id, remote_id, future),
            name=f"hexaqueue-poll-{task_id}",
            daemon=True,
        )
        with self._lock:
            self._pollers.append(poller)
        poller.start()
        return future

    def _poll_task(
        self,
        task_id: str,
        remote_id: str,
        future: Future[Any],
    ) -> None:
        """Poll ``remote_id`` until it reaches a terminal state or is cancelled."""
        try:
            while True:
                if future.cancelled():
                    self._transport.cancel_task(remote_id)
                    return
                snapshot = self._transport.poll_task(remote_id)
                if snapshot.state is ExecutorTaskState.COMPLETED:
                    value = (
                        json.loads(snapshot.result_json.decode("utf-8"))
                        if snapshot.result_json is not None
                        else None
                    )
                    if not future.done():
                        future.set_result(value)
                    return
                if snapshot.state is ExecutorTaskState.FAILED:
                    exc = _reconstruct_exception(
                        snapshot.error_type,
                        snapshot.error_message,
                    )
                    if not future.done():
                        future.set_exception(exc)
                    return
                if snapshot.state is ExecutorTaskState.CANCELLED:
                    future.cancel()
                    return
                time.sleep(self._config.poll_interval_seconds)
        finally:
            with self._lock:
                self._active.pop(task_id, None)

    def shutdown(
        self,
        wait: bool = True,
        *,
        cancel_futures: bool = False,
    ) -> None:
        """Stop accepting new tasks and optionally wait for or cancel active ones.

        Args:
            wait: Block until active tasks and polling threads complete.
            cancel_futures: Attempt to cancel all pending futures.
        """
        with self._lock:
            self._shutdown = True
            active_items = list(self._active.items())
            pollers = list(self._pollers)

        if cancel_futures:
            for task_id, fut in active_items:
                if fut.cancel():
                    self._transport.cancel_task(task_id)

        if self._close_transport:
            self._transport.close(wait=wait, cancel_pending=cancel_futures)
        if wait:
            for thread in pollers:
                thread.join()


__all__ = [
    "HexaqueueExecutor",
]
