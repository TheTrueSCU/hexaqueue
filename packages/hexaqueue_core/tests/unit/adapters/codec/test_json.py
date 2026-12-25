"""Unit tests for hexaqueue_core.adapters.codec.json."""

from __future__ import annotations

from hexaqueue_core.adapters.codec.json import JsonPayloadCodec
from hexaqueue_core.domain.codec import PayloadContentType


def test_json_codec_roundtrip() -> None:
    """JsonPayloadCodec round-trips structured dictionaries."""
    payload = {"job_id": "j-1", "attempt": 2, "ok": True, "tags": ["a", "b"]}
    codec = JsonPayloadCodec()
    assert codec.content_type is PayloadContentType.JSON
    assert codec.decode(codec.encode(payload)) == payload
