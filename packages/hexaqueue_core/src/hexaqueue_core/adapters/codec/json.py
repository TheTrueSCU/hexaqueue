"""Safe UTF-8 JSON payload codec adapter."""

from __future__ import annotations

import msgspec

from hexaqueue_core.domain.codec import PayloadContentType
from hexaqueue_core.ports.codec import PayloadCodecPort

_ENCODER = msgspec.json.Encoder()
_DECODER = msgspec.json.Decoder()


class JsonPayloadCodec(PayloadCodecPort):
    """Backward-compatible UTF-8 JSON codec backed by ``msgspec.json``."""

    @property
    def content_type(self) -> PayloadContentType:
        """Canonical JSON media type."""
        return PayloadContentType.JSON

    def encode(self, payload: object) -> bytes:
        """Encode payload as UTF-8 JSON bytes.

        Args:
            payload: JSON-compatible object or ``msgspec.Struct``.

        Returns:
            UTF-8 JSON wire bytes.
        """
        return _ENCODER.encode(payload)

    def decode(self, data: bytes) -> object:
        """Decode UTF-8 JSON bytes into Python objects.

        Args:
            data: Raw UTF-8 JSON buffer.

        Returns:
            Decoded Python value.
        """
        return _DECODER.decode(data)


__all__ = [
    "JsonPayloadCodec",
]
