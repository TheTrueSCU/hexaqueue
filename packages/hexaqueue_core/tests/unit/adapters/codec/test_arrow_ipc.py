"""Unit tests for hexaqueue_core.adapters.codec.arrow_ipc."""

from __future__ import annotations

import pyarrow as pa
import pytest

from hexaqueue_core.adapters.codec.arrow_ipc import ArrowIpcPayloadCodec
from hexaqueue_core.domain.codec import PayloadContentType


def test_arrow_ipc_roundtrip_and_type_guard() -> None:
    """Arrow IPC codec round-trips Tables and RecordBatches and rejects other objects."""
    codec = ArrowIpcPayloadCodec()
    assert codec.content_type is PayloadContentType.ARROW_IPC

    table = pa.table({"id": [1, 2, 3], "value": [1.5, 2.5, 3.5]})
    encoded = codec.encode(table)
    decoded = codec.decode(encoded)
    assert decoded.equals(table)

    batch = table.to_batches()[0]
    assert codec.decode(codec.encode(batch)).equals(table)

    with pytest.raises(TypeError, match="pyarrow.Table"):
        codec.encode({"not": "arrow"})
