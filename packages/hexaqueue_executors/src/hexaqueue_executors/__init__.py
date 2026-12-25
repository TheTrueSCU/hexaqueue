"""Hexaqueue drop-in parallel executors package."""

from hexaqueue_executors.adapters.futures import HexaqueueExecutor
from hexaqueue_executors.adapters.http import HttpExecutorTransport
from hexaqueue_executors.adapters.in_memory import InMemoryExecutorTransport
from hexaqueue_executors.adapters.joblib_backend import (
    HexaqueueJoblibBackend,
    register_backend,
)
from hexaqueue_executors.domain.models import (
    ExecutorCancelledError,
    ExecutorConfig,
    ExecutorSubmissionError,
    ExecutorTaskRequest,
    ExecutorTaskResult,
    ExecutorTaskState,
)
from hexaqueue_executors.ports.executor import ExecutorTransportPort

__all__ = [
    "ExecutorCancelledError",
    "ExecutorConfig",
    "ExecutorSubmissionError",
    "ExecutorTaskRequest",
    "ExecutorTaskResult",
    "ExecutorTaskState",
    "ExecutorTransportPort",
    "HexaqueueExecutor",
    "HexaqueueJoblibBackend",
    "HttpExecutorTransport",
    "InMemoryExecutorTransport",
    "register_backend",
]
