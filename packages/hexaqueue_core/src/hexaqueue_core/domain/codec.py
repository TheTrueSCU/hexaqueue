"""Pure domain types and HTTP negotiation logic for binary payload codecs.

Notes/Architectural Intent:
    Defines canonical media types, content encodings, immutable wire-payload
    wrappers, and RFC 9110 ``Accept`` header negotiation with transparent JSON
    fallback. Keeping negotiation pure in ``domain/`` lets server, worker, CLI,
    and executor packages share identical semantics without transport coupling.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

DEFAULT_COMPRESSION_THRESHOLD_BYTES = 512


class PayloadContentType(StrEnum):
    """Supported safe wire payload media types (zero network pickle)."""

    JSON = "application/json"
    MSGPACK = "application/msgpack"
    ARROW_IPC = "application/vnd.apache.arrow.stream"
    OCTET_STREAM = "application/octet-stream"


class ContentEncoding(StrEnum):
    """Supported payload compression framing encodings."""

    IDENTITY = "identity"
    GZIP = "gzip"
    ZSTD = "zstd"
    LZ4 = "lz4"


@dataclass(frozen=True)
class EncodedPayload:
    """Immutable serialized payload paired with HTTP framing metadata."""

    data: bytes
    content_type: PayloadContentType
    content_encoding: ContentEncoding = ContentEncoding.IDENTITY

    def headers(self) -> dict[str, str]:
        """Return HTTP headers describing this encoded payload."""
        result = {"Content-Type": self.content_type.value}
        if self.content_encoding is not ContentEncoding.IDENTITY:
            result["Content-Encoding"] = self.content_encoding.value
        return result


@dataclass(frozen=True)
class CodecNegotiationResult:
    """Outcome of negotiating response media type and encoding."""

    content_type: PayloadContentType
    content_encoding: ContentEncoding = ContentEncoding.IDENTITY


def normalize_media_type(header_value: str | None) -> str:
    """Strip parameters (such as charset) and lowercase a media type token.

    Args:
        header_value: Raw ``Content-Type`` header value.

    Returns:
        Normalized media type string, defaulting to ``application/json``.
    """
    if not header_value or not header_value.strip():
        return PayloadContentType.JSON.value
    return header_value.split(";", 1)[0].strip().lower()


def _parse_q_value(params: list[str]) -> float:
    """Extract RFC 9110 quality weight from header parameters."""
    for param in params:
        key, sep, value = param.partition("=")
        if sep and key.strip().lower() == "q":
            try:
                parsed = float(value.strip())
            except ValueError:
                return 0.0
            return max(0.0, min(1.0, parsed))
    return 1.0


def negotiate_content_type(
    accept_header: str | None,
    supported: tuple[PayloadContentType, ...] = (
        PayloadContentType.MSGPACK,
        PayloadContentType.JSON,
    ),
    default: PayloadContentType = PayloadContentType.JSON,
) -> PayloadContentType:
    """Negotiate the best matching ``PayloadContentType`` for an HTTP ``Accept`` header.

    Args:
        accept_header: Raw HTTP ``Accept`` header string (may be ``None``).
        supported: Ordered tuple of supported server media types (most preferred first).
        default: Fallback media type when header is absent or matches nothing.

    Returns:
        Selected ``PayloadContentType``.
    """
    if not accept_header or not accept_header.strip():
        return default

    candidates: list[tuple[float, int, PayloadContentType]] = []
    for raw_entry in accept_header.split(","):
        parts = [p.strip() for p in raw_entry.split(";") if p.strip()]
        if not parts:
            continue
        media = parts[0].lower()
        q = _parse_q_value(parts[1:])
        if q <= 0.0:
            continue

        for idx, ct in enumerate(supported):
            ct_val = ct.value
            ct_major = ct_val.split("/", 1)[0]
            if media == ct_val or media == f"{ct_major}/*" or media == "*/*":
                candidates.append((q, -idx, ct))
                break

    if not candidates:
        return default

    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return candidates[0][2]


def negotiate_content_encoding(
    accept_encoding_header: str | None,
    supported: tuple[ContentEncoding, ...] = (
        ContentEncoding.ZSTD,
        ContentEncoding.LZ4,
        ContentEncoding.GZIP,
        ContentEncoding.IDENTITY,
    ),
) -> ContentEncoding:
    """Negotiate compression framing from an HTTP ``Accept-Encoding`` header.

    Args:
        accept_encoding_header: Raw ``Accept-Encoding`` header value.
        supported: Ordered server-supported encodings (most preferred first).

    Returns:
        Selected ``ContentEncoding``, defaulting to ``IDENTITY``.
    """
    if not accept_encoding_header or not accept_encoding_header.strip():
        return ContentEncoding.IDENTITY

    best_q = -1.0
    best_rank = -10_000
    best_enc = ContentEncoding.IDENTITY

    for raw_entry in accept_encoding_header.split(","):
        parts = [p.strip() for p in raw_entry.split(";") if p.strip()]
        if not parts:
            continue
        enc_name = parts[0].lower()
        q = _parse_q_value(parts[1:])
        if q <= 0.0:
            continue
        for idx, enc in enumerate(supported):
            if enc_name == enc.value or enc_name == "*":
                if (q, -idx) > (best_q, best_rank):
                    best_q = q
                    best_rank = -idx
                    best_enc = enc
                break

    return best_enc


__all__ = [
    "CodecNegotiationResult",
    "ContentEncoding",
    "DEFAULT_COMPRESSION_THRESHOLD_BYTES",
    "EncodedPayload",
    "negotiate_content_encoding",
    "negotiate_content_type",
    "normalize_media_type",
    "PayloadContentType",
]
