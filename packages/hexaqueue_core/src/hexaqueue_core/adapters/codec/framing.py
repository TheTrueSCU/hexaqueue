"""Optional compression framing helpers (zstd, lz4, gzip) with threshold gating.

Notes/Architectural Intent:
    Skips compression for small payloads below ``min_bytes`` so tiny heartbeats
    and control-plane specs do not pay CPU overhead or expand in size. Optional
    libraries (``zstandard``, ``lz4``) are loaded via ``optional_dependency`` /
    ``require_dependency`` for consistent ``MissingDependencyError`` messages.
"""

from __future__ import annotations

import gzip

from hexaqueue_core.domain.codec import (
    DEFAULT_COMPRESSION_THRESHOLD_BYTES,
    ContentEncoding,
)
from hexaqueue_core.utils.imports import optional_dependency, require_dependency


def is_encoding_available(encoding: ContentEncoding) -> bool:
    """Return True when the runtime supports the requested compression encoding."""
    if encoding in (ContentEncoding.IDENTITY, ContentEncoding.GZIP):
        return True
    if encoding is ContentEncoding.ZSTD:
        return optional_dependency("zstandard") is not None
    if encoding is ContentEncoding.LZ4:
        return optional_dependency("lz4.frame") is not None
    return False


def compress_payload(
    data: bytes,
    encoding: ContentEncoding,
    *,
    min_bytes: int = DEFAULT_COMPRESSION_THRESHOLD_BYTES,
    level: int | None = None,
) -> tuple[bytes, ContentEncoding]:
    """Compress wire bytes if ``encoding`` is enabled and payload meets ``min_bytes``.

    Args:
        data: Uncompressed wire bytes.
        encoding: Requested compression encoding.
        min_bytes: Minimum payload size required before compressing.
        level: Optional codec-specific compression level.

    Returns:
        Tuple of ``(payload_bytes, actual_encoding_applied)``.

    Raises:
        MissingDependencyError: If optional package for ``encoding`` is missing.
        ValueError: If encoding is unsupported.
    """
    if encoding is ContentEncoding.IDENTITY or len(data) < min_bytes:
        return data, ContentEncoding.IDENTITY

    if encoding is ContentEncoding.GZIP:
        compressed = gzip.compress(
            data, compresslevel=level if level is not None else 6
        )
        return compressed, ContentEncoding.GZIP

    if encoding is ContentEncoding.ZSTD:
        zstandard = require_dependency(
            "zstandard",
            extra="zstd",
            package="hexaqueue-core",
            feature_name="zstd payload framing",
        )
        cctx = zstandard.ZstdCompressor(level=level if level is not None else 3)
        return cctx.compress(data), ContentEncoding.ZSTD

    if encoding is ContentEncoding.LZ4:
        lz4_frame = require_dependency(
            "lz4.frame",
            extra="lz4",
            package="hexaqueue-core",
            feature_name="lz4 payload framing",
        )
        kwargs = {"compression_level": level} if level is not None else {}
        return lz4_frame.compress(data, **kwargs), ContentEncoding.LZ4

    raise ValueError(f"Unsupported compression encoding: {encoding}")


def decompress_payload(data: bytes, encoding: ContentEncoding) -> bytes:
    """Decompress wire bytes according to ``Content-Encoding``.

    Args:
        data: Raw wire bytes.
        encoding: Encoding header declared for the payload.

    Returns:
        Decompressed byte buffer.

    Raises:
        MissingDependencyError: If optional dependency for encoding is not installed.
        ValueError: If encoding is unsupported.
    """
    if encoding is ContentEncoding.IDENTITY:
        return data

    if encoding is ContentEncoding.GZIP:
        return gzip.decompress(data)

    if encoding is ContentEncoding.ZSTD:
        zstandard = require_dependency(
            "zstandard",
            extra="zstd",
            package="hexaqueue-core",
            feature_name="zstd payload framing",
        )
        dctx = zstandard.ZstdDecompressor()
        return dctx.decompress(data)

    if encoding is ContentEncoding.LZ4:
        lz4_frame = require_dependency(
            "lz4.frame",
            extra="lz4",
            package="hexaqueue-core",
            feature_name="lz4 payload framing",
        )
        return lz4_frame.decompress(data)

    raise ValueError(f"Unsupported compression encoding: {encoding}")


__all__ = [
    "compress_payload",
    "decompress_payload",
    "is_encoding_available",
]
