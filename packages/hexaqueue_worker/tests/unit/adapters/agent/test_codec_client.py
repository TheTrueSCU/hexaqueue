"""Unit tests for hexaqueue_worker.adapters.agent.codec_client."""

from __future__ import annotations

from hexaqueue_core.adapters.codec import CodecRegistry
from hexaqueue_core.domain.codec import ContentEncoding, PayloadContentType
from hexaqueue_worker.adapters.agent.codec_client import (
    build_negotiated_headers,
    decode_worker_response,
    encode_worker_payload,
)


def test_build_negotiated_headers() -> None:
    """Worker header builder emits MessagePack preference with JSON fallback."""
    headers = build_negotiated_headers()
    assert headers["Accept"] == "application/msgpack, application/json;q=0.9"
    assert headers["Accept-Encoding"] == "gzip, identity;q=0.5"

    json_only = build_negotiated_headers(
        accept=PayloadContentType.JSON,
        accept_encoding=ContentEncoding.IDENTITY,
    )
    assert json_only == {"Accept": "application/json"}


def test_encode_and_decode_worker_payload_roundtrip() -> None:
    """Worker payload helpers round-trip JSON and threshold-gated MessagePack."""
    registry = CodecRegistry(compression_threshold_bytes=64)
    payload = {"rows": [f"row-{i}" for i in range(20)]}

    mp_body, mp_headers = encode_worker_payload(
        payload,
        prefer_msgpack=True,
        accept_encoding=ContentEncoding.GZIP,
        registry=registry,
    )
    assert mp_headers["Content-Type"] == "application/msgpack"
    assert mp_headers["Content-Encoding"] == "gzip"
    assert decode_worker_response(mp_body, mp_headers, registry=registry) == payload

    json_body, json_headers = encode_worker_payload(
        {"ok": True},
        prefer_msgpack=False,
        accept_encoding=None,
        registry=registry,
    )
    assert json_headers == {"Content-Type": "application/json"}
    assert decode_worker_response(json_body, json_headers, registry=registry) == {
        "ok": True
    }
