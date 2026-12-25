"""Pure domain models for Hexaqueue drop-in executors.

Notes/Architectural Intent:
    Defines immutable task request/result envelopes, lifecycle states, and
    configuration value objects with zero transport or framework coupling.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class ExecutorTaskState(StrEnum):
    """Execution lifecycle state for a submitted executor task."""

    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"

    @property
    def is_terminal(self) -> bool:
        """Return True when the task has reached a terminal state."""
        return self in (
            ExecutorTaskState.COMPLETED,
            ExecutorTaskState.FAILED,
            ExecutorTaskState.CANCELLED,
        )


class ExecutorError(RuntimeError):
    """Base error raised by Hexaqueue executors."""


class ExecutorSubmissionError(ExecutorError):
    """Raised when a task cannot be submitted to the Hexaqueue cluster."""


class ExecutorCancelledError(ExecutorError):
    """Raised when a task is cancelled before completion."""


@dataclass(frozen=True)
class ExecutorConfig:
    """Configuration for connecting a drop-in executor to a Hexaqueue cluster."""

    cluster_url: str = "http://localhost:8000"
    pool: str | None = None
    team_id: str | None = None
    poll_interval_seconds: float = 0.05
    request_timeout_seconds: float = 30.0
    max_workers: int | None = None

    def __post_init__(self) -> None:
        """Validate configuration invariants.

        Raises:
            ValueError: If cluster_url is empty or intervals/timeouts are non-positive.
        """
        if not self.cluster_url.strip():
            raise ValueError("ExecutorConfig.cluster_url must not be empty.")
        if self.poll_interval_seconds <= 0:
            raise ValueError("ExecutorConfig.poll_interval_seconds must be positive.")
        if self.request_timeout_seconds <= 0:
            raise ValueError("ExecutorConfig.request_timeout_seconds must be positive.")
        if self.max_workers is not None and self.max_workers < 1:
            raise ValueError("ExecutorConfig.max_workers must be >= 1.")


@dataclass(frozen=True)
class ExecutorTaskRequest:
    """Serializable descriptor for a single callable invocation."""

    task_id: str
    callable_name: str
    payload_json: bytes
    pool: str | None = None
    team_id: str | None = None
    metadata: tuple[tuple[str, str], ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class ExecutorTaskResult:
    """Outcome reported by an executor transport for a submitted task."""

    task_id: str
    state: ExecutorTaskState
    result_json: bytes | None = None
    error_type: str | None = None
    error_message: str | None = None


__all__ = [
    "ExecutorCancelledError",
    "ExecutorConfig",
    "ExecutorError",
    "ExecutorSubmissionError",
    "ExecutorTaskRequest",
    "ExecutorTaskResult",
    "ExecutorTaskState",
]
