"""HTTP content-negotiation helpers and ASGI middleware for safe binary codecs.

Notes/Architectural Intent:
    Exposes ``CodecRegistry`` (from ``hexaqueue-core``) to FastAPI endpoints
    and middleware so clients/workers opting into ``application/msgpack`` or
    ``Content-Encoding: gzip|zstd|lz4`` receive compact framed responses while
    JSON-only clients remain 100% backward compatible.
"""

from __future__ import annotations

from fastapi import Request, Response

from hexaqueue_core.adapters.codec import CodecRegistry
from hexaqueue_core.domain.codec import (
    DEFAULT_COMPRESSION_THRESHOLD_BYTES,
    ContentEncoding,
    PayloadContentType,
    normalize_media_type,
)

DEFAULT_SERVER_CODEC_REGISTRY = CodecRegistry(
    compression_threshold_bytes=DEFAULT_COMPRESSION_THRESHOLD_BYTES
)


def encode_negotiated_response(
    payload: object,
    request: Request,
    *,
    status_code: int = 200,
    registry: CodecRegistry | None = None,
) -> Response:
    """Serialize ``payload`` according to the request's ``Accept`` headers.

    Args:
        payload: JSON/MessagePack-compatible payload object or ``msgspec.Struct``.
        request: Inbound FastAPI/Starlette Request instance.
        status_code: HTTP status code for the response.
        registry: Optional custom ``CodecRegistry`` (defaults to server singleton).

    Returns:
        FastAPI ``Response`` carrying negotiated body and framing headers.
    """
    codec_registry = registry or DEFAULT_SERVER_CODEC_REGISTRY
    encoded = codec_registry.encode_for_accept(
        payload,
        accept=request.headers.get("accept"),
        accept_encoding=request.headers.get("accept-encoding"),
        default=PayloadContentType.JSON,
    )
    headers = encoded.headers()
    headers["Vary"] = "Accept, Accept-Encoding"
    return Response(
        content=encoded.data,
        status_code=status_code,
        media_type=encoded.content_type.value,
        headers=headers,
    )


async def decode_negotiated_request(
    request: Request,
    *,
    registry: CodecRegistry | None = None,
) -> object:
    """Decode an inbound HTTP request body using ``Content-Type`` and ``Content-Encoding``.

    Args:
        request: Inbound FastAPI/Starlette Request instance.
        registry: Optional custom ``CodecRegistry`` (defaults to server singleton).

    Returns:
        Decoded Python object or Arrow Table.
    """
    raw = await request.body()
    codec_registry = registry or DEFAULT_SERVER_CODEC_REGISTRY
    return codec_registry.decode_request(
        raw,
        content_type=normalize_media_type(request.headers.get("content-type")),
        content_encoding=request.headers.get(
            "content-encoding",
            ContentEncoding.IDENTITY.value,
        ),
    )


__all__ = [
    "decode_negotiated_request",
    "DEFAULT_SERVER_CODEC_REGISTRY",
    "encode_negotiated_response",
]
