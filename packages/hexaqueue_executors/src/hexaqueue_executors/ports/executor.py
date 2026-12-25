"""Abstract transport port for Hexaqueue executor backends.

Notes/Architectural Intent:
    Decouples ``HexaqueueExecutor`` (and future joblib/Optuna/DuckDB/Polars
    executors) from the underlying transport so unit tests and dual-oracle
    Hypothesis suites run hermetically against ``InMemoryExecutorTransport``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable

from hexaqueue_executors.domain.models import (
    ExecutorTaskRequest,
    ExecutorTaskResult,
)


class ExecutorTransportPort(ABC):
    """Abstract port for submitting, polling, and cancelling remote executor tasks."""

    @abstractmethod
    def submit_task(
        self,
        request: ExecutorTaskRequest,
        fn: Callable[..., object],
        args: tuple[object, ...],
        kwargs: dict[str, object],
    ) -> str:
        """Submit a task and return its assigned task identifier.

        Args:
            request: Immutable task metadata envelope.
            fn: Callable to execute.
            args: Positional arguments.
            kwargs: Keyword arguments.

        Returns:
            Unique task identifier assigned by the backend.
        """

    @abstractmethod
    def poll_task(self, task_id: str) -> ExecutorTaskResult:
        """Return the current state and result (if terminal) of ``task_id``.

        Args:
            task_id: Identifier returned by ``submit_task``.

        Returns:
            Current ``ExecutorTaskResult`` snapshot.
        """

    @abstractmethod
    def cancel_task(self, task_id: str) -> bool:
        """Request cancellation of ``task_id``.

        Args:
            task_id: Identifier returned by ``submit_task``.

        Returns:
            True if the task was cancelled before starting/completing, else False.
        """

    @abstractmethod
    def close(self, *, wait: bool = True, cancel_pending: bool = False) -> None:
        """Release underlying transport resources.

        Args:
            wait: Wait for active tasks to finish before returning.
            cancel_pending: Attempt to cancel queued tasks that have not started.
        """


__all__ = [
    "ExecutorTransportPort",
]
