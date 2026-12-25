"""Unit tests for hexaqueue_core.domain.codec."""

from __future__ import annotations

from hexaqueue_core.domain.codec import (
    ContentEncoding,
    EncodedPayload,
    PayloadContentType,
    negotiate_content_encoding,
    negotiate_content_type,
    normalize_media_type,
)


def test_normalize_media_type() -> None:
    """Charset parameters and casing are stripped cleanly."""
    assert normalize_media_type(None) == "application/json"
    assert (
        normalize_media_type("Application/MsgPack; charset=utf-8")
        == "application/msgpack"
    )


def test_negotiate_content_type_respects_q_values_and_fallback() -> None:
    """Accept header negotiation honors q-values and falls back to JSON."""
    assert negotiate_content_type(None) is PayloadContentType.JSON
    assert negotiate_content_type("application/msgpack") is PayloadContentType.MSGPACK
    assert (
        negotiate_content_type("application/msgpack;q=0.5, application/json;q=0.9")
        is PayloadContentType.JSON
    )
    assert negotiate_content_type("*/*") is PayloadContentType.MSGPACK
    assert negotiate_content_type("text/csv") is PayloadContentType.JSON
    assert negotiate_content_type("application/msgpack;q=0") is PayloadContentType.JSON


def test_negotiate_content_encoding() -> None:
    """Accept-Encoding selects highest-priority supported encoding."""
    assert negotiate_content_encoding(None) is ContentEncoding.IDENTITY
    assert negotiate_content_encoding("gzip, zstd;q=0.9") is ContentEncoding.GZIP
    assert (
        negotiate_content_encoding(
            "br, lz4;q=0.8", supported=(ContentEncoding.LZ4, ContentEncoding.GZIP)
        )
        is ContentEncoding.LZ4
    )
    assert negotiate_content_encoding("zstd;q=0") is ContentEncoding.IDENTITY


def test_encoded_payload_headers() -> None:
    """EncodedPayload omits Content-Encoding header for identity payloads."""
    raw = EncodedPayload(data=b"{}", content_type=PayloadContentType.JSON)
    assert raw.headers() == {"Content-Type": "application/json"}

    gz = EncodedPayload(
        data=b"compressed",
        content_type=PayloadContentType.MSGPACK,
        content_encoding=ContentEncoding.GZIP,
    )
    assert gz.headers() == {
        "Content-Type": "application/msgpack",
        "Content-Encoding": "gzip",
    }
