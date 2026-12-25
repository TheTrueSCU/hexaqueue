"""Abstract port interface for safe binary and JSON payload codecs.

Notes/Architectural Intent:
    Establishes the contract for encoding/decoding control-plane and data-plane
    payloads without pickle. Implementations register by ``PayloadContentType``
    inside ``CodecRegistry`` to enable transparent HTTP negotiation.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hexaqueue_core.domain.codec import PayloadContentType


class PayloadCodecPort(ABC):
    """Abstract port for encoding and decoding wire payloads safely."""

    @property
    @abstractmethod
    def content_type(self) -> PayloadContentType:
        """Canonical media type produced and consumed by this codec."""

    @abstractmethod
    def encode(self, payload: object) -> bytes:
        """Serialize ``payload`` into wire bytes.

        Args:
            payload: Structured payload compatible with this codec.

        Returns:
            Serialized byte buffer.
        """

    @abstractmethod
    def decode(self, data: bytes) -> object:
        """Deserialize wire bytes back into a structured object.

        Args:
            data: Raw wire byte buffer.

        Returns:
            Decoded payload object.
        """


__all__ = [
    "PayloadCodecPort",
]
