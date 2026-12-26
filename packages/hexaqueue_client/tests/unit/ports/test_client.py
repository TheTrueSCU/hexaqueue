"""Unit tests for hexaqueue_client.ports.client."""

from __future__ import annotations

import inspect
from typing import Any

import pytest

from hexaqueue_client.ports.client import HexaqueueClientPort


def test_client_port_is_abstract() -> None:
    """HexaqueueClientPort cannot be instantiated directly."""
    assert inspect.isabstract(HexaqueueClientPort)
    port_cls: Any = HexaqueueClientPort
    with pytest.raises(TypeError):
        port_cls()
