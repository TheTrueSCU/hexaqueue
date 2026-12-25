"""Unit tests for hexaqueue_core.ports.codec."""

from __future__ import annotations

import inspect
from typing import Any

import pytest

from hexaqueue_core.ports.codec import PayloadCodecPort


def test_payload_codec_port_is_abstract() -> None:
    """PayloadCodecPort cannot be instantiated directly."""
    assert inspect.isabstract(PayloadCodecPort)
    port_cls: Any = PayloadCodecPort
    with pytest.raises(TypeError):
        port_cls()
