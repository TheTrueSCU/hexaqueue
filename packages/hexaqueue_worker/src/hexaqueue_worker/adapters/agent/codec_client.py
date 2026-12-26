"""Worker-side HTTP codec negotiation helpers backed by CodecRegistry.

Notes/Architectural Intent:
    Allows pull-workers and executor agents to opt into ``application/msgpack``
    and threshold-gated compression framing when talking to ``hexaqueue-server``
    while keeping full backward compatibility with JSON-only controllers.
"""

from __future__ import annotations

from collections.abc import Mapping

from hexaqueue_core.adapters.codec import CodecRegistry
from hexaqueue_core.domain.codec import (
    DEFAULT_COMPRESSION_THRESHOLD_BYTES,
    ContentEncoding,
    PayloadContentType,
)

DEFAULT_WORKER_CODEC_REGISTRY = CodecRegistry(
    compression_threshold_bytes=DEFAULT_COMPRESSION_THRESHOLD_BYTES
)


def build_negotiated_headers(
    *,
    accept: PayloadContentType = PayloadContentType.MSGPACK,
    accept_encoding: ContentEncoding | None = ContentEncoding.GZIP,
) -> dict[str, str]:
    """Build ``Accept`` and ``Accept-Encoding`` headers with JSON fallback.

    Args:
        accept: Preferred response media type.
        accept_encoding: Optional preferred compression encoding.

    Returns:
        HTTP header dictionary ready to merge into worker client requests.
    """
    if accept is PayloadContentType.JSON:
        accept_header = PayloadContentType.JSON.value
    else:
        accept_header = f"{accept.value}, {PayloadContentType.JSON.value};q=0.9"
    headers = {"Accept": accept_header}
    if accept_encoding is not None and accept_encoding is not ContentEncoding.IDENTITY:
        headers["Accept-Encoding"] = f"{accept_encoding.value}, identity;q=0.5"
    return headers


def encode_worker_payload(
    payload: object,
    *,
    prefer_msgpack: bool = True,
    accept_encoding: ContentEncoding | None = ContentEncoding.GZIP,
    registry: CodecRegistry | None = None,
) -> tuple[bytes, dict[str, str]]:
    """Encode a worker request payload with optional compression framing.

    Args:
        payload: Structured payload or ``msgspec.Struct`` to encode.
        prefer_msgpack: When True, serialize as MessagePack; otherwise JSON.
        accept_encoding: Optional compression encoding subject to threshold gate.
        registry: Optional custom ``CodecRegistry``.

    Returns:
        Tuple of ``(body_bytes, framing_headers)``.
    """
    codec_registry = registry or DEFAULT_WORKER_CODEC_REGISTRY
    accept = (
        PayloadContentType.MSGPACK.value
        if prefer_msgpack
        else PayloadContentType.JSON.value
    )
    enc = accept_encoding.value if accept_encoding is not None else None
    encoded = codec_registry.encode_for_accept(
        payload,
        accept=accept,
        accept_encoding=enc,
        default=PayloadContentType.JSON,
    )
    return encoded.data, encoded.headers()


def decode_worker_response(
    data: bytes,
    headers: Mapping[str, str],
    *,
    registry: CodecRegistry | None = None,
) -> object:
    """Decode a controller response using its framing headers.

    Args:
        data: Raw HTTP response body bytes.
        headers: Response header mapping (case-insensitive or plain ``dict``).
        registry: Optional custom ``CodecRegistry``.

    Returns:
        Decoded Python object or Arrow Table.
    """
    lowered = {str(k).lower(): str(v) for k, v in headers.items()}
    codec_registry = registry or DEFAULT_WORKER_CODEC_REGISTRY
    return codec_registry.decode_request(
        data,
        content_type=lowered.get("content-type"),
        content_encoding=lowered.get("content-encoding"),
    )


__all__ = [
    "build_negotiated_headers",
    "decode_worker_response",
    "DEFAULT_WORKER_CODEC_REGISTRY",
    "encode_worker_payload",
]
