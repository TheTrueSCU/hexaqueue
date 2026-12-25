"""Hexaqueue drop-in parallel executors package."""

from hexaqueue_executors.adapters.duckdb_executor import (
    HexaqueueDuckDBExecutor,
    plan_duckdb_partitions,
)
from hexaqueue_executors.adapters.futures import HexaqueueExecutor
from hexaqueue_executors.adapters.http import HttpExecutorTransport
from hexaqueue_executors.adapters.in_memory import InMemoryExecutorTransport
from hexaqueue_executors.adapters.joblib_backend import (
    HexaqueueJoblibBackend,
    register_backend,
)
from hexaqueue_executors.adapters.optuna_runner import HexaqueueStudyRunner
from hexaqueue_executors.adapters.polars_executor import HexaqueuePolarsExecutor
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
    "HexaqueueDuckDBExecutor",
    "HexaqueueExecutor",
    "HexaqueueJoblibBackend",
    "HexaqueuePolarsExecutor",
    "HexaqueueStudyRunner",
    "HttpExecutorTransport",
    "InMemoryExecutorTransport",
    "plan_duckdb_partitions",
    "register_backend",
]
