"""Adapters for hexaqueue_executors."""

from hexaqueue_executors.adapters.futures import HexaqueueExecutor
from hexaqueue_executors.adapters.http import HttpExecutorTransport
from hexaqueue_executors.adapters.in_memory import InMemoryExecutorTransport
from hexaqueue_executors.adapters.joblib_backend import (
    HexaqueueJoblibBackend,
    register_backend,
)

__all__ = [
    "HexaqueueExecutor",
    "HexaqueueJoblibBackend",
    "HttpExecutorTransport",
    "InMemoryExecutorTransport",
    "register_backend",
]
