"""Unit tests for hexaqueue_core.adapters.codec.framing."""

from __future__ import annotations

from hexaqueue_core.adapters.codec.framing import (
    compress_payload,
    decompress_payload,
    is_encoding_available,
)
from hexaqueue_core.domain.codec import ContentEncoding


def test_builtin_encodings_available() -> None:
    """Identity and gzip are always available."""
    assert is_encoding_available(ContentEncoding.IDENTITY) is True
    assert is_encoding_available(ContentEncoding.GZIP) is True


def test_compression_threshold_gate_and_gzip_roundtrip() -> None:
    """Small payloads bypass compression; larger payloads compress with gzip."""
    small = b"x" * 64
    out_small, enc_small = compress_payload(small, ContentEncoding.GZIP, min_bytes=512)
    assert enc_small is ContentEncoding.IDENTITY
    assert out_small == small

    large = b"hexaqueue-log-line\n" * 200
    out_large, enc_large = compress_payload(large, ContentEncoding.GZIP, min_bytes=512)
    assert enc_large is ContentEncoding.GZIP
    assert len(out_large) < len(large)
    assert decompress_payload(out_large, enc_large) == large
