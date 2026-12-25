"""Unit tests for hexaqueue_core.adapters.codec.registry."""

from __future__ import annotations

from hexaqueue_core.adapters.codec.registry import CodecRegistry
from hexaqueue_core.domain.codec import ContentEncoding, PayloadContentType


def test_codec_registry_negotiation_and_fallback() -> None:
    """CodecRegistry negotiates Accept/Accept-Encoding and decodes requests cleanly."""
    registry = CodecRegistry(compression_threshold_bytes=128)
    payload = {"items": [f"row-{i}" for i in range(40)]}

    encoded = registry.encode_for_accept(
        payload,
        accept="application/msgpack",
        accept_encoding="gzip",
    )
    assert encoded.content_type is PayloadContentType.MSGPACK
    assert encoded.content_encoding is ContentEncoding.GZIP

    decoded = registry.decode_request(
        encoded.data,
        content_type=encoded.content_type.value,
        content_encoding=encoded.content_encoding.value,
    )
    assert decoded == payload

    fallback = registry.encode_for_accept(payload, accept=None)
    assert fallback.content_type is PayloadContentType.JSON
    assert registry.decode_request(fallback.data) == payload
