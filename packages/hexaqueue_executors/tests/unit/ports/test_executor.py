"""Unit tests for hexaqueue_executors.ports.executor."""

from __future__ import annotations

import inspect
from typing import Any

import pytest

from hexaqueue_executors.ports.executor import ExecutorTransportPort


def test_transport_port_is_abstract() -> None:
    """ExecutorTransportPort cannot be instantiated directly."""
    assert inspect.isabstract(ExecutorTransportPort)
    port_cls: Any = ExecutorTransportPort
    with pytest.raises(TypeError):
        port_cls()
